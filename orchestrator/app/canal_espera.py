"""A pergunta com espera no canal do job (decisão 2, fase 3): um passo pergunta a outro papel e espera a resposta.

Os papéis rodam um depois do outro, então quem responde é um agente aberto para isso: uma conversa do painel
(conversa_painel.py) em modo leitura, um job à parte, com o checkpoint do job que perguntou (a pasta como estava no
último passo que mudou o código), o agente e os mecanismos dele, e um prompt que diz o papel, o pedido do job e a
pergunta com os anexos. Por ser um job à parte, a resposta não mexe na pasta de quem pergunta (que continua aberta no
passo dele) e passa pelo mesmo despacho dos outros passos: o roteador, a cota, o teto de gasto e o botão de parar. O
texto final da conversa volta ao canal do job como a resposta da pergunta (estado respondida), e o MCP de quem
perguntou, que esperava por ela, a devolve ao agente.

Delegar (pedido do Victor, 09/12: "poder chamar uma etapa a outra como threads do Claude Code"): com delegar, a
pergunta é uma tarefa (canal_delegar). A conversa abre em modo "delegacao": pode mudar a pasta, que é uma cópia (o
checkpoint do job), e no fim o worker devolve o diff do que ela fez; o diff vai ao canal como anexo .patch na resposta,
e o MCP de quem chamou o baixa para a pasta dele, que decide aplicar (git apply). O custo da conversa conta no teto de
gasto do job que chamou (budget.py, escolha do Victor; sem teto no job, sem teto na delegação). Sem aninhamento: a
conversa que responde ou faz uma tarefa não pergunta com espera nem delega.

Limites: até POR_PASSO perguntas com espera ou tarefas por passo e ESPERA_MAX_S de espera (o MCP para de esperar; a resposta
que chegar depois fica no canal, e a pergunta vai no prompt do próximo passo do papel, como a assíncrona). O mecanismo
"canal_espera" (ligado por padrão, vale com o "canal") a desliga por projeto ou nas regras: a pergunta fica assíncrona.

    POST /api/worker/canal/{job}/perguntas                       o MCP pergunta (pelo portão, que diz o passo)
    GET  /api/worker/canal/{job}/mensagens/{id}/resposta?espera=  a resposta da pergunta, esperando até `espera` s
"""

from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from . import canal, db, mecanismos
from .api_worker import worker_auth

router = APIRouter()

POR_PASSO = 2
ESPERA_MAX_S = 600
# A tarefa delegada faz trabalho de verdade: espera mais que a pergunta.
DELEGACAO_MAX_S = 1200
# Uma chamada do MCP espera no máximo isto (ele chama de novo até ESPERA_MAX_S): o pedido não segura uma thread por minutos.
CHAMADA_MAX_S = 30
PEDIDO_MAX = 6_000
# Quem responde: os papéis que têm um passo de agente. A pessoa e "todos" ficam na pergunta assíncrona.
RESPONDEM = {"planner": "Planner", "coder": "Coder", "fixer": "Fixer", "revisor": "Revisor"}
FIM = ("encerrada", "cancelled", "failed")


class PerguntaInput(BaseModel):
    texto: str = Field(min_length=1, max_length=canal.TEXTO_MAX)
    para: str = Field(min_length=1, max_length=40)
    anexos: list[str] = Field(default_factory=list, max_length=10)
    esperar: bool = True
    delegar: bool = False
    passo: str | None = Field(default=None, max_length=60)


def sem_espera(job: dict, passo: str | None, para: str) -> str | None:
    """O motivo de a pergunta ficar assíncrona, ou None quando ela pode esperar a resposta."""
    if para not in RESPONDEM:
        return f"só um papel com passo de agente responde na hora ({', '.join(RESPONDEM)}); para {para}, a pergunta fica aberta no canal"
    if not passo:
        return "a pergunta veio de fora de um passo"
    if canal.papel(passo) == para:
        return "a pergunta é para o próprio papel"
    if (job.get("ticket") or {}).get("canal_resposta"):
        return "quem responde uma pergunta ou faz uma tarefa delegada não pergunta com espera nem delega (sem aninhamento)"
    if not mecanismos.do_job(job, job.get("ticket")).get("canal_espera", True):
        return "a pergunta com espera está desligada neste projeto (mecanismo canal_espera)"
    feitas = db.one("SELECT count(*) AS n FROM jobs WHERE ticket->'canal_resposta'->>'job' = %s AND ticket->'canal_resposta'->>'passo' = %s",
                    str(job["id"]), passo)
    if feitas and feitas["n"] >= POR_PASSO:
        return f"este passo já fez {POR_PASSO} perguntas com espera"
    return None


