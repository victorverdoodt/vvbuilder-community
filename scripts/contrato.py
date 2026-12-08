"""Roda o contrato do VVBuilder no VVPost: sobe o orquestrador num Postgres vazio e passa os cenários e fluxos de
vvpost/ (vvpost run --env local) contra ele. Antes, confere que a spec (scripts/openapi.py) e o conector (vvpost sync)
estão em dia e que o workspace passa no lint.

    DATABASE_URL=postgresql://... VVPOST_CLI=../vvpost-community/out/main/cli.js python3 scripts/contrato.py [--junit x.xml]

Sai com 0 quando tudo passa. O CLI vem do vvpost-community (npm ci --ignore-scripts && npm run build).
"""

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fumaca  # noqa: E402

RAIZ = fumaca.RAIZ
URL = "http://127.0.0.1:8090"


def vvpost(cli: str, *args: str) -> int:
    print("$ vvpost " + " ".join(args), flush=True)
    return subprocess.run(["node", cli, *args], cwd=RAIZ).returncode


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--python-orq", default=sys.executable)
    ap.add_argument("--junit")
    a = ap.parse_args()
    cli = os.environ.get("VVPOST_CLI")
    if not cli or not os.environ.get("DATABASE_URL"):
        print("defina DATABASE_URL e VVPOST_CLI", file=sys.stderr)
        return 2
    if subprocess.run([sys.executable, "scripts/openapi.py", "--check"], cwd=RAIZ).returncode:
        return 1
    for passo in (("sync", "--workspace", "vvpost", "--check"), ("validate", "--workspace", "vvpost", "--lint")):
        if vvpost(cli, *passo):
            return 1
    tmp = Path(tempfile.mkdtemp(prefix="vvb-contrato-"))
    env = {**os.environ, **fumaca.vazias(), **fumaca.obrigatorias(), "PYTHONUNBUFFERED": "1",
           "VVBUILDER_MTLS_PORT": "18443", "VVBUILDER_PKI_DIR": str(tmp / "pki")}
    log = open(tmp / "orquestrador.log", "w+")
    orq = subprocess.Popen([a.python_orq, "-m", "app.iniciar"], cwd=RAIZ / "orchestrator", env=env,
                           stdout=log, stderr=subprocess.STDOUT)
    try:
        if not fumaca.esperar(lambda: fumaca.get(f"{URL}/api/state")[0] == 200, 90, [orq]):
            log.seek(0)
            print("o orquestrador não ficou no ar\n" + log.read()[-4000:], file=sys.stderr)
            return 1
        args = ["run", "--workspace", "vvpost", "--env", "local", "--var", f"BASE_URL={URL}", "--no-color"]
        if a.junit:
            args += ["--junit", a.junit]
        return vvpost(cli, *args)
    finally:
        orq.terminate()
        try:
            orq.wait(10)
        except subprocess.TimeoutExpired:
            orq.kill()


if __name__ == "__main__":
    sys.exit(main())
