"""A fila do relay no Postgres: os passos que um chat com MCP conduz (kit cli-relay) esperam aqui pelo chat.

Antes, a fila morava num hub em Docker (o plugin vvpost-vvbuilder-relay), em memória. Agora o VVPost publica o próprio MCP
pelo túnel (o modo relay), e as ferramentas do chat viram comandos do plugin vvpost-vvbuilder, que chamam as rotas do
painel em /api/relay/* (relay_api.py). Do outro lado, o kit (kits/cli-relay/acp_relay.py) roda no sandbox do job e fala
com a rota /relay/<token> do portão do worker, que repassa a /api/worker/relay/<job>/* com o passo do job (o kit não
diz em nome de que job nem de que passo publica). O estado fica no banco porque o orquestrador tem várias réplicas: o
chat pode cair numa e o kit noutra.

Os estados de uma tarefa, como no hub: esperando (publicada, nenhum chat pegou), em_andamento (um chat pegou), entregue,
desistiu e encerrada (o kit tirou da fila: o chat ficou parado, ou o passo foi cancelado; ou o passo do job já não roda,
veja encerrar_mortas). Publicar de novo o mesmo id (a mesma sessão ACP: a retomada ou o turno seguinte da esteira)
continua a tarefa: depois de entregue, desistiu ou encerrada, o pedido novo vem depois do antigo, com
"--- continuação ---", e ela volta a esperando.

Uma ação (relay_acoes) é o que o chat pede ao repositório: fila (o chat pediu) -> rodando (o kit pegou) -> pronta (o kit
devolveu o resultado) -> entregue (o chat leu; ler de novo dá 404). Os tipos passam direto ao kit (TIPOS, mais
"entregar" e "desistir", que têm as rotas deles). Toda espera do servidor fica em ESPERA_MAX_S: quem chama repete.

O token da etapa (Relay v2): pegar devolve um token novo (secrets.token_urlsafe; o banco guarda só o sha256) e o papel da
etapa (relay_regras.py), e toda ação do chat numa tarefa em andamento (acoes, aguardar, entregar, desistir) vem com ele.
O token identifica a tarefa: sem ele, ou com o de uma tarefa que já foi entregue, desistiu, foi encerrada ou foi pega de
novo por outro chat, a resposta é 403 RELAY_TOKEN. O papel é imposto aqui, no servidor: o tipo de ação fora dos da etapa
(o Planner não escreve) e a ferramenta de MCP fora das regras do passo (esteira.yaml, desenvolver.ferramentas, que o
orquestrador gravou no payload do passo) dão 403 RELAY_PAPEL, e a lista do mcp_listar volta sem as ferramentas que a
regra tira. A regra e a etapa ficam na tarefa desde o pegar (o payload do passo não muda enquanto ele roda).

O resumo da execução (relay_resumo.py): as respostas de acoes, aguardar, entregar e etapa trazem `resumo_md`, a tabela
das ações da etapa (as do turno: desde a publicação), preenchida aqui; o pegar e a etapa trazem `modelo_resposta`, que diz
ao chat como mostrá-lo à pessoa. O modelo do resumo (esteira.yaml, desenvolver.relay_resumo) vem do payload do passo e
fica na tarefa desde a publicação.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import secrets
import time
import uuid
from typing import Any, Callable

from . import db, relay_regras, relay_resumo

SCHEMA = """
CREATE TABLE IF NOT EXISTS relay_tarefas (
  id text PRIMARY KEY,
  job_id int NOT NULL,
  passo text,
  prompt text NOT NULL DEFAULT '',
  repo text NOT NULL DEFAULT '',
  mcps jsonb NOT NULL DEFAULT '[]',
  estado text NOT NULL DEFAULT 'esperando',
  acoes int NOT NULL DEFAULT 0,
  motivo text,
  criada timestamptz NOT NULL DEFAULT now(),
  ultima timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS relay_tarefas_estado ON relay_tarefas (estado, criada);
CREATE TABLE IF NOT EXISTS relay_acoes (
  seq bigserial,
  id text PRIMARY KEY,
  tarefa_id text NOT NULL REFERENCES relay_tarefas(id) ON DELETE CASCADE,
  tipo text NOT NULL,
  args jsonb NOT NULL DEFAULT '{}',
  estado text NOT NULL DEFAULT 'fila',
  ok boolean,
  saida text,
  criada timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS relay_acoes_tarefa ON relay_acoes (tarefa_id, estado, seq);
-- Relay v2: o sha256 do token da etapa (o token só sai no pegar), a etapa e a regra de ferramentas do passo.
ALTER TABLE relay_tarefas ADD COLUMN IF NOT EXISTS token_sha text;
ALTER TABLE relay_tarefas ADD COLUMN IF NOT EXISTS etapa text;
ALTER TABLE relay_tarefas ADD COLUMN IF NOT EXISTS ferramentas jsonb;
CREATE UNIQUE INDEX IF NOT EXISTS relay_tarefas_token ON relay_tarefas (token_sha);
-- O resumo da execução (relay_resumo.py): o modelo do esteira.yaml do passo, a hora do pegar e a hora em que cada ação
-- terminou (o tempo da etapa e o de cada ação).
ALTER TABLE relay_tarefas ADD COLUMN IF NOT EXISTS resumo_modelo text;
ALTER TABLE relay_tarefas ADD COLUMN IF NOT EXISTS pegada timestamptz;
ALTER TABLE relay_acoes ADD COLUMN IF NOT EXISTS terminada timestamptz;
-- As ferramentas de kit da máquina do passo (o worker as manda na publicação, relay_portao.kits_do_relay): a regra da
-- esteira por plugin (relay_regras.kit_permitido) confere as chamadas ao MCP kit, e a etapa lista as que o chat pode usar.
ALTER TABLE relay_tarefas ADD COLUMN IF NOT EXISTS kits jsonb;
"""

# A espera mais longa de um pedido (o kit, o chat e a próxima tarefa repetem a chamada): um pedido não segura o
# orquestrador por minutos, e o túnel e o portão não cortam no meio.
ESPERA_MAX_S = 30
ESPERA_PADRAO_S = 25
# De quanto em quanto tempo a espera olha o banco de novo.
INTERVALO_S = 0.5
# Um passo em andamento sem ação há este tempo conta como largado (a conversa que o pegou parou): a conferência agendada
# do chat o retoma. Era RELAY_PARADA_MIN no hub; aqui é constante (o painel não tem por que mudar).
PARADA_MIN = 15
# Nada esperando nem em andamento e nenhuma tarefa nova há este tempo: a esteira terminou ou espera a pessoa.
TERMINOU_MIN = 15
# As tarefas fechadas ficam este tempo para a consulta e saem na próxima publicação.
RETENCAO_DIAS = 7
TIPOS = frozenset({"listar", "ler", "buscar", "escrever", "trocar", "rodar", "mcp_listar", "mcp_esquema", "mcp_chamar"})
ABERTAS = ("esperando", "em_andamento")
INICIO_DO_PEDIDO = 240
CONTINUACAO = "\n\n--- continuação ---\n"
SAIDA_MAX = 400_000
# O ler de uma imagem volta com ela em base64 depois desta marca (kits/cli-relay/acp_relay.py, IMAGEM_MAX de 1 MB).
MARCA_IMAGEM = "[vvrelay:imagem]"
IMAGEM_SAIDA_MAX = 1_500_000
# O JSON do passo (critique, analyze) no fim do resumo do entregar: a mesma marca do kit (acp_relay.MARCA_RESULTADO) e do worker.
MARCA_RESULTADO = "[resultado do relay]"
ID = re.compile(r"^[\w-]{1,80}$")


class Erro(Exception):
    """Um pedido que não pode ser atendido: vira {"erro": msg} com o status (relay_api.py), e o código e o que mais vier
    (RELAY_TOKEN, RELAY_PAPEL com as permitidas)."""

    def __init__(self, status: int, msg: str, codigo: str | None = None, **extra: Any):
        super().__init__(msg)
        self.status, self.msg, self.codigo, self.extra = status, msg, codigo, extra

    def corpo(self) -> dict:
        return {"erro": self.msg, **({"codigo": self.codigo} if self.codigo else {}), **self.extra}


SEM_TOKEN = "falta o token da etapa: pegue a tarefa (pegar) e mande o token que ela devolve em cada ação"
TOKEN_INVALIDO = ("token da etapa inválido: ele não existe, ou a tarefa já foi entregue, desistiu, foi encerrada ou foi pega "
                  "de novo; pegue a tarefa outra vez para receber um token novo")


def _sha(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def init() -> None:
    db.script(SCHEMA)


def _espera(valor: Any, padrao: float = ESPERA_PADRAO_S) -> float:
    try:
        return min(max(float(padrao if valor is None else valor), 0.0), ESPERA_MAX_S)
    except (TypeError, ValueError):
        return float(padrao)


async def _esperar(tentar: Callable[[], Any], espera: float) -> Any:
    """Chama tentar (uma consulta curta, numa thread) até ela devolver algo ou `espera` s passarem. O pedido espera sem
    ocupar uma thread: só a consulta roda fora do laço, e a espera do kit de cada passo não come o pool das rotas."""
    fim = time.monotonic() + espera
    while True:
        r = await asyncio.to_thread(tentar)
        if r is not None or time.monotonic() >= fim:
            return r
        await asyncio.sleep(INTERVALO_S)


def encerrar_mortas() -> None:
    """A tarefa cujo passo do job já não roda (o passo acabou, falhou ou foi cancelado, e o kit não chegou a encerrar:
    o worker caiu, o sandbox foi morto) sai da fila, para a conferência agendada não pegar um passo morto. Sem passo
    (publicada fora do portão), não dá para saber: fica."""
    db.q("""UPDATE relay_tarefas r SET estado = 'encerrada', motivo = 'o passo do job não está mais rodando'
            WHERE r.estado IN ('esperando', 'em_andamento') AND r.passo IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM tasks k WHERE k.job_id = r.job_id AND k.key = r.passo AND k.status IN ('queued', 'running'))""")


# ---- o lado do kit (pelo portão do worker) ------------------------------------------------------------------------

def _do_job(job_id: int, tarefa_id: str) -> dict:
    t = db.one("SELECT id, job_id, estado FROM relay_tarefas WHERE id = %s", tarefa_id)
    if t is None or t["job_id"] != job_id:
        # O mesmo 404 para a tarefa de outro job: o kit publica de novo (com o id dele), e nada vaza entre jobs.
        raise Erro(404, "tarefa desconhecida")
    return t


# O modelo do resumo (desenvolver.relay_resumo) que o orquestrador gravou no payload do passo: o do passo, ou, no Revisor em
# paralelo com os gates, o do pedido dele (payload.revisor). Sem passo ou sem modelo: NULL (o padrão).
MODELO_DO_PASSO = """(SELECT CASE WHEN step = 'gates' THEN payload->'revisor'->>'relay_resumo' ELSE payload->>'relay_resumo' END
                      FROM tasks WHERE job_id = %s AND key = %s)"""


def publicar(job_id: int, tarefa_id: str | None, prompt: str, repo: str, mcps: list[str], passo: str | None,
             kits: list[dict] | None = None) -> dict:
    """O kit publica o passo. O mesmo id de novo: nada muda enquanto a tarefa está aberta no mesmo passo; fechada (ou
    aberta num passo que não é mais o do job), é a continuação. `kits`: as ferramentas de kit da máquina, que o portão do
    worker põe (None: um worker mais antigo, sem a lista)."""
    kits_j = db.j(kits) if kits is not None else None
    tid = tarefa_id or uuid.uuid4().hex
    if not ID.match(tid):
        raise Erro(400, "id de tarefa inválido")
    db.q("DELETE FROM relay_tarefas WHERE estado NOT IN ('esperando', 'em_andamento') AND ultima < now() - make_interval(days => %s)",
         RETENCAO_DIAS)
    nova = db.one(f"""INSERT INTO relay_tarefas (id, job_id, passo, prompt, repo, mcps, kits, resumo_modelo)
                      VALUES (%s, %s, %s, %s, %s, %s, %s, {MODELO_DO_PASSO})
                      ON CONFLICT (id) DO NOTHING RETURNING id""", tid, job_id, passo, prompt, repo, db.j(mcps), kits_j, job_id, passo)
    if nova is not None:
        return {"id": tid}
    t = db.one("SELECT id, job_id, estado, passo FROM relay_tarefas WHERE id = %s", tid)
    if t is None or t["job_id"] != job_id:
        raise Erro(409, "esse id de tarefa é de outro job")
    if t["estado"] in ABERTAS and (not passo or passo == t["passo"]):
        return {"id": tid}
    # Um turno novo na mesma sessão (continuação da esteira): o pedido novo vem depois do antigo. As ações que o turno
    # anterior deixou sem resposta não rodam mais: quem esperava por elas recebe a falha.
    db.q("""UPDATE relay_acoes SET estado = 'pronta', ok = false, saida = 'o passo recomeçou antes de a ação rodar', terminada = now()
            WHERE tarefa_id = %s AND estado IN ('fila', 'rodando')""", tid)
    # O token do turno anterior não vale no novo: quem pegar a continuação recebe outro.
    db.q(f"""UPDATE relay_tarefas SET prompt = prompt || %s, estado = 'esperando', passo = coalesce(%s, passo),
               repo = coalesce(nullif(%s, ''), repo), mcps = %s, kits = %s, motivo = NULL, token_sha = NULL, criada = now(),
               ultima = now(), pegada = NULL, resumo_modelo = {MODELO_DO_PASSO} WHERE id = %s""",
         CONTINUACAO + prompt, passo, repo, db.j(mcps), kits_j, job_id, passo or t["passo"], tid)
    return {"id": tid}


def _pegar_acao(tarefa_id: str) -> dict | None:
    return db.one("""UPDATE relay_acoes SET estado = 'rodando' WHERE id = (
                       SELECT id FROM relay_acoes WHERE tarefa_id = %s AND estado = 'fila' ORDER BY seq LIMIT 1 FOR UPDATE SKIP LOCKED)
                     RETURNING id, tipo, args""", tarefa_id)


async def proxima_acao(job_id: int, tarefa_id: str, espera: Any) -> dict | None:
    """A próxima ação que o chat pediu, esperando até `espera` s (o kit repete). None: nada ainda (204)."""
    await asyncio.to_thread(_do_job, job_id, tarefa_id)
    return await _esperar(lambda: _pegar_acao(tarefa_id), _espera(espera))


def resultado(job_id: int, tarefa_id: str, acao: str, ok: bool, saida: str) -> dict:
    _do_job(job_id, tarefa_id)
    db.q("""UPDATE relay_acoes SET estado = 'pronta', ok = %s, saida = %s, terminada = now()
            WHERE id = %s AND tarefa_id = %s AND estado IN ('fila', 'rodando')""",
         bool(ok), _cortar_saida(str(saida or "")), str(acao), tarefa_id)
    db.q("UPDATE relay_tarefas SET ultima = now() WHERE id = %s", tarefa_id)
    return {"ok": True}


def _cortar_saida(saida: str) -> str:
    """A saída até SAIDA_MAX; a do ler de uma imagem (o kit põe MARCA_IMAGEM e a imagem em base64 no fim) até
    IMAGEM_SAIDA_MAX, ou sem a imagem, que cortada não abre."""
    if len(saida) <= SAIDA_MAX:
        return saida
    antes, marca, _ = saida.partition(MARCA_IMAGEM)
    if marca and len(saida) <= IMAGEM_SAIDA_MAX:
        return saida
    if marca:
        return antes.rstrip() + " (a imagem passou do limite da fila e não volta ao chat)"
    return saida[:SAIDA_MAX]


def encerrar(job_id: int, tarefa_id: str, motivo: str) -> dict:
    """O kit tira a tarefa da fila (o chat parado por RELAY_OCIOSO_S, o passo cancelado). Quem esperava uma ação dela
    recebe a falha com o motivo."""
    _do_job(job_id, tarefa_id)
    motivo = str(motivo or "o passo acabou")[:500]
    db.q("UPDATE relay_tarefas SET estado = 'encerrada', motivo = %s WHERE id = %s AND estado IN ('esperando', 'em_andamento')",
         motivo, tarefa_id)
    db.q("UPDATE relay_acoes SET estado = 'pronta', ok = false, saida = %s, terminada = now() WHERE tarefa_id = %s AND estado IN ('fila', 'rodando')",
         f"o passo foi encerrado: {motivo}", tarefa_id)
    return {"ok": True}


# ---- o lado do chat (o plugin vvpost-vvbuilder, pelo MCP do VVPost) ----------------------------------------------

def _minutos(valor: Any) -> float | None:
    return None if valor is None else round(float(valor) / 60, 1)


def estado() -> dict:
    """Só contagens e tempos (nada do pedido, do repositório ou dos arquivos): a conferência agendada lê sem unlock."""
    encerrar_mortas()
    abertas = db.q("""SELECT t.id, t.estado, extract(epoch FROM now() - t.ultima)::float AS parado_s,
                             EXISTS (SELECT 1 FROM relay_acoes a WHERE a.tarefa_id = t.id AND a.estado IN ('fila', 'rodando')) AS rodando
                      FROM relay_tarefas t WHERE t.estado IN ('esperando', 'em_andamento') ORDER BY t.criada""")
    ultima = db.one("SELECT extract(epoch FROM now() - max(ultima))::float AS s FROM relay_tarefas") or {}
    andamento = [{"tarefa_id": t["id"], "parado_ha_min": _minutos(t["parado_s"]), "acao_rodando": bool(t["rodando"]),
                  "largado": float(t["parado_s"]) >= PARADA_MIN * 60 and not t["rodando"]}
                 for t in abertas if t["estado"] == "em_andamento"]
    return {"esperando": sum(1 for t in abertas if t["estado"] == "esperando"), "em_andamento": andamento,
            "ultima_atividade_ha_min": _minutos(ultima.get("s"))}


def tarefas() -> dict:
    encerrar_mortas()
    rows = db.q("""SELECT id, repo, job_id, passo, estado, acoes, extract(epoch FROM now() - criada)::float AS esperando_s,
                          left(prompt, %s) AS inicio_do_pedido
                   FROM relay_tarefas WHERE estado IN ('esperando', 'em_andamento') ORDER BY criada""", INICIO_DO_PEDIDO)
    return {"tarefas": [{**{k: r[k] for k in ("id", "repo", "job_id", "passo", "estado", "acoes", "inicio_do_pedido")},
                         "esperando_ha_min": _minutos(r["esperando_s"])} for r in rows]}


PEGAR = "RETURNING id, repo, job_id, passo, prompt, mcps, kits"


def regra_do_passo(job_id: int, passo: str | None) -> tuple[str | None, dict | None]:
    """A etapa (relay_regras.etapa) e a regra de ferramentas do passo, do payload que o orquestrador gravou: a do passo,
    ou, no Revisor em paralelo com os gates, a do pedido dele (payload.revisor). Sem passo: sem etapa nem regra."""
    if not passo:
        return None, None
    t = db.one("""SELECT step, payload->'ferramentas' AS ferramentas, payload->'revisor'->'ferramentas' AS do_revisor
                  FROM tasks WHERE job_id = %s AND key = %s""", job_id, passo) or {}
    regra = t.get("do_revisor") if t.get("step") == "gates" else t.get("ferramentas")
    return relay_regras.etapa(passo, t.get("step")), regra if isinstance(regra, dict) else None


def pegar(tarefa_id: str | None = None) -> dict:
    """O chat assume um passo (em_andamento) e recebe o token da etapa e o papel. Sem id, o mais antigo esperando; com id,
    também um em andamento (a conferência agendada retoma o largado: o token antigo deixa de valer)."""
    t = _assumir(tarefa_id)
    etapa, regra = regra_do_passo(t["job_id"], t.get("passo"))
    token = secrets.token_urlsafe(24)
    # A hora do pegar fica a do primeiro chat do turno: a retomada do largado não zera o tempo da etapa.
    db.q("UPDATE relay_tarefas SET token_sha = %s, etapa = %s, ferramentas = %s, pegada = coalesce(pegada, now()) WHERE id = %s",
         _sha(token), etapa, db.j(regra) if regra else None, t["id"])
    kits = t.pop("kits", None)
    return {**t, "token": token, **relay_regras.da_etapa(etapa, regra, kits), "modelo_resposta": relay_resumo.MODELO_RESPOSTA}


def _assumir(tarefa_id: str | None) -> dict:
    encerrar_mortas()
    if tarefa_id:
        t = db.one(f"UPDATE relay_tarefas SET estado = 'em_andamento', ultima = now() WHERE id = %s AND estado IN ('esperando', 'em_andamento') {PEGAR}",
                   tarefa_id)
        if t is None:
            atual = db.one("SELECT estado FROM relay_tarefas WHERE id = %s", tarefa_id)
            if atual is None:
                raise Erro(404, f"Nenhuma tarefa {tarefa_id}.")
            raise Erro(409, f"A tarefa {tarefa_id} está '{atual['estado']}'.")
        return t
    t = db.one(f"""UPDATE relay_tarefas SET estado = 'em_andamento', ultima = now() WHERE id = (
                     SELECT id FROM relay_tarefas WHERE estado = 'esperando' ORDER BY criada LIMIT 1 FOR UPDATE SKIP LOCKED) {PEGAR}""")
    if t is None:
        raise Erro(404, "Nenhuma tarefa esperando.")
    return t


def _da_etapa(token: str | None, tarefa_id: str | None = None) -> dict:
    """A tarefa do token, em andamento; o tarefa_id, quando vem, tem que ser o dela. Senão, 403 RELAY_TOKEN."""
    if not token:
        raise Erro(403, SEM_TOKEN, "RELAY_TOKEN")
    t = db.one("SELECT id, job_id, repo, passo, estado, etapa, ferramentas, kits FROM relay_tarefas WHERE token_sha = %s", _sha(str(token)))
    if t is None or t["estado"] != "em_andamento" or (tarefa_id and tarefa_id != t["id"]):
        raise Erro(403, TOKEN_INVALIDO, "RELAY_TOKEN")
    return t


def etapa(token: str | None) -> dict:
    """GET /api/relay/etapa: o que a etapa do token é (o gate do VVPost monta as instruções com isto)."""
    t = _da_etapa(token)
    return {"tarefa_id": t["id"], "job_id": t["job_id"], "repo": t["repo"], "passo": t["passo"],
            **relay_regras.da_etapa(t.get("etapa"), t.get("ferramentas"), t.get("kits")), "estado": t["estado"],
            "modelo_resposta": relay_resumo.MODELO_RESPOSTA, "resumo_md": resumo_da_etapa(t["id"])}


def resumo_da_etapa(tarefa_id: str) -> str:
    """O resumo_md da etapa (relay_resumo.resumo_md): as ações do turno (desde a publicação), em ordem, com o tempo de
    cada uma (até terminar, ou até agora) e o tempo desde o pegar, no modelo do passo."""
    t = db.one("""SELECT id, passo, etapa, job_id, repo, resumo_modelo, criada,
                         extract(epoch FROM now() - coalesce(pegada, criada))::float AS na_etapa_s
                  FROM relay_tarefas WHERE id = %s""", tarefa_id)
    if t is None:
        return ""
    acoes = db.q("""SELECT tipo, args, estado, ok, extract(epoch FROM coalesce(terminada, now()) - criada)::float AS segundos
                    FROM relay_acoes WHERE tarefa_id = %s AND criada >= %s ORDER BY seq""", tarefa_id, t["criada"])
    return relay_resumo.resumo_md(t, list(acoes or []), t.get("resumo_modelo"))


def conferir(t: dict, tipo: str, args: dict) -> None:
    """O papel no servidor: o tipo fora dos da etapa e a ferramenta de MCP fora da regra do passo dão 403 RELAY_PAPEL."""
    permitidas = relay_regras.tipos_relay(t.get("etapa"), t.get("ferramentas"))
    papel = relay_regras.papel(t.get("etapa"))
    if tipo not in permitidas:
        raise Erro(403, f"o papel {papel} desta etapa não pode pedir {tipo}; os tipos permitidos: {', '.join(permitidas) or 'nenhum'}",
                   "RELAY_PAPEL", permitidas=permitidas)
    if tipo in ("mcp_chamar", "mcp_esquema"):
        # O kit lê o nome em args.ferramenta (acp_relay.executar); "nome" vale também. O esquema de uma ferramenta fora
        # da regra também não sai: a lista do mcp_listar já não a mostra.
        nome = str(args.get("ferramenta") or args.get("nome") or "")
        regra, kits = t.get("ferramentas"), t.get("kits")
        fora = lambda alvo: Erro(403, f"a ferramenta {alvo} está fora das regras deste passo ({papel})", "RELAY_PAPEL",  # noqa: E731
                                 permitidas=permitidas, ferramentas_do_passo=relay_regras.acoes(t.get("etapa"), regra, kits)["ferramentas_do_passo"])
        if str(args.get("servidor") or "") == relay_regras.KIT and nome in relay_regras.KIT_FERRAMENTAS:
            # O MCP kit: a regra vale pela ferramenta de kit (o executável e o plugin dele), não pelo nome executar.
            if not relay_regras.kit_servidor_permitido(regra, kits):
                raise fora(f"{nome} do kit")
            if tipo == "mcp_chamar" and nome == "executar":
                alvo = _ferramenta_do_kit(args.get("argumentos"))
                if not relay_regras.kit_permitido(alvo, relay_regras.plugin_do_kit(alvo, kits), regra):
                    raise fora(f"de kit {alvo or '(sem nome)'}")
            return
        if not relay_regras.ferramenta_permitida(nome, regra):
            raise fora(nome or "(sem nome)")


def _ferramenta_do_kit(argumentos: Any) -> str:
    """O executável que o chat pede ao executar do MCP kit (argumentos.ferramenta, em objeto ou em JSON em texto)."""
    if isinstance(argumentos, str):
        try:
            argumentos = json.loads(argumentos or "{}")
        except ValueError:
            return ""
    return str(argumentos.get("ferramenta") or "") if isinstance(argumentos, dict) else ""


def _pedir(tarefa_id: str, token: str, tipo: str, args: dict, fecha: str | None = None) -> str:
    """Põe a ação na fila numa instrução só, que confere de novo o token e o em_andamento (com `fecha`, já muda o estado):
    duas chamadas ao mesmo tempo, ou uma ação que corre com o entregar, não passam as duas. Quem perde leva 403 RELAY_TOKEN."""
    aid = uuid.uuid4().hex[:12]
    r = db.one("""WITH t AS (UPDATE relay_tarefas SET acoes = acoes + 1, ultima = now(), estado = coalesce(%s, estado)
                             WHERE id = %s AND token_sha = %s AND estado = 'em_andamento' RETURNING id)
                  INSERT INTO relay_acoes (id, tarefa_id, tipo, args) SELECT %s, id, %s, %s FROM t RETURNING id""",
               fecha, tarefa_id, _sha(str(token)), aid, tipo, db.j(args))
    if r is None:
        raise Erro(403, TOKEN_INVALIDO, "RELAY_TOKEN")
    return aid


def _ler(acao_id: str) -> dict | None:
    """O resultado pronto, uma vez só: quem lê marca entregue (de duas leituras ao mesmo tempo, só uma leva). A lista do
    mcp_listar volta sem as ferramentas que a regra do passo tira."""
    r = db.one("""UPDATE relay_acoes a SET estado = 'entregue' FROM relay_tarefas t
                  WHERE a.id = %s AND a.estado = 'pronta' AND t.id = a.tarefa_id RETURNING a.ok, a.saida, a.tipo, t.ferramentas, t.kits""", acao_id)
    if r is None:
        return None
    saida = r["saida"] or ""
    if r.get("tipo") == "mcp_listar" and r["ok"]:
        saida = relay_regras.filtrar_listagem(saida, r.get("ferramentas"), r.get("kits"))
    return {"acao_id": acao_id, "pronta": True, "ok": bool(r["ok"]), "saida": saida}


async def _resultado_da(acao_id: str, espera: Any) -> dict:
    r = await _esperar(lambda: _ler(acao_id), _espera(espera))
    return r if r is not None else {"acao_id": acao_id, "pronta": False}


def _iniciar(token: str | None, tarefa_id: str | None, tipo: str, args: dict) -> tuple[str, str]:
    t = _da_etapa(token, tarefa_id)
    conferir(t, tipo, args)
    return t["id"], _pedir(t["id"], str(token), tipo, args)


async def _com_resumo(r: dict, tarefa_id: str) -> dict:
    """A resposta com o resumo_md da etapa, a ação atual incluída (⏳ se não pronta)."""
    return {**r, "resumo_md": await asyncio.to_thread(resumo_da_etapa, tarefa_id)}


async def acao(token: str | None, tarefa_id: str | None, tipo: str, args: dict, espera: Any = None) -> dict:
    """Uma ação do chat no repositório da tarefa do token: entra na fila do kit e espera o resultado até `espera` s; sem
    ele, o chat chama aguardar (GET /api/relay/acoes/{acao_id})."""
    if tipo not in TIPOS:
        raise Erro(400, f"tipo de ação desconhecido: {tipo}; os tipos: {', '.join(sorted(TIPOS))}")
    tid, aid = await asyncio.to_thread(_iniciar, token, tarefa_id, tipo, args)
    return await _com_resumo(await _resultado_da(aid, espera), tid)


def _tocar(token: str | None, acao_id: str) -> str | None:
    """A ação é da tarefa do token (o id da tarefa; None, não)? Com a tarefa já entregue (ou desistida), só o resultado do próprio entregar (ou
    desistir) ainda se lê com o token: o chat confere que o kit recebeu."""
    if not token:
        raise Erro(403, SEM_TOKEN, "RELAY_TOKEN")
    t = db.one("SELECT id, estado FROM relay_tarefas WHERE token_sha = %s", _sha(str(token)))
    if t is None:
        raise Erro(403, TOKEN_INVALIDO, "RELAY_TOKEN")
    a = db.one("SELECT tipo FROM relay_acoes WHERE id = %s AND tarefa_id = %s AND estado <> 'entregue'", acao_id, t["id"])
    if t["estado"] != "em_andamento" and not (a and a["tipo"] in ("entregar", "desistir")):
        raise Erro(403, TOKEN_INVALIDO, "RELAY_TOKEN")
    if a is None:
        return None
    db.q("UPDATE relay_tarefas SET ultima = now() WHERE id = %s", t["id"])  # o chat esperando não está parado
    return t["id"]


async def aguardar(token: str | None, acao_id: str, espera: Any = None) -> dict:
    if not (tid := await asyncio.to_thread(_tocar, token, acao_id)):
        raise Erro(404, "Essa ação não existe ou o resultado já foi entregue.")
    return await _com_resumo(await _resultado_da(acao_id, espera), tid)


def _iniciar_entrega(token: str | None, tarefa_id: str | None, resumo: str, resultado: dict | None) -> tuple[str, str]:
    t = _da_etapa(token, tarefa_id)
    # O resultado (critique, analyze): o objeto JSON do passo vai no fim do resumo, depois da marca que o worker procura
    # primeiro (steps.last_json). Assim o kit de qualquer versão o passa: o 0.3.0 só conhece o resumo.
    if resultado is not None:
        resumo = f"{resumo}\n\n{MARCA_RESULTADO}\n{json.dumps(resultado, ensure_ascii=False)}"
    return t["id"], _pedir(t["id"], str(token), "entregar", {"resumo": resumo}, fecha="entregue")


async def entregar(token: str | None, tarefa_id: str | None, resumo: str, resultado: dict | None = None, espera: Any = None) -> dict:
    """Termina o passo: o resumo vira a resposta do agente na esteira (e o resultado, quando vem, o JSON do passo). A
    tarefa sai de em_andamento na hora (a próxima da fila já pode ser pega, e o token deixa de valer para ações); o
    resultado diz se o kit recebeu."""
    if resultado is not None and not isinstance(resultado, dict):
        raise Erro(400, "resultado: um objeto JSON")
    tid, aid = await asyncio.to_thread(_iniciar_entrega, token, tarefa_id, resumo, resultado)
    return await _com_resumo(await _resultado_da(aid, espera), tid)


def desistir(token: str | None, tarefa_id: str | None, motivo: str) -> dict:
    t = _da_etapa(token, tarefa_id)
    _pedir(t["id"], str(token), "desistir", {"motivo": motivo}, fecha="desistiu")
    return {"ok": True}


def _a_seguir(exceto: str | None) -> dict | None:
    t = db.one("SELECT id, repo FROM relay_tarefas WHERE estado = 'esperando' AND id <> %s ORDER BY criada LIMIT 1", exceto or "")
    return None if t is None else {"tarefa_id": t["id"], "repo": t["repo"]}


def _terminou() -> bool:
    r = db.one("""SELECT EXISTS (SELECT 1 FROM relay_tarefas WHERE estado IN ('esperando', 'em_andamento')) AS abertas,
                         coalesce(max(criada) < now() - make_interval(mins => %s), true) AS parada FROM relay_tarefas""", TERMINOU_MIN)
    return bool(r) and not r["abertas"] and bool(r["parada"])


async def vigia(espera: Any = None) -> dict:
    """A vigia do VVPost: espera até `espera` s por uma etapa esperando e diz só se há uma e qual (sem o repositório)."""
    t = await _esperar(lambda: _a_seguir(None), _espera(espera))
    return {"esperando": True, "tarefa_id": t["tarefa_id"]} if t is not None else {"esperando": False}


async def proxima(espera: Any = None, exceto: str | None = None) -> dict:
    """Espera até `espera` s por uma tarefa esperando (a esteira abre o passo seguinte depois dos gates). Vazia, diz se
    a esteira terminou: nada aberto e nenhuma tarefa nova há TERMINOU_MIN."""
    await asyncio.to_thread(encerrar_mortas)
    t = await _esperar(lambda: _a_seguir(exceto), _espera(espera))
    if t is not None:
        return t
    return {"vazia": True, "terminou": await asyncio.to_thread(_terminou)}

