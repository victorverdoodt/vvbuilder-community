"""Clientes: um VVBuilder (o do operador) atende vários clientes, cada um com o próprio VVCloud.

Cada cliente guarda o que o worker precisa para o release no VVCloud dele (endereço do painel, login do agente no
realm do cliente, robô do registro e chave da documentação) e o segredo do webhook que o VVCloud dele assina. As
chaves são as mesmas variáveis VVCLOUD_* do .env do worker e do output vvbuilder_worker do Terraform do cliente, então
o output entra direto:

    PUT /api/clients/acme  {"display_name": "Acme", "vvcloud": <terraform output -json vvbuilder_worker>}

O que é segredo fica cifrado no banco (VVBUILDER_SECRET_KEY) e nunca sai pela API do painel: só na resposta do claim
de um passo de release, deploy, documentação ou versão de app de um job do cliente, como o token do GitHub. O
webhook do cliente é /api/integrations/vvcloud/<cliente>/events.

Repositório e job sem cliente continuam com a configuração única do .env do worker (o VVBuilder de um cliente só).
"adopt_unassigned" passa essa configuração ao cliente: os repositórios e jobs sem cliente e, se ele não tiver um, o
segredo do webhook gravado em Conexões → VVCloud.
"""

from __future__ import annotations

import os
import re

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import db, github

router = APIRouter()

NAME = re.compile(r"^[a-z][a-z0-9-]{0,40}$")
# Os mesmos nomes do .env do worker e do output vvbuilder_worker do Terraform.
PUBLIC = ("VVCLOUD_URL", "VVCLOUD_TOKEN_URL", "VVCLOUD_CLIENT_ID", "VVCLOUD_REGISTRY", "VVCLOUD_REGISTRY_USER", "VVCLOUD_IMAGE_PREFIX",
          "VVCLOUD_S3_URL", "VVCLOUD_S3_REGION", "VVCLOUD_DOCS_BUCKETS")
SECRET = ("VVCLOUD_CLIENT_SECRET", "VVCLOUD_REGISTRY_PASSWORD", "VVCLOUD_DOCS_ACCESS_KEY", "VVCLOUD_DOCS_SECRET_KEY", "VVCLOUD_WEBHOOK_SECRET")
# Fica no orquestrador: o worker não confere o webhook.
ORCHESTRATOR_ONLY = ("VVCLOUD_WEBHOOK_SECRET",)
# Passos que falam com o VVCloud do cliente.
CLOUD_STEPS = ("release", "deploy", "docs", "app_tag")


class ClientInput(BaseModel):
    display_name: str | None = Field(default=None, max_length=100)
    # VVCLOUD_*: valor novo troca, "" apaga, chave ausente fica como está.
    vvcloud: dict[str, str] = {}
    # Passa a este cliente o que hoje não tem cliente (repositórios, jobs e o segredo do webhook de Conexões → VVCloud).
    adopt_unassigned: bool = False


def check_name(name: str) -> None:
    if not NAME.match(name):
        raise HTTPException(400, "Nome do cliente: letras minúsculas, números e hífen, começando por letra (ex.: acme).")


def by_name(name: str) -> dict:
    row = db.one("SELECT * FROM clients WHERE name = %s", name)
    if row is None:
        raise HTTPException(404, f"Cliente {name} não está cadastrado.")
    return row


def view(row: dict) -> dict:
    """O cliente para o painel: o que não é segredo e só os nomes dos segredos gravados."""
    secret = github.unseal(row["secret"])
    return {"id": row["id"], "name": row["name"], "display_name": row["display_name"], "vvcloud": row["config"],
            "secrets": sorted(k for k, v in secret.items() if v), "webhook_url": webhook_url(row["name"]),
            "repos": [r["name"] for r in db.q("SELECT name FROM repos WHERE client_id = %s ORDER BY name", row["id"])],
            "limits": row.get("limits") or {},
            "created_at": row["created_at"], "updated_at": row["updated_at"]}


def webhook_url(name: str) -> str:
    return f"{github.PUBLIC_URL}/api/integrations/vvcloud/{name}/events"


def validate(values: dict[str, str]) -> None:
    unknown = set(values) - set(PUBLIC) - set(SECRET)
    if unknown:
        raise HTTPException(400, f"Chaves desconhecidas em vvcloud: {', '.join(sorted(unknown))}. Use {', '.join(PUBLIC + SECRET)}.")
    for k, v in values.items():
        if not isinstance(v, str) or len(v) > 4000 or (v != v.strip()):
            raise HTTPException(400, f"{k}: texto sem espaço nas pontas, até 4000 caracteres.")
        if v and k.endswith("_URL") and not re.match(r"^https?://[^\s/]+", v):
            raise HTTPException(400, f"{k}: endereço http(s).")
    if values.get("VVCLOUD_WEBHOOK_SECRET") and len(values["VVCLOUD_WEBHOOK_SECRET"]) < 16:
        raise HTTPException(400, "VVCLOUD_WEBHOOK_SECRET: pelo menos 16 caracteres.")


def legacy_webhook_secret() -> str | None:
    row = db.one("SELECT secret FROM connections WHERE kind = 'vvcloud' ORDER BY id DESC LIMIT 1")
    if row and row["secret"]:
        return github.unseal(row["secret"]).get("secret")
    return os.environ.get("VVCLOUD_WEBHOOK_SECRET", "").strip() or None


@router.get("/api/clients")
def list_clients():
    return [view(r) for r in db.q("SELECT * FROM clients ORDER BY name")]


