"""A conversa do painel: falar com um agente sobre um repositório, turno a turno, com a esteira por baixo.

Cada conversa é um job de tipo "conversa" (ticket.kind), sem o grafo, como a análise de log (analysis.py): cada mensagem
da pessoa vira o passo "conversa" com a chave turno-N, que passa pelo mesmo despacho dos outros (graph.dispatch): o
roteador e os limites de uso no agente Automático, a espera da cota, o teto de gasto e o botão de parar (budget.py), o
sandbox sem chaves e o portão no worker, e a trilha de auditoria. O job fica na máquina que pegou o primeiro turno (a
pasta e a sessão da CLI estão nela); cada turno continua a sessão do anterior (o resume do Fixer) e, se ela não abre (o
job mudou de máquina), o worker segue numa sessão nova com o prompt completo, que traz o histórico.

Dois modos, escolhidos ao abrir: "leitura" (o worker desfaz o que o agente mudar) e "edicao" (as mudanças ficam na pasta
do job, de turno em turno). A conversa nunca faz commit nem PR: o código sai pelo Virar job.

Estados do job: "conversa" (esperando a pessoa), "running" (um turno no worker), "encerrada" (a pessoa fechou ou
virou job) e "cancelled" (cancelada no meio de um turno).

    POST /api/conversas                 abre (repo, agente, modo, e a primeira mensagem, opcional, com anexos)
    POST /api/conversas/anexos          sobe um arquivo para ir junto de uma mensagem (conversa_anexos.py)
    GET  /api/conversas                 as conversas, as abertas primeiro
    GET  /api/conversas/{id}            a conversa com as mensagens; o log ao vivo do turno é o /api/jobs/{id}/logs?step=turno-N
    POST /api/conversas/{id}/mensagens  manda a próxima mensagem, com anexos (409 com um turno rodando)
    POST /api/conversas/{id}/encerrar   fecha (com um turno rodando, cancela o turno)
    POST /api/conversas/{id}/permissoes/{pid}  aprova ou nega a ferramenta que o agente pediu (conversa_permissoes.py)
    GET  /api/conversas/{id}/diff       o patch do que a conversa mudou (o checkpoint do último turno)
    POST /api/conversas/{id}/verificar  roda os gates e, se pedido, o Revisor na pasta da conversa (conversa_verificar.py)
    POST /api/conversas/{id}/virar-job  leva a conversa e o diff para a esteira: um job normal, que começa da pasta dela

Virar job: o job novo nasce com o checkpoint da conversa (leases.py: a base e o patch do último turno), e o worker que
pega o primeiro passo refaz a pasta dele a partir daí, como num job que mudou de máquina. O Planner lê o pedido (o que a
pessoa pediu na conversa e a última resposta do agente) e o que já está na pasta; daí em diante é o fluxo de sempre:
Coder, gates, Fixer, Revisor, a aprovação e o PR. A conversa fecha apontando o job.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import central, conversa_anexos, conversa_permissoes, db, esteira, origem_repo, replicas, roteador

router = APIRouter()

KIND = "conversa"
PASSO = "conversa"
MODOS = ("leitura", "edicao")
# O modo da conversa que faz uma tarefa delegada no canal do job (canal_espera.py): só o orquestrador abre, não a pessoa.
MODOS_INTERNOS = ("delegacao",)
# Um turno é uma execução do agente com as continuações por tempo, como o plano (graph.STEP_TIMEOUT_S).
TURNO_TIMEOUT_S = 3600
# O histórico que vai no prompt completo (a sessão nova): as últimas mensagens até este tamanho.
HISTORICO_MAX = 24_000
MENSAGEM_MAX = 20_000

MODO_TEXTO = {
    "leitura": ("Modo leitura: NÃO altere nenhum arquivo. Leia, rode comandos que só leem (testes, buscas, build) e "
                "responda. O que você mudar é desfeito no fim do turno."),
    # A tarefa delegada por outra etapa no canal do job (canal_espera.py): o pedido já diz o que fazer.
    "delegacao": ("Modo tarefa: faça o que o pedido abaixo diz, na pasta desta conversa, que é uma cópia da do job; rode os "
                  "testes do que mudou e não comite. O diff do que você mudar volta a quem pediu."),
    "edicao": ("Modo edição: você pode mudar arquivos quando a pessoa pedir ou quando for o jeito certo de responder. As "
               "mudanças ficam na pasta desta conversa, de um turno para o outro; rode os testes do que mudou. Diga no fim "
               "quais arquivos mudou."),
}

# A conversa que aprova cada ferramenta (conversa_permissoes.py), junto do texto do modo.
APROVAR_TEXTO = ("\n\nCada comando e cada mudança de arquivo esperam a pessoa aprovar no balão. Se ela negar, não tente "
                 "o mesmo por outro caminho: diga o que queria fazer e pergunte.")

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversa_mensagens (
  id bigserial PRIMARY KEY,
  job_id int NOT NULL REFERENCES jobs(id),
  turno int NOT NULL,
  autor text NOT NULL,
  texto text NOT NULL,
  por text,
  info jsonb NOT NULL DEFAULT '{}',
  at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS conversa_mensagens_job ON conversa_mensagens (job_id, id);
"""


