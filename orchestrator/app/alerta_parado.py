"""O job parado: o orquestrador percebe sozinho quando um job deixa de andar, tenta resolver pelos caminhos que já existem e
só chama o dono no caso extremo.

DW3, 27/11: quem percebia o job parado era uma sessão do Claude no PC do dono, consultando o painel de tempos em tempos.
A sessão caiu, e dois jobs ficaram uns 10 h parados sem ninguém saber. Este vigia roda no líder (replicas.leader_loop, o
mesmo escalonador do tique.py), de TICK_S em TICK_S, e olha todos os jobs, de projeto ou não:

    falhou      o job terminou em failed, gates_failed ou release_failed (só os que mudaram nas últimas 24 h)
    teto        o job parou no teto de gasto (budget_exceeded: o do job, o do projeto ou o do mês do cliente)
    nota        o job aguarda a nota do gerente (jobs.result.esperar_nota, espera_nota.py)
    revisao     o job está no painel de aprovação (awaiting_approval) com bloqueante do Revisor ou da auditoria da prova
    cota        o passo espera a cota do provedor voltar (jobs.result.esperando_cota, grafo_despacho.esperar_cota)
    desconhecido  um passo do job está em estado desconhecido (parada.py): sem sinal do worker e sem prova de que o agente
                parou; vem antes dos outros tipos
    sem_evento  o job está rodando sem evento novo (job_events) há mais de alerta_sem_evento_min minutos (regra do painel;
                padrão SEM_EVENTO_MIN, 30; 0 desliga só esta checagem)

O job parado pelo botão de parar (paused sem a espera da nota) fica de fora: quem apertou o botão já sabe.

O que o orquestrador tenta sozinho (plano), sempre por um caminho que já existe:

    falhou (failed: falha do worker ou erro da esteira)     o Retomar do job, do último checkpoint (api_jobs.retry)
    gates_failed fora de projeto                            os gates de novo sobre a principal de agora, sem correção a
                                                            mais (api_jobs.retomar_nos_gates)
    falhou num item de projeto, sem falha do worker         nada: o projeto já segue o item com outra tentativa
                                                            (projetos.TENTATIVAS); o projeto parado escala
    nota da esteira (esperar_nota.auto), passado o prazo    a nota da esteira entra (notas_gerente.adicionar, o caminho
                                                            de espera_nota.vencidas)
    revisao                                                 pede mudança com os bloqueantes (a decisão do painel com
                                                            changes, que nunca aprova)
    sem_evento sem passo na fila nem rodando                a condução do job de novo (conducao.start, como a adoção)

Cada tentativa vira um evento do job. São no máximo alerta_tentativas_max por job e tipo de parada (padrão 2, somando
os episódios), com alerta_espaco_min minutos entre elas (padrão 10), e a ação que deu erro não se repete. As tentativas
nunca mudam teste, gate, critério nem teto, não juntam PR, não aprovam e não mexem em produção, deploy nem worker.

Sem worker no ar, ou com um passo do job em estado desconhecido, antes de qualquer ação vem a escada da recuperação
(recuperacao_worker.py): esperar o sinal (alerta_worker_espera_min), tirar a drenagem que um script automático deixou e
pedir ao vigia local da máquina o reinício do contêiner com a mesma imagem (até alerta_worker_reinicios_max vezes). Os
degraus da escada não contam no limite das tentativas. A escada não devolve passo para a fila: o silêncio não prova que
o agente parou (parada.py). O reinício pedido é a prova (o boot do worker devolve os passos dele); sem ele, o dono é
chamado para ligar a máquina ou confirmar a parada.

O job cujo disjuntor abriu (três falhas de início na mesma cadeia, parada.py) escala na hora, sem tentativa: o Retomar
automático não o reabre, só a pessoa.

A cota do provedor que acabou é do dono (recarregar o saldo, colar outra chave ou trocar o modelo): escala na hora, sem
tentativa, e fecha quando o passo volta a rodar. A condução do job que está viva (jobs.driver com sinal) não é
conduzida de novo: o "já está rodando" não é tentativa (DW3, 28/11: os jobs 717 e 718 esperavam a cota da Anthropic, o
alerta tentou conduzir, ganhou "O job já está rodando." e chamou o dono com "olhar o job e decidir").

O dono é chamado (escalado) só quando: as tentativas acabaram e o job segue parado; a saída depende dele (subir o teto,
a cota do provedor, o deploy ou a produção que falhou, a nota que uma pessoa pediu, o projeto parado, o passo que roda com sinal e sem
evento, o passo que ninguém pega); ou a escada da recuperação acabou e nenhum worker voltou. O aviso diz o que foi
tentado e o que falta.

Cada parada é um episódio na tabela alertas_job, no máximo um aberto por job (índice único parcial): reiniciar o
orquestrador ou trocar de líder não repete nada. O estado do episódio é resolvendo (tentativas em curso), resolvido (o
job andou, ou o projeto cuida dele, sem chamar o dono) ou escalado; anterior é o job parado desde antes de o alerta
existir, que só fica gravado. Quando o job anda, o episódio fecha; só o escalado ganha o aviso "voltou a andar". Se ele
passa direto de uma parada para outra, o episódio velho fecha calado e o novo começa.

O aviso sai pelo canal do vigia (status.py): o webhook de VVBUILDER_AVISOS_URL (JSON com content e text, o formato do
Discord e do Slack) e, no projeto com o vigia ligado, os avisos do projeto. O comentário no ticket (tickets.notify) não
serve: ele fala com quem pediu a mudança, e o job de projeto não tem ticket.

    GET /api/alertas/jobs              os episódios abertos, com o estado e as tentativas
    GET /api/alertas/jobs?todos=true   os últimos 100, abertos e fechados
"""

