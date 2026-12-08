"""Cliente do tenant VVPost: o Control Plane da organização, com token OIDC por client credentials.

O worker é um Developer do projeto no Control Plane: lê a política do agente, roda os testes de
contrato pelo Execution Runner (com os segredos do broker) e grava os passos do VVBuilder na trilha
central de auditoria. Nada disso sai do ambiente do cliente.
"""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone
from typing import Any

from .util import HttpError, http_json


def pelo_orquestrador() -> bool:
    """O token do tenant vem do orquestrador (configuração da máquina pareada, machines.profile)."""
    return (os.environ.get("TENANT_TOKEN_DO_ORQUESTRADOR") or "").lower() == "true" and bool(os.environ.get("VVBUILDER_URL"))


class TenantClient:
    def __init__(self, cp_url: str, token_url: str, client_id: str, client_secret: str):
        self.cp_url = cp_url.rstrip("/")
        self.token_url = token_url
        self.client_id = client_id
        self.client_secret = client_secret
        self._token: str | None = None
        self._expires = 0.0

    @classmethod
    def from_env(cls, prefix: str = "TENANT_CLIENT") -> "TenantClient":
        # No sandbox do job não há segredo do tenant: o worker deixa um access token curto num arquivo e o renova.
        if prefix == "TENANT_CLIENT" and os.environ.get("TENANT_TOKEN_FILE"):
            client = cls(os.environ["TENANT_CP_URL"], "", "", "")
            client.token_file = os.environ["TENANT_TOKEN_FILE"]
            return client
        # Máquina pareada: o segredo do client fica no servidor, e o access token vem do orquestrador pelo canal mTLS
        # (orchestrator/app/tenant_ponte.py).
        if prefix == "TENANT_CLIENT" and pelo_orquestrador():
            client = cls(os.environ["TENANT_CP_URL"], "", "", "")
            client.do_orquestrador = True
            return client
        return cls(os.environ["TENANT_CP_URL"], os.environ["TENANT_TOKEN_URL"], os.environ[f"{prefix}_ID"], os.environ[f"{prefix}_SECRET"])

    token_file: str | None = None
    do_orquestrador = False

    def token(self) -> str:
        if self.token_file:
            with open(self.token_file, encoding="utf-8") as f:
                return f.read().strip()
        if self._token and time.time() < self._expires - 30:
            return self._token
        if self.do_orquestrador:
            from . import machine
            url = (os.environ.get("ORCHESTRATOR_URL") or "").rstrip("/") + "/api/worker/tenant/token"
            res = http_json("GET", url, context=machine.context())
        else:
            res = http_json("POST", self.token_url, form={"grant_type": "client_credentials", "client_id": self.client_id, "client_secret": self.client_secret})
        self._token = res["access_token"]
        self._expires = time.time() + int(res.get("expires_in", 300))
        return self._token

    def call(self, method: str, path: str, body: Any = None, timeout: float = 30) -> Any:
        return http_json(method, f"{self.cp_url}{path}", body, headers={"Authorization": f"Bearer {self.token()}"}, timeout=timeout)

    # ---------------------------------------------------------------- para o worker

    def policy(self, project: str) -> dict[str, Any]:
        return self.call("GET", f"/api/v1/policy?project={project}") or {}

    def start_run(self, project: str, files: dict[str, Any], environments: list[str], labels: list[str] | None = None) -> int:
        res = self.call("POST", f"/api/v1/projects/{project}/runs", {"files": files, "environments": environments, "labels": labels or []})
        return int(res["id"])

    def run(self, run_id: int) -> dict[str, Any]:
        return self.call("GET", f"/api/v1/runs/{run_id}")

    def run_events(self, run_id: int, after: int = 0) -> list[dict[str, Any]]:
        res = self.call("GET", f"/api/v1/runs/{run_id}/events?after={after}")
        return res.get("events", []) if isinstance(res, dict) else []

    def audit(self, project: str, action: str, **data: Any) -> None:
        """Um evento na trilha central (kind agentPipeline). Só metadados: nunca código, corpo ou segredo."""
        event = {"at": datetime.now(timezone.utc).isoformat(), "kind": "agentPipeline", "action": action[:64], "project": project, **data}
        try:
            self.call("POST", "/api/v1/audit/events", {"events": [event]})
        except Exception as e:
            # Uma escrita só, com o fim de linha: o print escreve o texto e o \n separados, e no sandbox o resultado do
            # passo entrou entre os dois (job #301).
            aviso = " ".join(f"[tenant] auditoria falhou ({action}): {e}".split())[:600]
            sys.stderr.write(aviso + "\n")
            sys.stderr.flush()


def load_config() -> dict[str, Any]:
    with open(os.environ.get("TENANT_CONFIG", "/opt/vvbuilder/tenant/tenant.json"), encoding="utf-8") as f:
        return json.load(f)


def project_for_repo(repo: str) -> dict[str, Any] | None:
    try:
        cfg = load_config()
    except FileNotFoundError:
        return None
    return next((p for p in cfg.get("projects", []) if p.get("repo") == repo), None)


def wait_ready(client: TenantClient, attempts: int = 90) -> None:
    """Espera o IdP e o Control Plane responderem (o Keycloak leva uns segundos para subir)."""
    last: Exception | None = None
    for _ in range(attempts):
        try:
            client.token()
            http_json("GET", f"{client.cp_url}/healthz")
            client.call("GET", "/api/v1/me")
            return
        except (HttpError, OSError, KeyError) as e:
            last = e
            time.sleep(2)
    raise RuntimeError(f"Tenant VVPost não respondeu: {last}")
