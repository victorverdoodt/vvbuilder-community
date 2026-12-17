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
"""

from __future__ import annotations

import asyncio
import re
import time
import uuid
from typing import Any, Callable

from . import db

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
ID = re.compile(r"^[\w-]{1,80}$")


class Erro(Exception):
    """Um pedido que não pode ser atendido: vira {"erro": msg} com o status (relay_api.py)."""

    def __init__(self, status: int, msg: str):
        super().__init__(msg)
        self.status, self.msg = status, msg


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


def publicar(job_id: int, tarefa_id: str | None, prompt: str, repo: str, mcps: list[str], passo: str | None) -> dict:
    """O kit publica o passo. O mesmo id de novo: nada muda enquanto a tarefa está aberta no mesmo passo; fechada (ou
    aberta num passo que não é mais o do job), é a continuação."""
    tid = tarefa_id or uuid.uuid4().hex
    if not ID.match(tid):
        raise Erro(400, "id de tarefa inválido")
    db.q("DELETE FROM relay_tarefas WHERE estado NOT IN ('esperando', 'em_andamento') AND ultima < now() - make_interval(days => %s)",
         RETENCAO_DIAS)
    nova = db.one("""INSERT INTO relay_tarefas (id, job_id, passo, prompt, repo, mcps) VALUES (%s, %s, %s, %s, %s, %s)
                     ON CONFLICT (id) DO NOTHING RETURNING id""", tid, job_id, passo, prompt, repo, db.j(mcps))
    if nova is not None:
        return {"id": tid}
    t = db.one("SELECT id, job_id, estado, passo FROM relay_tarefas WHERE id = %s", tid)
    if t is None or t["job_id"] != job_id:
        raise Erro(409, "esse id de tarefa é de outro job")
    if t["estado"] in ABERTAS and (not passo or passo == t["passo"]):
        return {"id": tid}
    # Um turno novo na mesma sessão (continuação da esteira): o pedido novo vem depois do antigo. As ações que o turno
    # anterior deixou sem resposta não rodam mais: quem esperava por elas recebe a falha.
    db.q("""UPDATE relay_acoes SET estado = 'pronta', ok = false, saida = 'o passo recomeçou antes de a ação rodar'
            WHERE tarefa_id = %s AND estado IN ('fila', 'rodando')""", tid)
    db.q("""UPDATE relay_tarefas SET prompt = prompt || %s, estado = 'esperando', passo = coalesce(%s, passo),
              repo = coalesce(nullif(%s, ''), repo), mcps = %s, motivo = NULL, criada = now(), ultima = now() WHERE id = %s""",
         CONTINUACAO + prompt, passo, repo, db.j(mcps), tid)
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
    db.q("UPDATE relay_acoes SET estado = 'pronta', ok = %s, saida = %s WHERE id = %s AND tarefa_id = %s AND estado IN ('fila', 'rodando')",
         bool(ok), str(saida or "")[:SAIDA_MAX], str(acao), tarefa_id)
    db.q("UPDATE relay_tarefas SET ultima = now() WHERE id = %s", tarefa_id)
    return {"ok": True}


def encerrar(job_id: int, tarefa_id: str, motivo: str) -> dict:
    """O kit tira a tarefa da fila (o chat parado por RELAY_OCIOSO_S, o passo cancelado). Quem esperava uma ação dela
    recebe a falha com o motivo."""
    _do_job(job_id, tarefa_id)
    motivo = str(motivo or "o passo acabou")[:500]
    db.q("UPDATE relay_tarefas SET estado = 'encerrada', motivo = %s WHERE id = %s AND estado IN ('esperando', 'em_andamento')",
         motivo, tarefa_id)
    db.q("UPDATE relay_acoes SET estado = 'pronta', ok = false, saida = %s WHERE tarefa_id = %s AND estado IN ('fila', 'rodando')",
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


PEGAR = "RETURNING id, repo, job_id, passo, prompt, mcps"


def pegar(tarefa_id: str | None = None) -> dict:
    """O chat assume um passo (em_andamento). Sem id, o mais antigo esperando; com id, também um em andamento (a
    conferência agendada retoma o largado)."""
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


def _do_chat(tarefa_id: str | None) -> dict:
    """A tarefa de uma ação do chat: a do id, ou, sem id, a em andamento mais recente. Fora de em_andamento: 409."""
    if tarefa_id:
        t = db.one("SELECT id, estado FROM relay_tarefas WHERE id = %s", tarefa_id)
    else:
        t = db.one("SELECT id, estado FROM relay_tarefas WHERE estado = 'em_andamento' ORDER BY ultima DESC LIMIT 1")
    if t is None:
        raise Erro(404, "Nenhuma tarefa em andamento." if not tarefa_id else f"Nenhuma tarefa {tarefa_id}.")
    if t["estado"] != "em_andamento":
        raise Erro(409, f"A tarefa {t['id']} está '{t['estado']}': pegue uma tarefa antes.")
    return t


def _pedir(tarefa_id: str, tipo: str, args: dict) -> str:
    aid = uuid.uuid4().hex[:12]
    db.q("INSERT INTO relay_acoes (id, tarefa_id, tipo, args) VALUES (%s, %s, %s, %s)", aid, tarefa_id, tipo, db.j(args))
    db.q("UPDATE relay_tarefas SET acoes = acoes + 1, ultima = now() WHERE id = %s", tarefa_id)
    return aid


def _ler(acao_id: str) -> dict | None:
    """O resultado pronto, uma vez só: quem lê marca entregue (de duas leituras ao mesmo tempo, só uma leva)."""
    r = db.one("UPDATE relay_acoes SET estado = 'entregue' WHERE id = %s AND estado = 'pronta' RETURNING ok, saida", acao_id)
    return None if r is None else {"acao_id": acao_id, "pronta": True, "ok": bool(r["ok"]), "saida": r["saida"] or ""}


async def _resultado_da(acao_id: str, espera: Any) -> dict:
    r = await _esperar(lambda: _ler(acao_id), _espera(espera))
    return r if r is not None else {"acao_id": acao_id, "pronta": False}


def _iniciar(tarefa_id: str | None, tipo: str, args: dict) -> str:
    return _pedir(_do_chat(tarefa_id)["id"], tipo, args)


async def acao(tarefa_id: str | None, tipo: str, args: dict, espera: Any = None) -> dict:
    """Uma ação do chat no repositório da tarefa: entra na fila do kit e espera o resultado até `espera` s; sem ele,
    o chat chama aguardar (GET /api/relay/acoes/{acao_id})."""
    if tipo not in TIPOS:
        raise Erro(400, f"tipo de ação desconhecido: {tipo}; os tipos: {', '.join(sorted(TIPOS))}")
    aid = await asyncio.to_thread(_iniciar, tarefa_id, tipo, args)
    return await _resultado_da(aid, espera)


def _tocar(acao_id: str) -> bool:
    a = db.one("SELECT tarefa_id FROM relay_acoes WHERE id = %s AND estado <> 'entregue'", acao_id)
    if a is None:
        return False
    db.q("UPDATE relay_tarefas SET ultima = now() WHERE id = %s", a["tarefa_id"])  # o chat esperando não está parado
    return True


async def aguardar(acao_id: str, espera: Any = None) -> dict:
    if not await asyncio.to_thread(_tocar, acao_id):
        raise Erro(404, "Essa ação não existe ou o resultado já foi entregue.")
    return await _resultado_da(acao_id, espera)


def _iniciar_entrega(tarefa_id: str | None, resumo: str) -> str:
    t = _do_chat(tarefa_id)
    aid = _pedir(t["id"], "entregar", {"resumo": resumo})
    db.q("UPDATE relay_tarefas SET estado = 'entregue' WHERE id = %s", t["id"])
    return aid


async def entregar(tarefa_id: str | None, resumo: str, espera: Any = None) -> dict:
    """Termina o passo: o resumo vira a resposta do agente na esteira. A tarefa sai de em_andamento na hora (a próxima
    da fila já pode ser pega); o resultado diz se o kit recebeu."""
    aid = await asyncio.to_thread(_iniciar_entrega, tarefa_id, resumo)
    return await _resultado_da(aid, espera)


def desistir(tarefa_id: str | None, motivo: str) -> dict:
    t = _do_chat(tarefa_id)
    _pedir(t["id"], "desistir", {"motivo": motivo})
    db.q("UPDATE relay_tarefas SET estado = 'desistiu' WHERE id = %s", t["id"])
    return {"ok": True}


def _a_seguir(exceto: str | None) -> dict | None:
    t = db.one("SELECT id, repo FROM relay_tarefas WHERE estado = 'esperando' AND id <> %s ORDER BY criada LIMIT 1", exceto or "")
    return None if t is None else {"tarefa_id": t["id"], "repo": t["repo"]}


def _terminou() -> bool:
    r = db.one("""SELECT EXISTS (SELECT 1 FROM relay_tarefas WHERE estado IN ('esperando', 'em_andamento')) AS abertas,
                         coalesce(max(criada) < now() - make_interval(mins => %s), true) AS parada FROM relay_tarefas""", TERMINOU_MIN)
    return bool(r) and not r["abertas"] and bool(r["parada"])


async def proxima(espera: Any = None, exceto: str | None = None) -> dict:
    """Espera até `espera` s por uma tarefa esperando (a esteira abre o passo seguinte depois dos gates). Vazia, diz se
    a esteira terminou: nada aberto e nenhuma tarefa nova há TERMINOU_MIN."""
    await asyncio.to_thread(encerrar_mortas)
    t = await _esperar(lambda: _a_seguir(exceto), _espera(espera))
    if t is not None:
        return t
    return {"vazia": True, "terminou": await asyncio.to_thread(_terminou)}