def init() -> None:
    db.script(SCHEMA)
    conversa_permissoes.init()


class ConversaInput(BaseModel):
    repo: str
    agente: str | None = None
    modo: str = Field(default="edicao", pattern="^(leitura|edicao)$")
    titulo: str = Field(default="", max_length=200)
    mensagem: str = Field(default="", max_length=MENSAGEM_MAX)
    por: str = Field(default="painel", max_length=120)
    # O agente pede à pessoa antes de mudar um arquivo ou rodar um comando (conversa_permissoes.py).
    aprovar_ferramentas: bool = False
    # Os arquivos da primeira mensagem (conversa_anexos.py): os sha256 do POST /api/conversas/anexos.
    anexos: list[str] = Field(default_factory=list, max_length=conversa_anexos.POR_MENSAGEM)
    # O repositório aberto no VVPost (origem_repo.py): fica no ticket, e o job em que a conversa virar o leva junto.
    origem: dict | None = None


class MensagemInput(BaseModel):
    texto: str = Field(min_length=1, max_length=MENSAGEM_MAX)
    por: str = Field(default="painel", max_length=120)
    # Arquivos que a pessoa manda junto (conversa_anexos.py): os sha256 do POST /api/conversas/anexos.
    anexos: list[str] = Field(default_factory=list, max_length=conversa_anexos.POR_MENSAGEM)


class PorInput(BaseModel):
    por: str = Field(default="painel", max_length=120)


class VirarJobInput(BaseModel):
    titulo: str = Field(default="", max_length=200)
    # O pedido como a pessoa quer que a esteira leia; sem ele, o VVBuilder monta da conversa (pedido_da_conversa).
    pedido: str = Field(default="", max_length=20000)
    agente: str | None = None
    por: str = Field(default="painel", max_length=120)


def _conversa(job_id: int) -> dict:
    job = db.one("SELECT id, title, issue, repo, agent, status, current_step, ticket, result, created_at, updated_at "
                 "FROM jobs WHERE id = %s AND ticket->>'kind' = %s", job_id, KIND)
    if job is None:
        raise HTTPException(404, "Conversa não encontrada.")
    return job


def criar(body: ConversaInput) -> dict:
    if db.one("SELECT 1 FROM repos WHERE name = %s", body.repo) is None:
        raise HTTPException(400, f"Repositório {body.repo} não está cadastrado.")
    central.exigir_abrir(body.por)
    agente = body.agente or esteira.agente_padrao(body.repo)
    if body.anexos and not body.mensagem.strip():
        raise HTTPException(400, "Anexo vai junto de uma mensagem.")
    conversa_anexos.validar(body.anexos)
    primeira = body.mensagem.strip().splitlines()[0][:80] if body.mensagem.strip() else ""
    titulo = body.titulo.strip() or primeira or f"Conversa em {body.repo}"
    job = db.one("""INSERT INTO jobs (title, issue, repo, agent, max_fixes, require_approval, status, ticket, origem)
                    VALUES (%s, %s, %s, %s, 0, true, 'conversa', %s, %s) RETURNING id""",
                 f"[conversa] {titulo}"[:200], "(conversa do painel)", body.repo, agente,
                 db.j({"kind": KIND, "modo": body.modo, "por": body.por, **({"aprovar_ferramentas": True} if body.aprovar_ferramentas else {}),
                       **({"origem": o} if (o := origem_repo.limpar(body.origem)) else {})}),
                 central.origem_de(body.por))
    assert job is not None
    db.event(job["id"], "info", f"Conversa aberta no painel por {body.por} ({body.repo}, agente {agente}, modo {body.modo}"
             + (", aprovando cada ferramenta" if body.aprovar_ferramentas else "") + ").")
    if body.mensagem.strip():
        enviar(job["id"], MensagemInput(texto=body.mensagem, por=body.por, anexos=body.anexos))
    return {"id": job["id"]}


