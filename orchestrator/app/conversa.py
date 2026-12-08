"""A conversa continua depois do pedido: comentário de uma pessoa na issue ou no PR de um job chega ao job.

Webhooks do GitHub App (hooks.py): issue_comment, pull_request_review e pull_request_review_comment. A issue de origem
e o PR que o job abriu ficam ligados ao job; quem comenta não precisa mencionar o VVBuilder. O que acontece depende de
onde o job está:

| Job | O comentário |
| --- | --- |
| aguardando resposta (pergunta do Planner) | é a resposta, e o job volta para o Planner |
| aguardando aprovação | é um pedido de mudança: o Fixer corrige e a mudança volta para a revisão |
| na fila ou rodando | entra no texto da issue como contexto, para os próximos passos |
| entregue, com o PR aberto | vira uma continuação: um job novo na mesma branch, que atualiza o mesmo PR |
| entregue, com o PR fechado ou juntado | nada: o comentário fica só como evento |
| recusado, gates falharam, nada a fazer, falhou | comentário na issue vira um job novo da mesma issue, com o comentário |
| cancelado | nada: uma pessoa parou o trabalho |

Quem pode pedir: a lista `gatilho.quem_pode` do esteira.yaml (logins do GitHub) ou, sem ela, quem tem relação de
escrita com o repositório (author_association OWNER, MEMBER ou COLLABORATOR). Comentário de outra pessoa fica só como
evento no job. Bot nunca acorda job. Agradecimento e conversa curta ("valeu", "lgtm") não acordam nada.
"""

from __future__ import annotations

import re
from typing import Callable

from . import db

# author_association de quem escreve no repositório (o GitHub manda no comentário, sem outra chamada).
COM_ESCRITA = {"OWNER", "MEMBER", "COLLABORATOR"}
EM_ANDAMENTO = ("queued", "running", "paused")
# Termina sem PR aberto: um comentário na issue pede de novo.
SEM_PR = ("rejected", "gates_failed", "nothing_to_do", "failed")
_CONVERSA = re.compile(r"^\W*(ok|okay|valeu|obrigad[oa]s?|thanks?|thank you|thx|lgtm|perfeito|show|top|legal|massa|boa|"
                       r"beleza|blz|ótimo|otimo|feito|certo|entendi|👍|🎉|🙏|❤️)\W*$", re.IGNORECASE)


def eh_conversa(texto: str) -> bool:
    """Comentário que não pede nada: vazio, agradecimento ou aprovação curta."""
    t = (texto or "").strip()
    return not t or bool(_CONVERSA.match(t))


def pode_pedir(login: str, associacao: str, quem_pode: list[str] | None) -> bool:
    if quem_pode is not None:
        return login.lower() in {x.lower() for x in quem_pode}
    return (associacao or "").upper() in COM_ESCRITA


def _bot(user: dict) -> bool:
    return user.get("type") == "Bot" or str(user.get("login") or "").endswith("[bot]")


def ler(event: str, payload: dict) -> dict | None:
    """O comentário do webhook: quem, o texto, o número da issue ou do PR, se é PR, o link e o id (para a entrega
    repetida não contar duas vezes). None para o que não é comentário novo de pessoa."""
    action = payload.get("action")
    if event == "issue_comment" and action == "created":
        c, issue = payload.get("comment") or {}, payload.get("issue") or {}
        return {"user": c.get("user") or {}, "assoc": c.get("author_association"), "body": c.get("body") or "", "number": issue.get("number"),
                "pr": "pull_request" in issue, "url": c.get("html_url"), "id": f"c{c.get('id')}", "fechado": issue.get("state") == "closed"}
    if event == "pull_request_review" and action == "submitted":
        r, pr = payload.get("review") or {}, payload.get("pull_request") or {}
        if (r.get("state") or "").lower() == "approved" and not (r.get("body") or "").strip():
            return None
        return {"user": r.get("user") or {}, "assoc": r.get("author_association"), "body": r.get("body") or "", "number": pr.get("number"),
                "pr": True, "url": r.get("html_url"), "id": f"r{r.get('id')}", "changes_requested": (r.get("state") or "").lower() == "changes_requested",
                "fechado": pr.get("state") == "closed"}
    if event == "pull_request_review_comment" and action == "created":
        c, pr = payload.get("comment") or {}, payload.get("pull_request") or {}
        onde = f"{c.get('path')}:{c.get('line') or c.get('original_line') or '?'}" if c.get("path") else ""
        return {"user": c.get("user") or {}, "assoc": c.get("author_association"), "body": (f"(em {onde}) " if onde else "") + (c.get("body") or ""),
                "number": pr.get("number"), "pr": True, "url": c.get("html_url"), "id": f"rc{c.get('id')}", "fechado": pr.get("state") == "closed"}
    return None


