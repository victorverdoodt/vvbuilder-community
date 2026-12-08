"""Aplica tenant/tenant.json no Control Plane do VVPost (idempotente).

Projeto, política da organização e de cada projeto (com a política do agente), vínculos do broker,
papel Developer para o worker e o registro do Execution Runner, cujo token vai para um arquivo
que só o runner lê.
"""

from __future__ import annotations

import os
import sys

from .tenant import TenantClient, load_config, wait_ready
from .util import HttpError


def main() -> int:
    client = TenantClient.from_env("TENANT_ADMIN_CLIENT")
    print(f"[tenant-setup] esperando o tenant em {client.cp_url}…", flush=True)
    wait_ready(client)
    me = client.call("GET", "/api/v1/me")
    print(f"[tenant-setup] conectado como {me.get('name')} ({', '.join(me.get('roles', []))})", flush=True)

    cfg = load_config()
    if cfg.get("organizationPolicy"):
        client.call("PUT", "/api/v1/admin/policies/org", cfg["organizationPolicy"])
        print("[tenant-setup] política da organização aplicada", flush=True)

    assignments = client.call("GET", "/api/v1/admin/role-assignments") or []
    assignments = assignments.get("assignments", assignments) if isinstance(assignments, dict) else assignments
    runners = client.call("GET", "/api/v1/admin/runners") or []
    runners = runners.get("runners", runners) if isinstance(runners, dict) else runners
    token_file = os.environ.get("TENANT_RUNNER_TOKEN_FILE", "/tenant/runner.token")

    for p in cfg.get("projects", []):
        key = p["key"]
        client.call("PUT", f"/api/v1/admin/projects/{key}", {"name": p.get("name", key)})
        if p.get("policy"):
            client.call("PUT", f"/api/v1/admin/policies/{key}", p["policy"])
        for s in p.get("secrets", []):
            body = {k: s[k] for k in ("provider", "vaultUrl", "reference", "roles") if k in s}
            client.call("PUT", f"/api/v1/admin/projects/{key}/secrets/{s['environment']}/{s['name']}", body)
        for dev in p.get("developers", []):
            if not any(a.get("subject") == dev and a.get("role") == "Developer" and a.get("project") in (key, None) for a in assignments):
                client.call("POST", "/api/v1/admin/role-assignments", {"subject": dev, "role": "Developer", "project": key})
                print(f"[tenant-setup] {dev} agora é Developer em {key}", flush=True)
        print(f"[tenant-setup] projeto {key}: política, segredos e papéis aplicados", flush=True)

        runner = p.get("runner")
        if runner:
            existing = [r for r in runners if r.get("name") == runner["name"] and r.get("project") == key and not r.get("revokedAt")]
            if existing and os.path.exists(token_file) and os.path.getsize(token_file) > 0:
                print(f"[tenant-setup] runner {runner['name']} já registrado", flush=True)
                continue
            for r in existing:  # sem o token guardado, o registro antigo não serve mais
                try:
                    client.call("DELETE", f"/api/v1/admin/runners/{r['id']}")
                except HttpError:
                    pass
            reg = client.call("POST", "/api/v1/admin/runners", {"name": runner["name"], "project": key, "labels": runner.get("labels", [])})
            os.makedirs(os.path.dirname(token_file), exist_ok=True)
            tmp = token_file + ".tmp"
            with open(tmp, "w") as f:
                f.write(reg["token"])
            os.chmod(tmp, 0o600)
            os.chown(tmp, 10001, 10001)  # o usuário "runner" da imagem do Execution Runner
            os.replace(tmp, token_file)
            print(f"[tenant-setup] runner {runner['name']} registrado (token em {token_file})", flush=True)

    print("[tenant-setup] tenant pronto", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