def enviar(job_id: int, body: MensagemInput) -> dict:
    job = _conversa(job_id)
    if job["status"] != "conversa":
        raise HTTPException(409, "O agente ainda está respondendo." if job["status"] == "running" else "A conversa está fechada.")
    anexos = conversa_anexos.validar(body.anexos)
    n = (db.one("SELECT coalesce(max(turno), 0) AS n FROM conversa_mensagens WHERE job_id = %s", job_id) or {"n": 0})["n"] + 1
    # Só um turno por vez: quem mudar o estado primeiro manda; o outro recebe 409.
    if not db.q("UPDATE jobs SET status = 'running', current_step = %s, updated_at = now() WHERE id = %s AND status = 'conversa' "
                "RETURNING id", f"turno-{n}", job_id):
        raise HTTPException(409, "O agente ainda está respondendo.")
    anexos = conversa_anexos.com_caminhos(anexos, n)
    db.q("INSERT INTO conversa_mensagens (job_id, turno, autor, texto, por, info) VALUES (%s, %s, 'pessoa', %s, %s, %s)",
         job_id, n, body.texto.strip(), body.por, db.j({"anexos": anexos} if anexos else {}))
    conversa_anexos.registrar(job_id, n, anexos, body.por)
    retomar(job_id)
    return {"ok": True, "turno": n}


def retomar(job_id: int) -> None:
    """Roda (ou, depois de um reinício do orquestrador, volta a esperar: o passo na fila é o mesmo) o turno pendente."""
    if not replicas.spawn(job_id, rodar, job_id, name=f"conversa-{job_id}"):
        db.log("conversa", f"conversa #{job_id}: outra réplica já conduz o turno")


def historico(job_id: int, antes_de: int) -> str:
    """As mensagens anteriores ao turno, das mais novas para trás até HISTORICO_MAX, em ordem."""
    linhas, total = [], 0
    quem = {"pessoa": "Pessoa", "agente": "Você", "verificacao": "Verificação pedida pela pessoa: gates e Revisor"}
    for m in db.q("SELECT turno, autor, texto, info FROM conversa_mensagens WHERE job_id = %s AND turno < %s "
                  "AND autor IN ('pessoa', 'agente', 'verificacao') ORDER BY id DESC", job_id, antes_de):
        anexos = ", ".join(a["caminho"] for a in (m.get("info") or {}).get("anexos") or [])
        bloco = f"[{quem[m['autor']]}, turno {m['turno']}]\n{m['texto']}" + (f"\n(anexos: {anexos})" if anexos else "")
        if total + len(bloco) > HISTORICO_MAX:
            linhas.append("[... mensagens mais antigas de fora ...]")
            break
        linhas.append(bloco)
        total += len(bloco)
    if not linhas:
        return ""
    return "A conversa até aqui (o contexto; responda só à mensagem nova, no fim):\n\n" + "\n\n".join(reversed(linhas))


def prompts(job: dict, n: int, texto: str) -> tuple[str, str]:
    """(o prompt da sessão retomada, o prompt completo da sessão nova)."""
    from .graph import prompt

    modo = (job["ticket"] or {}).get("modo") or "edicao"
    texto_modo = MODO_TEXTO[modo] + (APROVAR_TEXTO if (job["ticket"] or {}).get("aprovar_ferramentas") else "")
    completo = prompt("conversa", modo=texto_modo, historico=historico(job["id"], n), mensagem=texto)
    return texto, completo