from __future__ import annotations

import time
from typing import Callable

from fastapi import APIRouter

from . import db, parada

router = APIRouter()

SCHEMA = """
CREATE TABLE IF NOT EXISTS alertas_job (
  id bigserial PRIMARY KEY,
  job_id int NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  tipo text NOT NULL,
  texto text NOT NULL,
  estado text NOT NULL DEFAULT 'resolvendo',
  tentativas jsonb NOT NULL DEFAULT '[]',
  precisa text,
  escalado_em timestamptz,
  desde timestamptz NOT NULL DEFAULT now(),
  voltou_em timestamptz,
  fim text
);
CREATE UNIQUE INDEX IF NOT EXISTS alertas_job_aberto ON alertas_job (job_id) WHERE voltou_em IS NULL;
CREATE TABLE IF NOT EXISTS alertas_job_inicio (id int PRIMARY KEY DEFAULT 1 CHECK (id = 1), em timestamptz NOT NULL DEFAULT now());
INSERT INTO alertas_job_inicio DEFAULT VALUES ON CONFLICT DO NOTHING;
"""

TICK_S = 60.0
SEM_EVENTO_MIN = 30.0   # o padrão da regra alerta_sem_evento_min (db.DEFAULT_SETTINGS)
TENTATIVAS_MAX = 2      # o padrão da regra alerta_tentativas_max
ESPACO_MIN = 10.0       # o padrão da regra alerta_espaco_min
WORKER_ESPERA_MIN = 5.0  # o padrão da regra alerta_worker_espera_min
REINICIOS_MAX = 2       # o padrão da regra alerta_worker_reinicios_max
JANELA_RECUPERACAO_H = 6  # os degraus da escada do worker contam para o job nesta janela (somando os episódios)
FALHAS = ("failed", "gates_failed", "release_failed")
JANELA_FALHA_H = 24  # a falha mais velha que isto não abre episódio (o histórico de falhas não volta a tocar)
PREFIXO = "Job parado: "  # os eventos deste módulo; o "sem evento novo" não os conta
ROTULOS = {"falhou": "a falha", "teto": "o teto de gasto", "nota": "a espera da nota do gerente",
           "revisao": "o painel de aprovação com bloqueante", "cota": "a espera da cota do provedor",
           "sem_evento": "o tempo sem evento novo", "desconhecido": "o estado desconhecido de um passo"}
