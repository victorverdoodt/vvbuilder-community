#!/usr/bin/env python3
"""Fumaça do VVBuilder: sobe o orquestrador e o worker como o compose os sobe, com toda variável opcional vazia
(${VAR:-} do docker-compose.yml), e confere que os dois ficam no ar. O int('') de VVBUILDER_EVIDENCIA_REPETICOES
derrubou o orquestrador do operador em loop de restart; os testes de unidade importam os módulos, e este sobe o processo.

    DATABASE_URL=postgresql://... python3 scripts/fumaca.py [--python-orq .venv/bin/python] [--python-worker python3]

Precisa de um Postgres vazio em DATABASE_URL. Sai com 0 quando o painel responde e o worker manda o primeiro sinal.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
# O Compose da nuvem; no community (sem ele), o local.
COMPOSE = RAIZ / "docker-compose.yml" if (RAIZ / "docker-compose.yml").exists() else RAIZ / "docker-compose.local.yml"


def vazias() -> dict[str, str]:
    texto = COMPOSE.read_text(encoding="utf-8")
    return {n: "" for n in re.findall(r"\$\{([A-Z0-9_]+):-\}", texto)}


def obrigatorias() -> dict[str, str]:
    """As que o compose exige (${VAR:?...}), com um valor aleatório deste teste (o setup.sh gera as de verdade)."""
    texto = COMPOSE.read_text(encoding="utf-8")
    return {n: secrets.token_hex(16) for n in set(re.findall(r"\$\{([A-Z0-9_]+):\?", texto))}


def get(url: str, token: str | None = None):
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"} if token else {})
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.status, r.read()


def esperar(cond, segundos: float, procs: list[subprocess.Popen]) -> bool:
    fim = time.time() + segundos
    while time.time() < fim:
        for p in procs:
            if p.poll() is not None:
                return False
        try:
            if cond():
                return True
        except Exception:
            pass
        time.sleep(1)
    return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--python-orq", default=sys.executable)
    ap.add_argument("--python-worker", default=sys.executable)
    a = ap.parse_args()
    if not os.environ.get("DATABASE_URL"):
        print("DATABASE_URL não definido", file=sys.stderr)
        return 2
    token = secrets.token_hex(16)
    tmp = Path(tempfile.mkdtemp(prefix="vvb-fumaca-"))
    base = {**os.environ, **vazias(), **obrigatorias(), "WORKER_TOKEN": token, "PYTHONUNBUFFERED": "1"}
    # Como o Dockerfile sobe (app.iniciar): com a nuvem, a 8090 e a porta mTLS (serve.py), com a PKI num lugar só deste
    # teste; sem ela, só a 8090.
    orq_env = {**base, "VVBUILDER_MTLS_PORT": "18443", "VVBUILDER_PKI_DIR": str(tmp / "pki")}
    logs = {n: open(tmp / f"{n}.log", "w+") for n in ("orquestrador", "worker")}
    orq = subprocess.Popen([a.python_orq, "-m", "app.iniciar"], cwd=RAIZ / "orchestrator", env=orq_env,
                           stdout=logs["orquestrador"], stderr=subprocess.STDOUT)
    procs = [orq]
    ok = False
    try:
        url = "http://127.0.0.1:8090"
        if not esperar(lambda: get(f"{url}/api/state")[0] == 200, 90, procs):
            print("o orquestrador não ficou no ar", file=sys.stderr)
            return 1
        print("orquestrador no ar")
        wk_env = {**base, "ORCHESTRATOR_URL": url, "WORKER_NAME": "fumaca", "WORKER_DATA": str(tmp / "worker"), "TENANT_ENABLED": "false",
                  "VVBUILDER_SANDBOX": "processo"}
        wk = subprocess.Popen([a.python_worker, "-m", "vvbuilder_worker.main"], cwd=RAIZ / "worker", env=wk_env,
                              stdout=logs["worker"], stderr=subprocess.STDOUT)
        procs.append(wk)

        def worker_no_ar() -> bool:
            estado = json.loads(get(f"{url}/api/state")[1])
            return any(w.get("name") == "fumaca" for w in estado.get("workers", []))

        if not esperar(worker_no_ar, 60, procs):
            print("o worker não mandou sinal ao orquestrador", file=sys.stderr)
            return 1
        print("worker no ar")
        ok = True
        return 0
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()
        if not ok:
            for n, f in logs.items():
                f.seek(0)
                print(f"----- {n} (fim do log)\n{f.read()[-4000:]}", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