def rodar(job_id: int) -> None:
    from .graph import Cancelled, StepFailed, dispatch

    job = _conversa(job_id)
    pendente = db.one("SELECT turno, texto, info FROM conversa_mensagens WHERE job_id = %s AND autor = 'pessoa' "
                      "AND NOT EXISTS (SELECT 1 FROM conversa_mensagens r WHERE r.job_id = conversa_mensagens.job_id "
                      "AND r.turno = conversa_mensagens.turno AND r.autor <> 'pessoa') ORDER BY turno DESC LIMIT 1", job_id)
    if pendente is None:
        db.set_job(job_id, status="conversa", current_step=None)
        return
    n, texto = pendente["turno"], pendente["texto"]
    if isinstance((pendente.get("info") or {}).get("verificar"), dict):
        # O turno de verificação (conversa_verificar.py): os gates e o Revisor, sem o agente da conversa.
        from . import conversa_verificar
        conversa_verificar.rodar(job, n, pendente["info"]["verificar"])
        return
    result = job["result"] or {}
    sessao = result.get("sessao") or None
    novo, completo = prompts(job, n, texto + conversa_anexos.bloco((pendente.get("info") or {}).get("anexos") or []))
    extra = {"prompt": novo if sessao else completo, "completo": completo, "resume": sessao,
             "resume_agent": result.get("sessao_agente"), "modo": (job["ticket"] or {}).get("modo") or "edicao", "turno": n,
             **({"anexos": anexos} if (anexos := conversa_anexos.da_conversa(job_id)) else {}),
             **({"aprovar_ferramentas": True} if (job["ticket"] or {}).get("aprovar_ferramentas") else {})}
    try:
        out = dispatch(job, f"turno-{n}", PASSO, extra, timeout_s=TURNO_TIMEOUT_S)
    except Cancelled:
        status = (db.one("SELECT status FROM jobs WHERE id = %s", job_id) or {}).get("status")
        if status == "cancelled":
            responder(job_id, n, "erro", "O turno foi cancelado.")
            _fim_da_resposta(job, None)
            return
        # O teto de gasto ou o botão de parar (budget.py) seguraram o turno: a conversa volta a esperar a pessoa.
        ultimo = db.one("SELECT text FROM job_events WHERE job_id = %s AND step LIKE %s ORDER BY id DESC LIMIT 1", job_id, f"turno-{n}%")
        responder(job_id, n, "erro", f"O turno não saiu: {(ultimo or {}).get('text') or status}")
        db.set_job(job_id, status="conversa", current_step=None)
        _fim_da_resposta(job, None)
        return
    except StepFailed as e:
        responder(job_id, n, "erro", f"O turno falhou: {e}")
        db.set_job(job_id, status="conversa", current_step=None)
        _fim_da_resposta(job, None)
        return
    rota = out.get("rota") or {}
    info = {k: v for k, v in {"rota": rota or None, "arquivos": out.get("arquivos"), "diff_stat": out.get("diff_stat"),
                               "desfeito": out.get("desfeito")}.items() if v}
    responder(job_id, n, "agente", str(out.get("resposta") or "(o agente terminou sem texto)"), info)
    patch = out.get("patch")
    db.merge_result(job_id, {"previa_conversa": out.get("previa_conversa"), "sessao": out.get("session") or "", "sessao_agente": rota.get("agent") or job["agent"],
                             **({"diff_stat": out.get("diff_stat") or ""} if "diff_stat" in out else {})})
    db.set_job(job_id, status="conversa", current_step=None)
    _fim_da_resposta(job, str(out.get("resposta") or ""), patch)


def _fim_da_resposta(job: dict, texto: str | None, patch: str | None = None) -> None:
    """O fim do turno: o pedido de ferramenta que ficou aberto vira recusa (conversa_permissoes.py), e a conversa que
    responde uma pergunta do canal (canal_espera.py) leva o texto ao canal do job e fecha."""
    conversa_permissoes.expirar(job["id"], "o turno terminou antes da resposta")
    if not (job.get("ticket") or {}).get("canal_resposta"):
        return
    from . import canal_espera
    try:
        canal_espera.concluir(job, texto, patch)
    except Exception as e:  # sem o canal, a resposta fica na conversa, e a pergunta, aberta
        db.log("canal", f"conversa #{job['id']}: resposta não levada ao canal: {e}", "warn")


def responder(job_id: int, n: int, autor: str, texto: str, info: dict | None = None) -> None:
    db.q("INSERT INTO conversa_mensagens (job_id, turno, autor, texto, info) VALUES (%s, %s, %s, %s, %s)",
         job_id, n, autor, texto[:200_000], db.j(info or {}))