def pedido(job: dict, para: str, de: str, msg_id: int, texto: str, anexos: list[str]) -> str:
    """A mensagem da conversa que responde: o papel, o pedido do job e a pergunta."""
    issue = (job.get("issue") or "").strip()
    nomes = {r["sha256"]: r["nome"] for r in db.q("SELECT sha256, nome FROM canal_anexos WHERE sha256 = ANY(%s)", list(anexos))} if anexos else {}
    linhas = [f"Você é o {RESPONDEM[para]} do job #{job['id']} ({job['title']}). O {de} deste job, no meio do passo dele, fez a "
              f"pergunta abaixo (#{msg_id} no canal do job) e espera a sua resposta para continuar. A pasta é a do job como "
              "estava no último passo que mudou o código. Leia o que precisar, não mude nada, e responda curto e direto com o "
              "que ele precisa para seguir; se a resposta depende de algo que você não tem, diga o quê.",
              "", "O pedido do job:", issue[:PEDIDO_MAX] + (" [...]" if len(issue) > PEDIDO_MAX else ""), "", f"A pergunta do {de}:", texto.strip()]
    if anexos:
        linhas += ["", "Anexos da pergunta (canal_anexo(sha256) baixa cada um para a pasta, quando o MCP canal está ligado):"]
        linhas += [f"- {nomes.get(s) or s[:12]}: sha256 {s}" for s in anexos]
    return "\n".join(linhas)


def pedido_da_tarefa(job: dict, para: str, de: str, msg_id: int, texto: str, anexos: list[str]) -> str:
    """A mensagem da conversa que faz uma tarefa delegada: o papel, o pedido do job e a tarefa."""
    issue = (job.get("issue") or "").strip()
    linhas = [f"Você é o {RESPONDEM[para]} do job #{job['id']} ({job['title']}). O {de} deste job, no meio do passo dele, "
              f"delegou a tarefa abaixo (#{msg_id} no canal do job) e espera o resultado para continuar. A pasta é uma cópia "
              "da do job como estava no último passo que mudou o código: faça a tarefa nela, rode os testes do que mudou e "
              "não comite. O que você mudar volta a ele como um diff, e ele decide aplicar; no fim, diga em poucas linhas o "
              "que fez, o que testou e o que ficou de fora.",
              "", "O pedido do job:", issue[:PEDIDO_MAX] + (" [...]" if len(issue) > PEDIDO_MAX else ""), "",
              f"A tarefa do {de}:", texto.strip()]
    if anexos:
        linhas += ["", "Anexos da tarefa (canal_anexo(sha256) baixa cada um para a pasta, quando o MCP canal está ligado):"]
        linhas += [f"- sha256 {s}" for s in anexos]
    return "\n".join(linhas)


def abrir_resposta(job: dict, passo: str, para: str, msg_id: int, texto: str, anexos: list[str], delegar: bool = False) -> int:
    """A conversa que responde (modo leitura) ou faz a tarefa delegada (modo delegacao), com o checkpoint, o agente e
    os mecanismos do job que perguntou."""
    from . import conversa_painel

    de = canal.papel(passo)
    ticket = {"kind": conversa_painel.KIND, "modo": "delegacao" if delegar else "leitura", "por": f"canal:{de}",
              "canal_resposta": {"job": job["id"], "passo": passo, "mensagem": msg_id, "papel": para,
                                 **({"delegacao": True} if delegar else {})},
              "mecanismos": mecanismos.do_job(job, job.get("ticket"))}
    titulo = (f"[conversa] {RESPONDEM[para]} faz a tarefa #{msg_id} do job #{job['id']}" if delegar
              else f"[conversa] {RESPONDEM[para]} responde #{msg_id} do job #{job['id']}")
    novo = db.one("""INSERT INTO jobs (title, issue, repo, agent, max_fixes, require_approval, status, ticket, client_id)
                     VALUES (%s, %s, %s, %s, 0, true, 'conversa', %s, (SELECT client_id FROM jobs WHERE id = %s)) RETURNING id""",
                  titulo[:200], "(tarefa delegada no canal do job)" if delegar else "(resposta no canal do job)",
                  job["repo"], job["agent"], db.j(ticket), job["id"])
    assert novo is not None
    db.q("""INSERT INTO job_checkpoints (job_id, base, ref, patch, merge_head, task_key, worker, updated_at)
            SELECT %s, base, ref, patch, merge_head, task_key, NULL, now() FROM job_checkpoints WHERE job_id = %s""", novo["id"], job["id"])
    if delegar:
        db.event(novo["id"], "info", f"Conversa aberta para o {RESPONDEM[para]} fazer a tarefa #{msg_id} do {de} no job #{job['id']}.")
        db.event(job["id"], "info", f"{passo}: o {de} delegou uma tarefa ao {RESPONDEM[para]} (#{msg_id}) e espera; ela roda na "
                 f"conversa #{novo['id']}, com o custo no teto deste job.", passo)
        mensagem = pedido_da_tarefa(job, para, de, msg_id, texto, anexos)
    else:
        db.event(novo["id"], "info", f"Conversa aberta para o {RESPONDEM[para]} responder a pergunta #{msg_id} do {de} no job #{job['id']}.")
        db.event(job["id"], "info", f"{passo}: o {de} perguntou ao {RESPONDEM[para]} (#{msg_id}) e espera; a resposta roda na conversa #{novo['id']}.", passo)
        mensagem = pedido(job, para, de, msg_id, texto, anexos)
    conversa_painel.enviar(novo["id"], conversa_painel.MensagemInput(texto=mensagem, por=f"canal:{de}"))
    return int(novo["id"])


