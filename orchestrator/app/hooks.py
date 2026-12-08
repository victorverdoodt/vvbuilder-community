"""Webhooks do GitHub App: a issue e o push chegam na hora, sem esperar a consulta periódica.

O GitHub assina cada entrega com HMAC-SHA256 do corpo (X-Hub-Signature-256) usando o segredo do webhook do app, que
fica cifrado na conexão. A entrega diz a instalação (installation.id), que acha a conexão e o segredo; sem ela, vale a
conexão cujo segredo confere.

- issues (opened, reopened, labeled): a issue aberta com a etiqueta da fonte vira job pelo mesmo caminho da consulta
  (tickets.take_issue), com o mesmo ticket único: a consulta que vier depois não cria outro.
- issues (closed): o job da issue que ainda não entregou é cancelado; o entregue com o PR aberto tem o PR fechado
  (tickets.issue_closed). Fechada pelo próprio app (depois do merge), nada muda.
- issue_comment, pull_request_review, pull_request_review_comment: o comentário de uma pessoa na issue ou no PR de um
  job chega ao job (conversa.py): resposta, pedido de mudança, contexto, continuação no mesmo PR ou retomada da issue.
- push: commit numa branch vigiada pela extensão de entrega (deploy, promoção, versão do app) acorda o pipeline dela.
- ping: o GitHub manda ao ligar o webhook; marca a conexão como "recebendo eventos".

Toda entrega assinada grava webhook_at na conexão. Com ele, a consulta das issues e das branches daquela conexão
passa a rodar a cada tickets.FALLBACK_S (padrão 300 s), só para pegar uma entrega perdida.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time
from typing import Callable

from fastapi import APIRouter, HTTPException, Request

from . import db, github

router = APIRouter()
_start: Callable[[int], None] | None = None
_resume: Callable[[int, dict], None] | None = None
ISSUE_ACTIONS = {"opened", "reopened", "labeled"}
COMMENT_EVENTS = ("issue_comment", "pull_request_review", "pull_request_review_comment")


def init(start: Callable[[int], None], resume: Callable[[int, dict], None] | None = None) -> None:
    global _start, _resume
    _start, _resume = start, resume


def _signed(secret: str, raw: bytes, sig: str) -> bool:
    return bool(sig) and hmac.compare_digest(sig, "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest())


def find_connection(raw: bytes, sig: str, installation_id: int | None) -> dict | None:
    """A conexão do GitHub que assinou a entrega: pela instalação, senão pelo segredo que confere."""
    rows = db.q("SELECT id, config, secret FROM connections WHERE kind = 'github' AND secret IS NOT NULL ORDER BY id")
    if installation_id is not None:
        same = [r for r in rows if str(r["config"].get("installation_id")) == str(installation_id)]
        rows = same + [r for r in rows if r not in same]
    for r in rows:
        try:
            secret = github.unseal(r["secret"]).get("webhook_secret")
        except Exception:
            continue
        if secret and _signed(secret, raw, sig):
            return r
    return None


@router.post("/api/hooks/github", status_code=202)
async def github_hook(request: Request):
    raw = await request.body()
    try:
        payload = json.loads(raw or b"{}")
    except ValueError:
        raise HTTPException(400, "corpo não é JSON") from None
    inst = (payload.get("installation") or {}).get("id")
    conn = find_connection(raw, request.headers.get("x-hub-signature-256", ""), inst)
    if conn is None:
        raise HTTPException(401, "assinatura inválida")
    event = request.headers.get("x-github-event", "")
    db.q("UPDATE connections SET config = config || %s WHERE id = %s",
         db.j({"webhook_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "webhook_event": event}), conn["id"])
    if event == "ping":
        db.log("connections", f"webhook do GitHub ligado na conexão {conn['id']} ({conn['config'].get('slug')})")
        return {"ok": True}
    # O GitHub espera a resposta em 10 s: o job, o comentário na issue e o pipeline seguem fora da requisição.
    threading.Thread(target=handle, args=(conn["id"], event, payload), daemon=True, name="hook").start()
    return {"ok": True, "event": event}


def handle(connection_id: int, event: str, payload: dict) -> dict:
    try:
        full = (payload.get("repository") or {}).get("full_name")
        if event == "issues":
            return on_issue(connection_id, full, payload)
        if event == "push":
            return on_push(connection_id, full, payload)
        if event in COMMENT_EVENTS and full:
            from . import conversa
            return conversa.receber(connection_id, full, event, payload, _start or (lambda _: None), _resume or (lambda *_: None))
        if event in ("installation", "installation_repositories"):
            db.log("connections", f"conexão {connection_id}: instalação {payload.get('action')} no GitHub")
        return {"ignored": event}
    except Exception as e:
        db.log("connections", f"webhook {event} da conexão {connection_id}: {e}", "error")
        return {"error": str(e)}


def on_issue(connection_id: int, full: str | None, payload: dict) -> dict:
    from . import tickets

    issue = payload.get("issue") or {}
    if payload.get("action") == "closed" and full and "pull_request" not in issue:
        by = str((payload.get("sender") or {}).get("login") or "?")
        if by.endswith("[bot]"):
            # O próprio VVBuilder fecha a issue depois do merge (tickets.close): nada a cancelar.
            return {"ignored": "closed by bot"}
        return {"closed": tickets.issue_closed(connection_id, full, issue, by)}
    marcados = []
    if payload.get("action") == "reopened" and full and "pull_request" not in issue:
        by = str((payload.get("sender") or {}).get("login") or "?")
        if not by.endswith("[bot]") and issue.get("number"):
            from . import errada
            marcados = errada.reaberta(connection_id, full, int(issue["number"]), by)  # o que o job entregou não resolveu
    if payload.get("action") not in ISSUE_ACTIONS or issue.get("state") != "open" or "pull_request" in issue or not full:
        return {"ignored": payload.get("action")}
    names = {(l.get("name") if isinstance(l, dict) else l) for l in issue.get("labels") or []}
    jobs = []
    for row in db.q("""SELECT s.id, s.kind, s.config, r.id AS repo_id, r.name, r.full_name, r.connection_id
                       FROM ticket_sources s JOIN repos r ON r.id = s.repo_id
                       WHERE s.enabled AND s.kind = 'github_issues' AND r.connection_id = %s AND lower(r.full_name) = lower(%s)""",
                    connection_id, full):
        label = row["config"].get("label") or None
        if label and label not in names:
            continue
        job = tickets.take_issue(row, issue, _start or (lambda _: None))
        if job is not None:
            jobs.append(job)
    return {"jobs": jobs, **({"errada": marcados} if marcados else {})}


def on_push(connection_id: int, full: str | None, payload: dict) -> dict:
    from . import extensoes

    ref = payload.get("ref") or ""
    if not ref.startswith("refs/heads/") or not full or payload.get("deleted"):
        return {"ignored": ref}
    branch = ref[len("refs/heads/"):]
    woke, errados = [], []
    for r in db.q("""SELECT id, default_branch, deploy_branches, mobile_release FROM repos
                     WHERE kind = 'github' AND connection_id = %s AND lower(full_name) = lower(%s)""", connection_id, full):
        # As branches vigiadas são da extensão de entrega (ext_vvcloud.py: deploy por branch e versão do app).
        if [fn for fn in extensoes.pronto().ao_push if fn(r, branch)]:
            woke.append(r["id"])
        if branch == r["default_branch"] and not errados:
            from . import errada
            errados = errada.revertidos(connection_id, full, payload.get("commits") or [])  # o revert de um PR do job
    return {"woke": woke, **({"errada": errados} if errados else {})}