NOMES_ACOES = {"retomar": "o Retomar do job (do último checkpoint)", "gates_de_novo": "os gates de novo sobre a principal",
               "nota_automatica": "a nota da esteira", "pedir_mudanca": "pedir mudança com os bloqueantes",
               "conduzir": "a condução do job de novo",
               "devolver_fila": "devolver para a fila os passos presos no worker sem sinal (até 12/2026)",
               "liberar_drenagem": "tirar a drenagem automática que ficou para trás",
               "pedir_reinicio": "pedir o reinício do contêiner do worker ao vigia local (a mesma imagem)"}
RECUPERACAO = ("devolver_fila", "liberar_drenagem", "pedir_reinicio")


def init() -> None:
    db.script(SCHEMA)
    from . import replicas
    replicas.leader_loop("alerta_parado", vigiar, TICK_S)


def _num(regras: dict, chave: str, padrao: float) -> float:
    v = regras.get(chave)
    try:
        return max(0.0, float(v)) if v is not None and not isinstance(v, bool) else padrao
    except (TypeError, ValueError):
        return padrao


def limites(regras: dict | None = None) -> dict:
    """As regras do painel (PUT /api/settings), com o padrão do módulo quando faltam ou não são número."""
    r = db.settings() if regras is None else regras
    return {"sem_evento_min": _num(r, "alerta_sem_evento_min", SEM_EVENTO_MIN),
            "tentativas_max": int(_num(r, "alerta_tentativas_max", TENTATIVAS_MAX)),
            "espaco_min": _num(r, "alerta_espaco_min", ESPACO_MIN),
            "worker_espera_min": _num(r, "alerta_worker_espera_min", WORKER_ESPERA_MIN),
            "reinicios_max": int(_num(r, "alerta_worker_reinicios_max", REINICIOS_MAX))}


def _bloqueantes(campo: str) -> str:
    return (f"(SELECT count(*) FROM jsonb_array_elements(CASE WHEN jsonb_typeof(j.result->'{campo}'->'findings') = 'array' "
            f"THEN j.result->'{campo}'->'findings' ELSE '[]'::jsonb END) f WHERE f->>'gravidade' = 'bloqueante')")


def situacao(job: dict, agora: float, sem_evento_min: float | None = None) -> tuple[str, str] | None:
    """A parada do job agora (tipo, texto), ou None se ele anda. `job` traz id, title, status, current_step, espera_por
    (quem pôs o job para aguardar a nota, ou None), bloqueantes e ultimo_s (o último evento, em epoch)."""
    sem_evento_min = SEM_EVENTO_MIN if sem_evento_min is None else sem_evento_min
    nome = f"Job #{job['id']} ({str(job.get('title') or '')[:80]})"
    st, passo = job["status"], job.get("current_step")
    em = f" em {passo}" if passo else ""
    d = job.get("desconhecido")
    if isinstance(d, dict) and st != "cancelled":
        return "desconhecido", (f"{nome}: o passo {d.get('key')} está em estado desconhecido em {d.get('worker') or '?'} "
                                "(sem sinal e sem prova de que o agente parou).")
    if st in FALHAS:
        return "falhou", f"{nome} parou: terminou em {st}{em}."
    if st == "budget_exceeded":
        return "teto", f"{nome} parou no teto de gasto{em}."
    if job.get("espera_por") is not None and st in ("paused", "running", "queued"):
        return "nota", f"{nome} aguarda a nota do gerente (pedido de {job['espera_por'] or 'painel'})."
    if st == "awaiting_approval" and int(job.get("bloqueantes") or 0) > 0:
        return "revisao", f"{nome} está no painel de aprovação com {job['bloqueantes']} achado(s) bloqueante(s) do Revisor ou da auditoria."
    cota = job.get("cota")
    if isinstance(cota, dict) and st in ("running", "queued"):
        return "cota", f"{nome} espera a cota de {cota.get('provedor') or '?'} voltar{em}."
    if st == "running" and sem_evento_min > 0 and job.get("ultimo_s") is not None:
        parado_min = (agora - float(job["ultimo_s"])) / 60
        if parado_min > sem_evento_min:
            return "sem_evento", f"{nome} está rodando{em} sem evento novo há {parado_min:.0f} min."
    return None