@router.get("/api/clients/{name}")
def get_client(name: str):
    return view(by_name(name))


@router.put("/api/clients/{name}")
def put_client(name: str, body: ClientInput):
    """Cadastra ou atualiza o cliente. Pode rodar de novo (o up.sh do operador e o Terraform do cliente rodam)."""
    check_name(name)
    validate(body.vvcloud)
    row = db.one("SELECT * FROM clients WHERE name = %s", name)
    config = dict(row["config"]) if row else {}
    secret = github.unseal(row["secret"]) if row else {}
    for k, v in body.vvcloud.items():
        target = secret if k in SECRET else config
        if v:
            target[k] = v
        else:
            target.pop(k, None)
    if body.adopt_unassigned and not secret.get("VVCLOUD_WEBHOOK_SECRET") and (legacy := legacy_webhook_secret()):
        secret["VVCLOUD_WEBHOOK_SECRET"] = legacy
    hook = secret.get("VVCLOUD_WEBHOOK_SECRET")
    if hook:
        # O webhook antigo (sem cliente no endereço) acha o cliente pelo segredo: dois clientes com o mesmo seria ambíguo.
        for other in db.q("SELECT name, secret FROM clients WHERE name <> %s", name):
            if github.unseal(other["secret"]).get("VVCLOUD_WEBHOOK_SECRET") == hook:
                raise HTTPException(409, f"O cliente {other['name']} já usa este segredo de webhook.")
    try:
        sealed = github.seal(secret) if secret else None
    except github.GitHubError as e:
        raise HTTPException(400, str(e))
    display = body.display_name if body.display_name is not None else (row["display_name"] if row else None)
    if row:
        db.q("UPDATE clients SET display_name = %s, config = %s, secret = %s, updated_at = now() WHERE id = %s", display, db.j(config), sealed, row["id"])
        client_id = row["id"]
    else:
        new = db.one("INSERT INTO clients (name, display_name, config, secret) VALUES (%s, %s, %s, %s) RETURNING id", name, display, db.j(config), sealed)
        assert new is not None
        client_id = new["id"]
    adopted: dict = {}
    if body.adopt_unassigned:
        adopted["repos"] = [r["name"] for r in db.q("UPDATE repos SET client_id = %s WHERE client_id IS NULL AND kind <> 'local' RETURNING name", client_id)]
        adopted["jobs"] = len(db.q("UPDATE jobs SET client_id = %s WHERE client_id IS NULL AND repo = ANY(%s) RETURNING id", client_id, adopted["repos"]))
        db.q("UPDATE connections SET client_id = %s WHERE client_id IS NULL AND kind = 'github'", client_id)
    changed = sorted(body.vvcloud)
    db.log("clients", f"cliente {name} {'atualizado' if row else 'cadastrado'}" + (f" ({', '.join(changed)})" if changed else "")
           + (f"; assumiu {len(adopted['repos'])} repositório(s) e {adopted['jobs']} job(s) sem cliente" if adopted else ""))
    return {**view(by_name(name)), **({"adopted": adopted} if adopted else {})}


@router.delete("/api/clients/{name}")
def delete_client(name: str):
    row = by_name(name)
    if db.one("SELECT 1 FROM repos WHERE client_id = %s", row["id"]):
        raise HTTPException(409, "O cliente ainda tem repositórios: tire-os antes (DELETE /api/repos/{id} ou PATCH com outro cliente).")
    db.q("UPDATE jobs SET client_id = NULL WHERE client_id = %s", row["id"])
    db.q("UPDATE connections SET client_id = NULL WHERE client_id = %s", row["id"])
    db.q("DELETE FROM clients WHERE id = %s", row["id"])
    db.log("clients", f"cliente {name} removido")
    return {"ok": True}


def resolve(name: str | None) -> int | None:
    """Nome do cliente (painel, API) para o id; None ou "" = sem cliente."""
    if not name:
        return None
    return by_name(name)["id"]


def for_worker(client_id: int | None, step: str) -> dict | None:
    """O cliente do job na resposta do claim. Nos passos que falam com o VVCloud vão as credenciais do VVCloud dele
    (o worker não cai no .env: um cliente sem a chave da documentação não publica no bucket de outro)."""
    if client_id is None:
        return None
    row = db.one("SELECT id, name, config, secret, limits FROM clients WHERE id = %s", client_id)
    if row is None:
        return None
    out: dict = {"name": row["name"]}
    if (row.get("limits") or {}).get("so_chave_propria"):
        # O portão do worker não usa a chave sem escopo no job deste cliente (agent_keys.py: @cliente:<nome>).
        out["so_chave_propria"] = True
    if step in CLOUD_STEPS:
        secret = github.unseal(row["secret"])
        out["vvcloud"] = {**{k: v for k, v in row["config"].items() if k in PUBLIC},
                          **{k: v for k, v in secret.items() if k in SECRET and k not in ORCHESTRATOR_ONLY}}
    return out


def webhook_secrets() -> list[tuple[int | None, str]]:
    """Os segredos que o webhook antigo (/api/integrations/vvcloud/events) aceita: os dos clientes, depois o sem cliente."""
    out: list[tuple[int | None, str]] = []
    for r in db.q("SELECT id, secret FROM clients ORDER BY id"):
        s = github.unseal(r["secret"]).get("VVCLOUD_WEBHOOK_SECRET")
        if s:
            out.append((r["id"], s))
    legacy = legacy_webhook_secret()
    if legacy:
        out.append((None, legacy))
    return out