def encerrar(job_id: int, por: str = "painel") -> dict:
    job = _conversa(job_id)
    if job["status"] == "running":
        from . import tickets

        tickets.cancel_job(job_id, por)
        return {"ok": True, "status": "cancelled"}
    if job["status"] != "conversa":
        raise HTTPException(409, "A conversa já está fechada.")
    db.set_job(job_id, status="encerrada", current_step=None)
    db.event(job_id, "info", f"Conversa encerrada por {por}.")
    return {"ok": True, "status": "encerrada"}


# O pedido montado da conversa: os pedidos da pessoa e a última resposta do agente, até PEDIDO_MAX.
PEDIDO_MAX = 18_000


def pedido_da_conversa(job_id: int, diff_stat: str) -> str:
    msgs = db.q("SELECT turno, autor, texto, info FROM conversa_mensagens WHERE job_id = %s "
                "AND autor IN ('pessoa', 'agente', 'verificacao') ORDER BY id", job_id)
    pedidos = [f"- (turno {m['turno']}) {m['texto'].strip()}" for m in msgs
               if m["autor"] == "pessoa" and not (m.get("info") or {}).get("verificar")]
    ultima = next((m["texto"].strip() for m in reversed(msgs) if m["autor"] == "agente"), "")
    verificacao = next((m for m in reversed(msgs) if m["autor"] == "verificacao" and not (m.get("info") or {}).get("preview")), None)
    partes = [f"Pedido que nasceu de uma conversa no painel do VVBuilder (conversa #{job_id}).", "O que a pessoa pediu na conversa:",
              "\n".join(pedidos) or "(nada)"]
    if ultima:
        partes += ["A última resposta do agente na conversa:", ultima[-6000:]]
    if verificacao is not None:
        partes += [f"A última verificação na conversa (turno {verificacao['turno']}; a pasta pode ter mudado depois):",
                   verificacao["texto"].strip()[-4000:]]
    if diff_stat.strip():
        partes += ["A pasta deste job já começa com o que a conversa mudou (revise, complete e teste; não refaça do zero):",
                   f"```\n{diff_stat.strip()}\n```"]
    texto = "\n\n".join(partes)
    return texto if len(texto) <= PEDIDO_MAX else texto[:PEDIDO_MAX] + "\n\n[... cortado ...]"


def virar_job(job_id: int, body: VirarJobInput) -> dict:
    conv = _conversa(job_id)
    if conv["status"] == "running":
        raise HTTPException(409, "Espere o agente terminar o turno.")
    if (conv["result"] or {}).get("virou_job"):
        raise HTTPException(409, f"A conversa já virou o job #{conv['result']['virou_job']}.")
    if not db.one("SELECT 1 FROM conversa_mensagens WHERE job_id = %s AND autor = 'pessoa' AND NOT info ? 'verificar'", job_id):
        raise HTTPException(400, "A conversa ainda não tem nenhum pedido.")
    s = esteira.regras(conv["repo"])
    agente = body.agente or conv["agent"]
    titulo = (body.titulo.strip() or conv["title"].removeprefix("[conversa] "))[:200]
    pedido = body.pedido.strip() or pedido_da_conversa(job_id, (conv["result"] or {}).get("diff_stat") or "")
    novo = db.one("INSERT INTO jobs (title, issue, repo, agent, max_fixes, require_approval, ticket) VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
                  titulo, pedido, conv["repo"], agente, int(s["max_fixes"]), bool(s["require_approval"]),
                  db.j({"kind": "conversa_job", "conversa": job_id, "por": body.por,
                        **({"origem": o} if (o := origem_repo.do_ticket(conv["ticket"])) else {})}))
    assert novo is not None
    # O checkpoint da conversa (a base e o patch do último turno de edição) vira o do job: o primeiro passo refaz a pasta dele.
    cp = db.q("""INSERT INTO job_checkpoints (job_id, base, ref, patch, merge_head, task_key, worker, updated_at)
                 SELECT %s, base, ref, patch, merge_head, task_key, NULL, now() FROM job_checkpoints WHERE job_id = %s RETURNING length(patch) AS n""",
              novo["id"], job_id)
    db.event(novo["id"], "info", f"Job criado da conversa #{job_id} por {body.por} ({conv['repo']}, agente {agente})"
             + (f"; a pasta começa com o que a conversa mudou ({cp[0]['n']} bytes de patch)" if cp and cp[0]["n"] else "") + ".")
    db.merge_result(job_id, {"virou_job": novo["id"]})
    responder(job_id, (db.one("SELECT coalesce(max(turno), 0) AS n FROM conversa_mensagens WHERE job_id = %s", job_id) or {"n": 0})["n"],
              "sistema", f"A conversa virou o job #{novo['id']}: a esteira segue com o pedido e o diff dela.", {"job": novo["id"]})
    db.set_job(job_id, status="encerrada", current_step=None)
    db.event(job_id, "info", f"Conversa virou o job #{novo['id']} ({body.por}).")
    from . import conducao
    conducao.start(novo["id"], None)
    return {"id": novo["id"]}