def plano(job: dict, tipo: str, ctx: dict) -> tuple[str, str]:
    """O que fazer com a parada: ("acao", nome em ACOES), ("esperar", motivo), ("resolvido", motivo) ou ("escalar", o que
    o dono precisa fazer). `ctx`: agora, worker_no_ar, projeto_parado, ultima_s (a última tentativa, 0 sem nenhuma) e
    espaco_s. Puro: as ações só saem daqui, e nenhuma muda teto, teste, gate ou critério, aprova, junta ou faz deploy."""
    st = job["status"]
    projeto = job.get("projeto") is not None
    if tipo == "cota":
        c = job.get("cota") or {}
        prov = c.get("provedor") or "?"
        volta = f" (o provedor disse que volta em {c['volta']})" if c.get("volta") else ""
        return "escalar", (f"recarregar o saldo do provedor {prov} ou colar outra chave em Regras / trocar o modelo{volta}; "
                           "o passo roda sozinho quando a cota voltar")
    if tipo == "teto":
        return "escalar", "subir o teto (do job, do projeto ou do mês do cliente) e retomar: o gasto é decisão do dono"
    if job.get("disjuntor") and tipo in ("falhou", "sem_evento", "desconhecido"):
        dj = job["disjuntor"]
        return "escalar", (f"o disjuntor da cadeia {dj.get('cadeia')} abriu ({dj.get('falhas')} falhas de início em {dj.get('key')}): "
                           "olhar a máquina e o erro, e reabrir pelo Retomar do job no painel ou do projeto (o automático não reabre)")
    if tipo == "desconhecido":
        d = job.get("desconhecido") or {}
        r = recuperar(ctx)
        if r[0] != "escalar":
            return r
        return "escalar", (f"o passo {d.get('key')} ficou sem sinal em {d.get('worker') or '?'} e não há prova de que o agente "
                           "parou: ligar a máquina ou o vigia local (o passo volta sozinho com o sinal ou o reinício) ou, se ela "
                           f"parou mesmo, confirmar a parada (POST /api/tasks/{d.get('id')}/parou)")
    if tipo == "falhou":
        if st == "release_failed":
            return "escalar", "o deploy ou a produção falhou: refazer pelo Retomar ou pelo VVCloud é do dono"
        if projeto and not job.get("falha_infra"):
            if ctx.get("projeto_parado"):
                return "escalar", "o projeto parou (tentativas do item ou outro motivo): Retomar do projeto"
            return "resolvido", "o projeto segue o item com outra tentativa"
        acao = "gates_de_novo" if st == "gates_failed" and not projeto else "retomar"
    elif tipo == "nota":
        e = job.get("espera") or {}
        if not e.get("auto"):
            return "escalar", "escrever a nota que foi pedida (POST /api/jobs/{id}/nota) ou soltar a espera"
        from . import espera_nota
        if float(e.get("desde") or 0) + espera_nota.PRAZO_S > ctx["agora"]:
            return "esperar", "o prazo da nota da esteira ainda corre"
        acao = "nota_automatica"
    elif tipo == "revisao":
        acao = "pedir_mudanca"
    else:  # sem_evento
        if not ctx.get("worker_no_ar"):
            return recuperar(ctx)
        if job.get("passo") == "running":
            return "escalar", "o passo roda com sinal do worker e sem evento novo: olhar o agente ou cancelar o passo"
        if job.get("passo") == "queued":
            if ctx.get("worker_no_ar") and ctx.get("ultima_s") and ctx["agora"] - ctx["ultima_s"] < ctx.get("espaco_s", 0):
                return "esperar", "o passo voltou para a fila há pouco"
            if ctx.get("worker_no_ar"):
                return "escalar", "o passo está na fila e nenhuma máquina o pega (memória, afinidade ou drenagem)"
        if job.get("conduzido"):
            # A condução está viva (jobs.driver com sinal): conducao.start daria "O job já está rodando.".
            return "escalar", ("a condução do job está viva, sem passo na fila nem rodando e sem evento novo: olhar o job "
                               "(conduzir de novo não cabe)")
        acao = "conduzir"
    if not ctx.get("worker_no_ar"):
        return recuperar(ctx)
    return "acao", acao