def job_da_thread(connection_id: int, full: str, number: int, pr: bool) -> dict | None:
    """O job mais recente ligado à issue (pelo ticket) ou ao PR (pela entrega) daquele repositório."""
    cols = "j.id, j.status, j.title, j.issue, j.repo, j.agent, j.ticket, j.result, r.id AS repo_id"
    base = f"""SELECT {cols} FROM jobs j JOIN repos r ON r.name = j.repo
               WHERE r.connection_id = %s AND lower(r.full_name) = lower(%s)"""
    if pr:
        return db.one(base + " AND (j.result->'delivery'->>'pr_number')::text = %s ORDER BY j.id DESC LIMIT 1", connection_id, full, str(number))
    return db.one(base + " AND j.ticket->>'kind' = 'github_issues' AND j.ticket->>'external_id' = %s ORDER BY j.id DESC LIMIT 1",
                  connection_id, full, f"#{number}")


def quem_pode(repo_id: int) -> list[str] | None:
    src = db.one("SELECT config FROM ticket_sources WHERE repo_id = %s AND kind = 'github_issues' AND enabled ORDER BY id LIMIT 1", repo_id)
    v = ((src or {}).get("config") or {}).get("quem_pode")
    return v if isinstance(v, list) else None


def _ja_visto(job_id: int, cid: str) -> bool:
    """Marca o comentário no job; True se ele já tinha chegado (o GitHub reenviou a entrega)."""
    row = db.one("""UPDATE jobs SET result = jsonb_set(result, '{conversa}', COALESCE(result->'conversa', '[]'::jsonb) || to_jsonb(%s::text))
                    WHERE id = %s AND NOT COALESCE(result->'conversa', '[]'::jsonb) ? %s RETURNING id""", cid, job_id, cid)
    return row is None


def contexto(job_id: int, login: str, body: str, url: str | None) -> None:
    """O comentário entra no fim do texto da issue do job: os próximos passos o leem junto (como dado de fora)."""
    db.q("UPDATE jobs SET issue = left(issue || %s, 24000) WHERE id = %s", f"\n\nComentário de @{login}{f' ({url})' if url else ''}:\n{body.strip()}", job_id)


def receber(connection_id: int, full: str, event: str, payload: dict, start: Callable[[int], None],
            resume: Callable[[int, dict], None]) -> dict:
    c = ler(event, payload)
    if c is None or not c.get("number"):
        return {"ignored": f"{event} {payload.get('action')}"}
    user = c["user"]
    login = str(user.get("login") or "?")
    if _bot(user):
        return {"ignored": "bot"}
    job = job_da_thread(connection_id, full, int(c["number"]), c["pr"])
    if job is None:
        return {"ignored": "sem job"}
    if _ja_visto(job["id"], c["id"]):
        return {"ignored": "repetido", "job": job["id"]}
    onde = f"{'PR' if c['pr'] else 'issue'} #{c['number']}"
    if not pode_pedir(login, c.get("assoc") or "", quem_pode(job["repo_id"])):
        db.event(job["id"], "info", f"Comentário de @{login} no {onde}, sem permissão para pedir trabalho: fica só aqui.")
        return {"ignored": "sem permissão", "job": job["id"]}
    body = c["body"].strip()
    if eh_conversa(body) and not c.get("changes_requested"):
        return {"ignored": "conversa", "job": job["id"]}
    if not body:
        body = "(revisão pedindo mudança, sem texto: confira os comentários de revisão do PR)"
    status = job["status"]
    if status == "awaiting_answer":
        db.event(job["id"], "info", f"Resposta de @{login} no {onde}.")
        resume(job["id"], {"answer": body, "by": login})
        return {"answer": job["id"]}
    if status == "awaiting_approval":
        db.event(job["id"], "info", f"Pedido de mudança de @{login} no {onde}.")
        resume(job["id"], {"approved": False, "changes": True, "note": body, "by": login})
        return {"changes": job["id"]}
    if status in EM_ANDAMENTO:
        contexto(job["id"], login, body, c.get("url"))
        db.event(job["id"], "info", f"Comentário de @{login} no {onde}: entra como contexto nos próximos passos.")
        return {"context": job["id"]}
    delivery = (job["result"] or {}).get("delivery") or {}
    if status == "delivered" and delivery.get("pr_number") and not (job["result"] or {}).get("release"):
        # O PR fechado ou juntado não continua (DW3, 03/11: o comentário que fechava o PR #40 como duplicado virou o job
        # 373, que juntou um PR vazio). O "Close with comment" manda o comentário antes de fechar: o PR é relido aqui, e
        # a continuação confere de novo antes de entregar (graph.deliver).
        if c.get("fechado") or delivery.get("merged") or not pr_aberto(connection_id, full, int(delivery["pr_number"])):
            db.event(job["id"], "info", f"Comentário de @{login} no {onde}, com o PR fechado: nada a fazer por aqui.")
            return {"ignored": "PR fechado", "job": job["id"]}
        return {"continuation": continuar(job, login, body, c.get("url"), start)}
    if status in SEM_PR and not c["pr"]:
        return {"retake": retomar(job, login, body, c.get("url"), start)}
    db.event(job["id"], "info", f"Comentário de @{login} no {onde} com o job {status}: nada a fazer por aqui.")
    return {"ignored": status, "job": job["id"]}