def diff(job_id: int) -> str:
    _conversa(job_id)
    row = db.one("SELECT patch FROM job_checkpoints WHERE job_id = %s", job_id)
    return (row or {}).get("patch") or ""


def visao(job: dict, mensagens: bool = True) -> dict:
    out = {"id": job["id"], "titulo": job["title"].removeprefix("[conversa] "), "repo": job["repo"], "agente": job["agent"],
           "modo": (job["ticket"] or {}).get("modo"), "status": job["status"], "turno_atual": job["current_step"],
           "previa": (job["result"] or {}).get("previa_conversa"),
           "diff_stat": (job["result"] or {}).get("diff_stat") or "", "criada": job["created_at"], "atualizada": job["updated_at"],
           "automatico": job["agent"] == roteador.AUTO, "virou_job": (job["result"] or {}).get("virou_job"),
           "aprovar_ferramentas": bool((job["ticket"] or {}).get("aprovar_ferramentas")),
           "override": (job["ticket"] or {}).get("override"), "origem": origem_repo.do_ticket(job["ticket"])}
    if mensagens:
        out["mensagens"] = db.q("SELECT id, turno, autor, texto, por, info, at FROM conversa_mensagens WHERE job_id = %s ORDER BY id", job["id"])
        # O que o agente pediu para usar e espera a pessoa: aprovar ou negar em POST .../permissoes/{id}.
        out["permissoes"] = conversa_permissoes.abertas(job["id"])
    return out


@router.post("/api/conversas", status_code=201)
def post_conversa(body: ConversaInput):
    return criar(body)


@router.get("/api/conversas")
def list_conversas(limit: int = 50):
    rows = db.q("SELECT id, title, issue, repo, agent, status, current_step, ticket, result, created_at, updated_at FROM jobs "
                "WHERE ticket->>'kind' = %s ORDER BY (status IN ('conversa', 'running')) DESC, updated_at DESC LIMIT %s",
                KIND, max(1, min(limit, 200)))
    return [visao(r, mensagens=False) for r in rows]


@router.get("/api/conversas/{job_id}")
def get_conversa(job_id: int):
    return visao(_conversa(job_id))


@router.post("/api/conversas/{job_id}/mensagens", status_code=201)
def post_mensagem(job_id: int, body: MensagemInput):
    return enviar(job_id, body)


@router.get("/api/conversas/{job_id}/diff")
def get_diff(job_id: int):
    from fastapi.responses import PlainTextResponse
    return PlainTextResponse(diff(job_id))


@router.post("/api/conversas/{job_id}/virar-job", status_code=201)
def post_virar_job(job_id: int, body: VirarJobInput | None = None):
    return virar_job(job_id, body or VirarJobInput())


@router.post("/api/conversas/{job_id}/interromper/{turno}")
def interromper(job_id: int, turno: int):
    """Cancela apenas o turno mostrado. O despacho devolve a conversa à espera da pessoa."""
    _conversa(job_id)
    linhas = db.q("""UPDATE tasks t SET status='cancelled', finished_at=now(), error='Interrompido pela pessoa'
                     FROM jobs j WHERE j.id=t.job_id AND j.id=%s AND j.status='running'
                     AND t.step='conversa' AND t.status IN ('queued','running')
                     AND (t.key=%s OR t.payload->>'turno'=%s) RETURNING t.id""", job_id, f"turno-{turno}", str(turno))
    if not linhas:
        raise HTTPException(409, "O turno já mudou ou ainda está iniciando. Atualize a conversa.")
    db.event(job_id, "info", "Resposta interrompida. Envie outra orientação.", f"turno-{turno}")
    return {"ok": True}


@router.post("/api/conversas/{job_id}/encerrar")
def post_encerrar(job_id: int, body: PorInput | None = None):
    return encerrar(job_id, (body.por if body else "painel"))