def recuperar(ctx: dict) -> tuple[str, str]:
    """A escada da recuperação do worker (recuperacao_worker.py), um degrau por volta. `ctx`: agora, desde_s (o começo
    do episódio), recuperacao (os degraus já feitos neste episódio), drenados_auto, mortos, espera_s, espaco_s e
    reinicios_max. Nunca reinicia a máquina, o Docker ou o WSL, nem troca a imagem."""
    feitas = ctx.get("recuperacao") or []
    if ctx["agora"] - ctx.get("desde_s", ctx["agora"]) < ctx.get("espera_s", 0):
        return "esperar", "esperando o sinal do worker voltar"
    if ctx.get("drenados_auto") and not any(t["acao"] == "liberar_drenagem" for t in feitas):
        return "acao", "liberar_drenagem"
    pedidos = [t for t in feitas if t["acao"] == "pedir_reinicio"]
    ultimo = max((float(t.get("em") or 0) for t in pedidos), default=0.0)
    if pedidos and ctx["agora"] - ultimo < ctx.get("espaco_s", 0):
        return "esperar", "esperando o worker voltar do reinício"
    if ctx.get("mortos") and len(pedidos) < ctx.get("reinicios_max", 0) and all(t.get("ok") for t in pedidos):
        return "acao", "pedir_reinicio"
    return "escalar", ("nenhum worker no ar depois da recuperação (worker offline): ligar a máquina ou o vigia local, "
                       "ou olhar o contêiner do worker")


# ------------------------------------------------------------------ as ações (todas por caminhos que já existem)

def _retomar(job: dict) -> None:
    from . import api_jobs
    api_jobs.retomar_automatico(job["id"])  # sem mais_fixes e sem reabrir o disjuntor: o max_fixes do job não muda


def _gates_de_novo(job: dict) -> None:
    from . import api_jobs
    api_jobs.retomar_nos_gates(job["id"])  # sem mais_fixes; os gates são os do repositório, sem mudança


def _nota_automatica(job: dict) -> None:
    from . import notas_gerente
    notas_gerente.adicionar(job["id"], (job.get("espera") or {})["auto"], "esteira (job parado)")


NOTA_MUDANCA = ("Pedido automático do orquestrador (job parado no painel de aprovação): corrija os achados bloqueantes do "
                "Revisor e da auditoria da última revisão, sem mudar testes, gates nem o critério do item.")


def _pedir_mudanca(job: dict) -> None:
    from . import api_jobs
    api_jobs.decide(job["id"], api_jobs.Decision(approved=False, changes=True, note=NOTA_MUDANCA, by="job parado"))


def _conduzir(job: dict) -> None:
    from . import conducao
    conducao.start(job["id"], None)


def _recuperacao(nome: str) -> Callable[[dict], None]:
    def acao(job: dict) -> None:
        from . import recuperacao_worker
        getattr(recuperacao_worker, nome)()
    return acao


ACOES: dict[str, Callable[[dict], None]] = {"retomar": _retomar, "gates_de_novo": _gates_de_novo,
                                            "nota_automatica": _nota_automatica, "pedir_mudanca": _pedir_mudanca,
                                            "conduzir": _conduzir, **{n: _recuperacao(n) for n in RECUPERACAO}}


# ------------------------------------------------------------------ a volta