def perguntar(job_id: int, body: PerguntaInput) -> dict:
    job = db.one("SELECT id, title, issue, repo, agent, status, ticket FROM jobs WHERE id = %s", job_id)
    if job is None:
        raise HTTPException(404)
    msg = canal.escrever(job_id, canal.MensagemInput(texto=body.texto, para=body.para, tipo="tarefa" if body.delegar else "pergunta",
                                                     anexos=body.anexos, passo=body.passo))
    motivo = "a pergunta não pediu espera" if not body.esperar and not body.delegar else sem_espera(job, body.passo, body.para)
    if motivo is None and job["status"] in FIM:
        motivo = f"o job está {job['status']}"
    if motivo is not None:
        return {"id": msg["id"], "espera": None, "motivo": motivo}
    conversa = abrir_resposta(job, str(body.passo), body.para, msg["id"], body.texto, body.anexos, delegar=body.delegar)
    return {"id": msg["id"], "espera": conversa, "espera_max_s": DELEGACAO_MAX_S if body.delegar else ESPERA_MAX_S}


def resposta(job_id: int, msg_id: int) -> dict | None:
    m = db.one("SELECT id, de, texto, anexos, estado, criado_em FROM canal_mensagens WHERE job_id = %s AND responde_a = %s ORDER BY id LIMIT 1",
               job_id, msg_id)
    return {**m, "criado_em": m["criado_em"].isoformat()} if m else None


def esperar(job_id: int, msg_id: int, espera: float) -> dict:
    """A resposta da pergunta, ou, sem ela depois de `espera` s, o estado da conversa que responde."""
    if db.one("SELECT 1 FROM canal_mensagens WHERE id = %s AND job_id = %s", msg_id, job_id) is None:
        raise HTTPException(404, f"a mensagem {msg_id} não está no canal deste job")
    fim = time.monotonic() + max(0.0, min(float(espera), CHAMADA_MAX_S))
    while True:
        if (r := resposta(job_id, msg_id)) is not None:
            return {"resposta": r}
        conv = db.one("SELECT id, status FROM jobs WHERE ticket->'canal_resposta'->>'job' = %s AND ticket->'canal_resposta'->>'mensagem' = %s "
                      "ORDER BY id DESC LIMIT 1", str(job_id), str(msg_id))
        if conv is None or conv["status"] in FIM or time.monotonic() >= fim:
            return {"resposta": None, "conversa": (conv or {}).get("id"), "status": (conv or {}).get("status")}
        time.sleep(1)


def concluir(conversa: dict, texto: str | None, patch: str | None = None) -> None:
    """O fim da conversa que respondia (conversa_painel.rodar): o texto vai ao canal do job como a resposta, e a conversa
    fecha. Sem texto (o turno falhou ou foi parado), a pergunta fica aberta para o próximo passo do papel. Na tarefa
    delegada, o diff do que ela fez vai junto, como anexo .patch."""
    cr = (conversa.get("ticket") or {}).get("canal_resposta") or {}
    job_id, msg_id, para = int(cr["job"]), int(cr["mensagem"]), str(cr.get("papel") or "agente")
    if texto and texto.strip():
        anexos = []
        if cr.get("delegacao"):
            if patch and patch.strip():
                try:
                    anexos = [canal.guardar(patch.encode(), f"tarefa-{msg_id}.patch", "codigo")["sha256"]]
                except Exception as e:  # noqa: BLE001 - sem onde guardar o diff, o resumo ainda volta a quem delegou
                    db.log("canal", f"conversa #{conversa['id']}: o diff da tarefa #{msg_id} não foi guardado: {e}", "warn")
                    texto = f"{texto.strip()}\n\n(O diff não foi guardado no canal: {e}. As mudanças estão na conversa #{conversa['id']}.)"
            else:
                texto = f"{texto.strip()}\n\n(A tarefa não mudou nenhum arquivo.)"
        canal.responder_como(job_id, msg_id, para, texto.strip(), anexos)
    else:
        db.event(job_id, "warn", f"A conversa #{conversa['id']} não respondeu a pergunta #{msg_id}: ela fica aberta no canal.")
    if (db.one("SELECT status FROM jobs WHERE id = %s", conversa["id"]) or {}).get("status") == "conversa":
        db.set_job(conversa["id"], status="encerrada", current_step=None)


@router.post("/api/worker/canal/{job_id}/perguntas", dependencies=[Depends(worker_auth)])
def worker_perguntar(job_id: int, body: PerguntaInput):
    return perguntar(job_id, body)


@router.get("/api/worker/canal/{job_id}/mensagens/{msg_id}/resposta", dependencies=[Depends(worker_auth)])
def worker_resposta(job_id: int, msg_id: int, espera: float = 0):
    return esperar(job_id, msg_id, espera)
