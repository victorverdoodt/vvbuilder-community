"""Fontes de tickets fora do GitHub: Jira Cloud, Linear e GitLab (gitlab.com ou self-managed).

O código continua num repositório do GitHub conectado; o ticket vem de outro lugar. Cada conexão guarda o endereço e o
login (o que não é segredo) em config e o token, cifrado com VVBUILDER_SECRET_KEY, em secret:

- Jira Cloud: e-mail e token de API da Atlassian (id.atlassian.com, Security, API tokens), autenticação Basic.
- Linear: chave de API pessoal (Settings, Account, Security & access).
- GitLab: token de acesso pessoal, de grupo ou de projeto com o escopo api.

A fonte liga a conexão a um repositório do VVBuilder: o projeto do Jira, o time do Linear ou o projeto do GitLab, e a
etiqueta (padrão "vvbuilder"; no Jira vale também uma JQL inteira). Ticket aberto com a etiqueta vira job, como a issue
do GitHub, com a chave no título (o Jira e o Linear ligam o PR ao ticket pela chave); o VVBuilder comenta no ticket ao
pegar, na entrega e na falha. A consulta segue tickets.POLL_S; com o webhook da conexão
(/api/hooks/<tipo>/<conexão>, assinado com o segredo que o VVBuilder gera), o ticket chega na hora e a consulta vira
rede de segurança, como no GitHub.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from . import db, github

router = APIRouter()
KINDS = {"jira": "jira", "linear": "linear", "gitlab": "gitlab_issues"}  # conexão -> tipo da fonte
SOURCE_KINDS = set(KINDS.values())
LABELS = {"jira": "Jira", "linear": "Linear", "gitlab": "GitLab"}
LINEAR_URL = "https://api.linear.app"
_start: Callable[[int], None] | None = None

class TrackerError(Exception):
    pass


def init(start: Callable[[int], None]) -> None:
    global _start
    _start = start


# ---------------------------------------------------------------- HTTP

def http(method: str, url: str, headers: dict, body: Any = None, what: str = "") -> Any:
    h = {"Accept": "application/json", "User-Agent": "vvbuilder", **headers}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data, method=method, headers=h), timeout=30) as r:
            raw = r.read().decode()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:300]
        hint = " (token sem permissão ou vencido)" if e.code in (401, 403) else ""
        raise TrackerError(f"{what or url} respondeu {e.code}{hint}: {detail}") from None
    except urllib.error.URLError as e:
        raise TrackerError(f"{what or url} inacessível: {e.reason}") from None


def connection(connection_id: int) -> tuple[str, dict, dict]:
    row = db.one("SELECT kind, config, secret FROM connections WHERE id = %s", connection_id)
    if row is None or row["kind"] not in KINDS:
        raise TrackerError(f"Conexão {connection_id} não é do Jira, do Linear nem do GitLab.")
    return row["kind"], row["config"], github.unseal(row["secret"])


# ---------------------------------------------------------------- Jira Cloud

def _jira(config: dict, secret: dict, method: str, path: str, body: Any = None) -> Any:
    auth = base64.b64encode(f"{config['email']}:{secret['token']}".encode()).decode()
    return http(method, f"{config['base_url']}{path}", {"Authorization": f"Basic {auth}"}, body, "Jira")


def adf_text(node: Any) -> str:
    """Texto de um documento ADF (a descrição do Jira Cloud na API v3)."""
    if isinstance(node, str) or node is None:
        return node or ""
    if isinstance(node, list):
        return "".join(adf_text(n) for n in node)
    kind, text = node.get("type"), node.get("text") or ""
    inner = adf_text(node.get("content"))
    if kind == "hardBreak":
        return "\n"
    if kind in ("paragraph", "heading", "codeBlock", "blockquote", "rule"):
        return inner + "\n\n"
    if kind == "listItem":
        return "- " + inner.strip() + "\n"
    if kind in ("mention", "emoji"):
        return (node.get("attrs") or {}).get("text") or ""
    return text + inner


def jira_jql(config: dict) -> str:
    if config.get("jql"):
        return config["jql"]
    q = f'project = "{config["project"]}" AND statusCategory != Done'
    if config.get("label"):
        q += f' AND labels = "{config["label"]}"'
    return q + " ORDER BY created ASC"


def jira_open(config: dict, secret: dict, source: dict) -> list[dict]:
    r = _jira(config, secret, "POST", "/rest/api/3/search/jql",
              {"jql": jira_jql(source), "fields": ["summary", "description", "labels"], "maxResults": 50})
    return [{"external_id": i["key"], "url": f"{config['base_url']}/browse/{i['key']}", "title": (i.get("fields") or {}).get("summary") or i["key"],
             "body": adf_text((i.get("fields") or {}).get("description")).strip()} for i in r.get("issues") or []]


def jira_comment(config: dict, secret: dict, key: str, text: str) -> None:
    doc = {"type": "doc", "version": 1, "content": [{"type": "paragraph", "content": [{"type": "text", "text": text}]}]}
    _jira(config, secret, "POST", f"/rest/api/3/issue/{urllib.parse.quote(key)}/comment", {"body": doc})


# ---------------------------------------------------------------- Linear

def _linear(config: dict, secret: dict, query: str, variables: dict | None = None) -> dict:
    r = http("POST", f"{config.get('base_url') or LINEAR_URL}/graphql", {"Authorization": secret["token"]}, {"query": query, "variables": variables or {}}, "Linear")
    if r.get("errors"):
        raise TrackerError("Linear: " + "; ".join(e.get("message", "?") for e in r["errors"])[:300])
    return r["data"]


def _linear_issues_query(with_label: bool) -> str:
    label = ", labels: {name: {eqIgnoreCase: $label}}" if with_label else ""
    return ("query($team: String!" + (", $label: String!" if with_label else "") + ") {\n"
            "  issues(first: 50, orderBy: createdAt, filter: {team: {key: {eq: $team}}, state: {type: {nin: [\"completed\", \"canceled\"]}}"
            + label + "}) {\n    nodes { id identifier title description url }\n  }\n}")


def linear_open(config: dict, secret: dict, source: dict) -> list[dict]:
    label = source.get("label") or None
    data = _linear(config, secret, _linear_issues_query(bool(label)), {"team": source["team"], **({"label": label} if label else {})})
    return [{"external_id": i["identifier"], "url": i.get("url"), "title": i.get("title") or i["identifier"], "body": i.get("description") or ""}
            for i in data["issues"]["nodes"]]


def linear_comment(config: dict, secret: dict, identifier: str, text: str) -> None:
    issue = _linear(config, secret, "query($id: String!) { issue(id: $id) { id } }", {"id": identifier})["issue"]
    _linear(config, secret, "mutation($input: CommentCreateInput!) { commentCreate(input: $input) { success } }",
            {"input": {"issueId": issue["id"], "body": text}})


# ---------------------------------------------------------------- GitLab

def _gitlab(config: dict, secret: dict, method: str, path: str, body: Any = None) -> Any:
    return http(method, f"{config['base_url']}/api/v4{path}", {"PRIVATE-TOKEN": secret["token"]}, body, "GitLab")


def gitlab_open(config: dict, secret: dict, source: dict) -> list[dict]:
    project = source["project"]
    qs = "state=opened&per_page=50&order_by=created_at&sort=asc" + (f"&labels={urllib.parse.quote(source['label'])}" if source.get("label") else "")
    out = _gitlab(config, secret, "GET", f"/projects/{urllib.parse.quote(project, safe='')}/issues?{qs}")
    return [{"external_id": f"{project}#{i['iid']}", "url": i.get("web_url"), "title": i.get("title") or f"#{i['iid']}", "body": i.get("description") or ""}
            for i in out]


def gitlab_comment(config: dict, secret: dict, external_id: str, text: str) -> None:
    project, _, iid = external_id.rpartition("#")
    _gitlab(config, secret, "POST", f"/projects/{urllib.parse.quote(project, safe='')}/issues/{int(iid)}/notes", {"body": text})


OPEN = {"jira": jira_open, "linear": linear_open, "gitlab": gitlab_open}
COMMENT = {"jira": jira_comment, "linear": linear_comment, "gitlab": gitlab_comment}


def whoami(kind: str, config: dict, secret: dict) -> str:
    """Confere o token na hora de conectar; devolve o nome de quem o token é."""
    if kind == "jira":
        me = _jira(config, secret, "GET", "/rest/api/3/myself")
        return me.get("displayName") or me.get("emailAddress") or me.get("accountId") or "?"
    if kind == "linear":
        me = _linear(config, secret, "{ viewer { name email } }")["viewer"]
        return me.get("name") or me.get("email") or "?"
    me = _gitlab(config, secret, "GET", "/user")
    return me.get("username") or me.get("name") or "?"


# ---------------------------------------------------------------- uso pelo tickets.py

def poll_source(row: dict, create: Callable[..., int | None], start: Callable[[int], None]) -> None:
    """Uma passada numa fonte jira/linear/gitlab_issues: ticket novo vira job. A confirmação sai depois do Planner,
    dizendo o que vai mudar (graph.plan), pela fila de saída."""
    kind, config, secret = connection(row["source_connection_id"])
    for t in OPEN[kind](config, secret, row["config"]):
        title = t["title"] if t["title"].startswith(t["external_id"]) else f"{t['external_id']} {t['title']}"
        create({"id": row["id"], "kind": row["kind"], "config": row["config"]}, {"name": row["name"]}, t["external_id"], t["url"], title, t["body"], start)


def comment_on(source_id: int, external_id: str, text: str) -> None:
    row = db.one("SELECT connection_id FROM ticket_sources WHERE id = %s", source_id)
    if not row or not row["connection_id"]:
        raise TrackerError(f"Fonte {source_id} sem conexão.")
    kind, config, secret = connection(row["connection_id"])
    COMMENT[kind](config, secret, external_id, text)


def pr_note(ticket: dict) -> str:
    """O que vai no corpo do PR para ligar o ticket: a palavra que fecha no Linear, a chave no Jira, o link no GitLab."""
    key, url = ticket.get("external_id"), ticket.get("url")
    if ticket.get("kind") == "linear":
        return f"\n\nFixes {key}"
    if ticket.get("kind") == "jira":
        return f"\n\nJira: [{key}]({url})" if url else f"\n\nJira: {key}"
    if ticket.get("kind") == "gitlab_issues":
        return f"\n\nGitLab: [{key}]({url})" if url else f"\n\nGitLab: {key}"
    return ""


# ---------------------------------------------------------------- API do painel

class TrackerConnect(BaseModel):
    name: str = Field(default="", max_length=60)
    base_url: str | None = Field(default=None, max_length=300, pattern=r"^https?://[^\s/]+(/[^\s]*)?$")
    email: str | None = Field(default=None, max_length=200)
    token: str = Field(min_length=8, max_length=500)
    client: str | None = Field(default=None, max_length=41)


@router.post("/api/connections/{kind}", status_code=201)
def connect(kind: str, body: TrackerConnect):
    from . import clients

    if kind not in KINDS:
        raise HTTPException(404)
    base = (body.base_url or "").rstrip("/")
    if kind == "jira" and (not base or not body.email):
        raise HTTPException(400, "Jira: informe o endereço do site (https://<empresa>.atlassian.net), o e-mail e o token de API.")
    if kind == "gitlab":
        base = base or "https://gitlab.com"
    config = {"base_url": base} if base else {}
    if body.email:
        config["email"] = body.email.strip()
    secret = {"token": body.token.strip(), "webhook_secret": secrets.token_hex(24)}
    try:
        config["account"] = whoami(kind, config, secret)
    except TrackerError as e:
        raise HTTPException(400, f"O token não foi aceito: {e}") from None
    name = body.name.strip() or f"{LABELS[kind]} ({config['account']})"
    row = db.one("INSERT INTO connections (kind, name, config, secret, status, client_id) VALUES (%s, %s, %s, %s, 'ready', %s) RETURNING id",
                 kind, name, db.j(config), github.seal(secret), clients.resolve(body.client))
    assert row is not None
    db.log("connections", f"{LABELS[kind]} conectado como {config['account']} (conexão {row['id']})")
    return {"id": row["id"], "account": config["account"], **hook_info(kind, row["id"], secret["webhook_secret"])}


def hook_info(kind: str, connection_id: int, secret: str) -> dict:
    where = {"jira": "Configurações do sistema, WebHooks (evento Issue: created, updated), com o segredo",
             "linear": "Settings, API, Webhooks (Data change events: Issues), com o segredo de assinatura",
             "gitlab": "Settings, Webhooks do projeto (Issues events), com o segredo no Secret token"}[kind]
    return {"webhook_url": f"{github.PUBLIC_URL}/api/hooks/{kind}/{connection_id}", "webhook_secret": secret,
            "next": f"Opcional, para o ticket chegar na hora: crie o webhook em {where}. Sem ele, a consulta periódica pega os tickets."}


def rotate_hook(connection_id: int) -> dict:
    kind, config, secret = connection(connection_id)
    secret["webhook_secret"] = secrets.token_hex(24)
    db.q("UPDATE connections SET secret = %s WHERE id = %s", github.seal(secret), connection_id)
    return hook_info(kind, connection_id, secret["webhook_secret"])


def _verified(kind: str, secret: str, raw: bytes, headers: Any) -> bool:
    if kind == "gitlab":
        return hmac.compare_digest(headers.get("x-gitlab-token", ""), secret)
    mac = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    if kind == "linear":
        return hmac.compare_digest(headers.get("linear-signature", ""), mac)
    return hmac.compare_digest(headers.get("x-hub-signature", ""), f"sha256={mac}")  # Jira Cloud, webhook com segredo


@router.post("/api/hooks/{kind}/{connection_id}", status_code=202)
async def tracker_hook(kind: str, connection_id: int, request: Request):
    """Aviso do Jira, do Linear ou do GitLab: confere a assinatura e consulta as fontes da conexão na hora."""
    raw = await request.body()
    row = db.one("SELECT kind, secret FROM connections WHERE id = %s", connection_id)
    secret = github.unseal(row["secret"]).get("webhook_secret") if row and row["kind"] == kind and kind in KINDS else None
    if not secret or not _verified(kind, secret, raw, request.headers):
        raise HTTPException(401, "assinatura inválida")
    db.q("UPDATE connections SET config = config || %s WHERE id = %s",
         db.j({"webhook_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}), connection_id)
    threading.Thread(target=poll_connection, args=(connection_id,), daemon=True, name="hook").start()
    return {"ok": True}


def poll_connection(connection_id: int) -> None:
    from . import tickets

    try:
        tickets.poll_once(_start or (lambda _: None), force=True, connection_id=connection_id)
    except Exception as e:
        db.log("tickets", f"webhook da conexão {connection_id}: {e}", "error")