def _jobs() -> list[dict]:
    """Os jobs que podem estar parados agora e os que têm episódio aberto (para fechar quando andarem)."""
    return db.q(f"""SELECT j.id, j.title, j.status, j.current_step, j.ticket,
                           CASE WHEN j.result ? 'esperar_nota' THEN coalesce(j.result->'esperar_nota'->>'by', '') END AS espera_por,
                           j.result->'esperar_nota' AS espera, j.result ? 'falha_infra' AS falha_infra,
                           j.result->'esperando_cota' AS cota,
                           (j.driver IS NOT NULL AND j.driver_seen > now() - make_interval(secs => {_lease_conducao()})) AS conduzido,
                           {_bloqueantes('critique')} + {_bloqueantes('auditoria')} AS bloqueantes,
                           extract(epoch FROM coalesce((SELECT e.at FROM job_events e WHERE e.job_id = j.id AND e.text NOT LIKE %s
                                                        ORDER BY e.id DESC LIMIT 1), j.updated_at))::float AS ultimo_s,
                           (SELECT t.status FROM tasks t WHERE t.job_id = j.id AND t.status IN ('queued', 'running')
                             ORDER BY t.status = 'running' DESC LIMIT 1) AS passo,
                           (SELECT jsonb_build_object('id', t.id, 'key', t.key, 'worker', t.worker) FROM tasks t
                             WHERE t.job_id = j.id AND t.desconhecido_em IS NOT NULL ORDER BY t.id LIMIT 1) AS desconhecido,
                           (SELECT jsonb_build_object('id', d.id, 'cadeia', d.cadeia, 'key', d.key, 'falhas', d.falhas) FROM disjuntores d
                             WHERE d.reaberto_em IS NULL AND d.cadeia = {parada.sql_cadeia('j')}) AS disjuntor,
                           j.updated_at < (SELECT em FROM alertas_job_inicio) AS de_antes
                    FROM jobs j
                    -- O job com uma pessoa no terminal (assumir.py) não é parado: o que valer é o que ela devolver.
                    WHERE NOT (j.result ? 'assumido') AND ((j.status = ANY(%s) AND j.updated_at > now() - make_interval(hours => %s))
                       OR j.status IN ('budget_exceeded', 'awaiting_approval', 'running')
                       OR (j.status IN ('paused', 'queued') AND j.result ? 'esperar_nota')
                       OR j.id IN (SELECT job_id FROM alertas_job WHERE voltou_em IS NULL)
                       OR (j.status <> 'cancelled' AND j.id IN (SELECT job_id FROM tasks WHERE desconhecido_em IS NOT NULL)))
                    ORDER BY j.id""", PREFIXO + "%", list(FALHAS), JANELA_FALHA_H)


def _lease_conducao() -> int:
    from . import replicas
    return replicas.LEASE_S


def worker_no_ar() -> bool:
    """Alguma máquina viva (sinal dentro do lease) e sem drenagem pode pegar o passo que a ação põe na fila."""
    from . import drenagem, leases

    return db.one(f"""SELECT EXISTS (SELECT 1 FROM workers w WHERE w.last_seen > now() - make_interval(secs => {leases.LEASE_S})
                                     AND NOT {drenagem.sql_drenando('w.name')}) AS x""")["x"]


def _projeto(job: dict) -> int | None:
    t = job.get("ticket") or {}
    try:
        return int(t["projeto"]) if t.get("kind") == "projeto" and t.get("projeto") not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _mandar(job: dict, chave: str, texto: str) -> None:
    """Pelo canal do vigia: o webhook (VVBUILDER_AVISOS_URL) e, no projeto com o vigia ligado, a linha dos avisos do
    projeto. Sem o vigia, nada entra nos avisos do projeto: a primeira volta do vigia, ligado depois, conta com eles vazios."""
    from . import esteira_nova, status, tickets

    texto = f"{texto} {tickets.link(job['id'])}"
    pid = job.get("projeto")
    if pid is not None and "vigia" in esteira_nova.ligadas(pid):
        status.avisar(pid, "job_parado", chave, texto, {"job": job["id"]})
        return
    db.log("alerta_parado", texto, "warn")
    if status.AVISOS_URL:
        status.enviar(texto)


def _historico(job_id: int, tipo: str) -> list[dict]:
    """As tentativas do job neste tipo de parada, em todos os episódios: o limite e o "não repetir o que deu erro" valem
    para o job (a ação que fez o job andar e ele parou de novo conta)."""
    rows = db.q("SELECT tentativas FROM alertas_job WHERE job_id = %s AND tipo = %s ORDER BY id", job_id, tipo)
    return [t for r in rows for t in (r["tentativas"] or [])]