def pr_aberto(connection_id: int, full: str, number: int) -> bool:
    """O PR segue aberto no GitHub. Sem resposta dele, conta como aberto (a entrega confere de novo)."""
    from . import github
    try:
        pr = github.pull_request(connection_id, full, number)
    except Exception:  # noqa: BLE001
        return True
    return (pr or {}).get("state") != "closed" and not (pr or {}).get("merged")


def _novo_job(job: dict, title: str, issue: str, ticket: dict) -> int:
    from . import esteira
    s = esteira.regras(job["repo"])
    row = db.one("INSERT INTO jobs (title, issue, repo, agent, max_fixes, require_approval, ticket) VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
                 title[:200], issue[:20000], job["repo"], job["agent"], int(s["max_fixes"]), bool(s["require_approval"]), db.j(ticket))
    assert row is not None
    return row["id"]


def continuar(job: dict, login: str, body: str, url: str | None, start: Callable[[int], None]) -> int:
    """Job entregue com o PR aberto: um job novo na mesma branch, que atualiza o mesmo PR. Se já há uma continuação
    rodando para esse PR, o comentário entra nela como contexto."""
    delivery = job["result"]["delivery"]
    pr, branch = int(delivery["pr_number"]), delivery.get("branch") or f"vvbuilder/job-{job['id']}"
    aberta = db.one("""SELECT id FROM jobs WHERE repo = %s AND (ticket->'continuacao'->>'pr')::text = %s
                       AND status IN ('queued', 'running', 'paused', 'awaiting_answer', 'awaiting_approval') ORDER BY id DESC LIMIT 1""",
                    job["repo"], str(pr))
    if aberta:
        contexto(aberta["id"], login, body, url)
        db.event(aberta["id"], "info", f"Comentário de @{login} no PR #{pr}: entra como contexto nesta continuação.")
        return aberta["id"]
    ticket = {**(job["ticket"] or {"kind": "continuacao"}),
              "continuacao": {"job": job["id"], "pr": pr, "branch": branch, "autor": login, "comentario": url}}
    base_title = re.sub(r"\s*\(pedido no PR #\d+\)$", "", job["title"])
    issue = f"{job['issue']}\n\nPedido de @{login} no PR #{pr}{f' ({url})' if url else ''}, que já tem a mudança acima:\n{body}"
    novo = _novo_job(job, f"{base_title} (pedido no PR #{pr})", issue, ticket)
    db.event(novo, "info", f"Continuação do job #{job['id']}: o pedido de @{login} no PR #{pr}, na branch {branch}.")
    db.event(job["id"], "info", f"Pedido de @{login} no PR #{pr}: continua no job #{novo}.")
    start(novo)
    return novo


def retomar(job: dict, login: str, body: str, url: str | None, start: Callable[[int], None]) -> int:
    """Job que terminou sem PR (recusado, gates, nada a fazer, falha) e a pessoa comenta na issue: um job novo da mesma
    issue, com o comentário e como o anterior terminou."""
    issue = f"{job['issue']}\n\nO job #{job['id']} desta issue terminou como {job['status']}. Depois, @{login} comentou{f' ({url})' if url else ''}:\n{body}"
    novo = _novo_job(job, job["title"], issue, job["ticket"] or {})
    db.event(novo, "info", f"Retomada da issue pelo comentário de @{login} (o job #{job['id']} terminou como {job['status']}).")
    db.event(job["id"], "info", f"Comentário de @{login} na issue: retomada no job #{novo}.")
    start(novo)
    return novo