def _escalar(ep: dict, job: dict, texto: str, precisa: str, tentadas: list[dict]) -> None:
    feitas = "; ".join(f"{NOMES_ACOES.get(t['acao'], t['acao'])} ({'feita' if t.get('ok') else 'erro: ' + str(t.get('erro'))[:120]})"
                       for t in tentadas if t.get("conta", True)) or "nada (a saída é do dono)"
    db.q("UPDATE alertas_job SET estado = 'escalado', escalado_em = now(), precisa = %s WHERE id = %s", precisa[:1000], ep["id"])
    db.event(job["id"], "error", f"{PREFIXO}chamei o dono. Tentei: {feitas}. Falta: {precisa}.")
    _mandar(job, f"alerta:{ep['id']}:escalou", f"{texto} Tentei: {feitas}. Preciso de você: {precisa}.")
    from . import webhook_espera
    webhook_espera.chamado(job, f"alerta:{ep['id']}", f"{texto} Preciso de você: {precisa}.")


def _tentar(ep: dict, job: dict, tipo: str, texto: str, ctx: dict, lim: dict) -> None:
    """Uma volta de um episódio que ainda resolve: a próxima ação, se cabe, ou a escalada."""
    todas = _historico(job["id"], tipo)
    no_job = [t for t in todas if t["acao"] not in RECUPERACAO]  # o espaço é das ações no job
    tentadas = [t for t in no_job if t.get("conta", True)]  # o limite: o "já está rodando" não conta
    ctx = {**ctx, "ultima_s": max((float(t.get("em") or 0) for t in no_job), default=0.0), "espaco_s": lim["espaco_min"] * 60}
    if not ctx.get("worker_no_ar") or tipo == "desconhecido":
        from . import recuperacao_worker as rw
        # Os degraus valem para o job nas últimas JANELA_RECUPERACAO_H: o passo devolvido à fila gera um evento, o
        # episódio fecha como se o job andasse, e o próximo episódio continua a escada de onde ela estava.
        e = db.one("SELECT extract(epoch FROM desde)::float AS desde_s FROM alertas_job WHERE id = %s", ep["id"])
        janela = ctx["agora"] - JANELA_RECUPERACAO_H * 3600
        ctx.update(desde_s=e["desde_s"],
                   recuperacao=[t for t in todas if t["acao"] in RECUPERACAO and float(t.get("em") or 0) > janela],
                   drenados_auto=bool(rw.drenados_auto()), mortos=bool(rw.mortos()),
                   espera_s=lim["worker_espera_min"] * 60, reinicios_max=lim["reinicios_max"])
    tipo_plano, valor = plano(job, tipo, ctx)
    if tipo_plano == "esperar":
        return
    if tipo_plano == "resolvido":
        db.q("UPDATE alertas_job SET estado = 'resolvido' WHERE id = %s", ep["id"])
        db.event(job["id"], "info", f"{PREFIXO}sem ação: {valor}.")
        return
    if tipo_plano == "escalar":
        _escalar(ep, job, texto, valor, todas)
        return
    if valor in RECUPERACAO:  # a escada já cuida do degrau, do espaço e do limite dela
        _executar(ep, job, valor, ctx["agora"], "recuperação do worker")
        return
    falhou_antes = any(t["acao"] == valor and not t.get("ok") for t in tentadas)
    if falhou_antes or len(tentadas) >= lim["tentativas_max"]:
        motivo = (f"{NOMES_ACOES[valor]} já deu erro" if falhou_antes else
                  "as tentativas automáticas estão desligadas (alerta_tentativas_max = 0)" if not lim["tentativas_max"] else
                  f"as {len(tentadas)} tentativa(s) automáticas acabaram e o job segue parado")
        _escalar(ep, job, texto, f"{motivo}: olhar o job e decidir", todas)
        return
    if ctx["ultima_s"] and ctx["agora"] - ctx["ultima_s"] < ctx["espaco_s"]:
        return
    _executar(ep, job, valor, ctx["agora"], f"tentativa {len(tentadas) + 1} de {lim['tentativas_max']}")


def _executar(ep: dict, job: dict, valor: str, agora: float, rotulo: str) -> None:
    """Roda a ação e grava no episódio e num evento do job; a que dá erro fica marcada e não se repete."""
    try:
        ACOES[valor](job)
        t = {"acao": valor, "em": agora, "ok": True}
        db.event(job["id"], "info", f"{PREFIXO}{rotulo}: {NOMES_ACOES[valor]}.")
    except Exception as e:  # noqa: BLE001 - a ação que deu erro não se repete; a próxima volta escala
        erro = str(getattr(e, "detail", None) or e)[:300]
        if valor == "conduzir" and "já está rodando" in erro:
            # A condução pegou o job entre a leitura e a ação: não é tentativa nem erro (só marca o espaço).
            t = {"acao": valor, "em": agora, "ok": True, "conta": False, "nota": erro}
            db.event(job["id"], "info", f"{PREFIXO}a condução do job já estava viva ({erro}); não conta como tentativa.")
        else:
            t = {"acao": valor, "em": agora, "ok": False, "erro": erro}
            db.event(job["id"], "error", f"{PREFIXO}{rotulo} ({NOMES_ACOES[valor]}) deu erro: {t['erro']}")
    db.q("UPDATE alertas_job SET tentativas = tentativas || %s WHERE id = %s", db.j([t]), ep["id"])


def vigiar(agora: float | None = None) -> list[tuple[int, str]]:
    """Uma volta: abre os episódios novos, tenta ou escala os que resolvem e fecha os que andaram. Devolve as aberturas
    e as voltas, (job, "tipo" ou "voltou:tipo")."""
    agora = time.time() if agora is None else agora
    lim = limites()
    no_ar = None
    abertos = {r["job_id"]: r for r in db.q("SELECT id, job_id, tipo, estado, desde FROM alertas_job WHERE voltou_em IS NULL")}
    mudou = []
    for job in _jobs():
        job["projeto"] = _projeto(job)
        agora_ = situacao(job, agora, lim["sem_evento_min"])
        ep = abertos.get(job["id"])
        if ep and not (agora_ and ep["tipo"] == agora_[0]):
            estado = ep["estado"] if ep["estado"] in ("escalado", "anterior") else "resolvido"
            fechou = db.one("UPDATE alertas_job SET voltou_em = now(), fim = %s, estado = %s WHERE id = %s AND voltou_em IS NULL "
                            "RETURNING id", "trocou" if agora_ else "andou", estado, ep["id"])
            if fechou and not agora_:
                mudou.append((job["id"], f"voltou:{ep['tipo']}"))
                if ep["estado"] == "escalado":
                    minutos = max(0.0, agora - ep["desde"].timestamp()) / 60
                    em = f" em {job['current_step']}" if job.get("current_step") else ""
                    _mandar(job, f"alerta:{ep['id']}:voltou",
                            f"Job #{job['id']} ({str(job.get('title') or '')[:80]}) voltou a andar: saiu de {ROTULOS[ep['tipo']]} "
                            f"({minutos:.0f} min desde a parada); agora {job['status']}{em}.")
            ep = None
        if not agora_:
            continue
        tipo, texto = agora_
        if ep is None:
            novo = db.one("""INSERT INTO alertas_job (job_id, tipo, texto, estado) VALUES (%s, %s, %s, %s)
                             ON CONFLICT (job_id) WHERE voltou_em IS NULL DO NOTHING RETURNING id, estado""",
                          job["id"], tipo, texto[:4000], "anterior" if job.get("de_antes") else "resolvendo")
            if novo is None:
                continue
            mudou.append((job["id"], tipo))
            ep = dict(novo)
        if ep["estado"] != "resolvendo":
            continue
        if no_ar is None:
            no_ar = worker_no_ar()
        parado = job["projeto"] is not None and (db.one("SELECT status FROM projetos WHERE id = %s", job["projeto"])
                                                 or {}).get("status") == "parado"
        _tentar(ep, job, tipo, texto, {"agora": agora, "worker_no_ar": no_ar, "projeto_parado": parado}, lim)
    return mudou


@router.get("/api/alertas/jobs")
def listar(todos: bool = False):
    return db.q(f"""SELECT a.id, a.job_id, j.title, j.status, a.tipo, a.estado, a.texto, a.tentativas, a.precisa, a.escalado_em,
                           a.desde, a.voltou_em, a.fim
                    FROM alertas_job a JOIN jobs j ON j.id = a.job_id
                    {'' if todos else 'WHERE a.voltou_em IS NULL'} ORDER BY a.id DESC LIMIT 100""")
