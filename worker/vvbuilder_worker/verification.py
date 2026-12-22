"""Verificações confiáveis do worker. Nenhum acesso ao Docker nem caminho do host chega ao agente."""
import os
import re
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

from . import previa_isolada, security_review


def snapshot(repo):
    # Mantém o que está no stage e pega os arquivos novos sem mexer no índice do usuário.
    with tempfile.TemporaryDirectory() as folder:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(folder) / "index")}
        def git(*args):
            return subprocess.check_output(["git", "-c", "core.hooksPath=/dev/null", *args],
                                           cwd=repo, env=env, timeout=60, stderr=subprocess.DEVNULL).decode().strip()
        git("read-tree", "HEAD")
        git("add", "-A")
        return git("write-tree")


def docker(*args, cwd=None, timeout=30):
    out = subprocess.run(["docker", *args], cwd=cwd, timeout=timeout, check=True,
                         stderr=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True)
    return out.stdout.strip()


def context(repo, revision, root):
    security_review.materialize(repo, revision, root)
    for path in root.rglob("*"):
        if path.is_file() and (path.name.lower().startswith(".env") or
                path.name.lower() in {".npmrc", ".netrc", "id_rsa", "id_ed25519"} or
                path.suffix.lower() in {".pem", ".key", ".pfx"}):
            path.unlink()
    source = (root / "Dockerfile").read_text("utf8")
    # Restringe o frontend do build e as entradas remotas. Nada de interpolação do Compose no host.
    if (re.search(r"(?im)^\s*(?:#\s*(?:syntax|escape)\s*=|ADD\b|VOLUME\b|ONBUILD\b)", source)
            or not re.search(r"(?im)^\s*HEALTHCHECK\s+.*CMD\b", source)):
        raise ValueError("O Dockerfile precisa de HEALTHCHECK CMD e não pode ter ADD, VOLUME, ONBUILD nem diretivas do parser")


def build(root, name, labels=()):
    # O código do cliente nunca roda no kernel do host: BuildKit descartável no gVisor (previa_isolada.py).
    previa_isolada.construir(root, name, labels)


def healthcheck(repo, revision):
    name = "vvb-check-" + uuid.uuid4().hex
    phase = "contexto"
    try:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            context(repo, revision, root)
            if any((root / x).is_file() for x in ("compose.yaml", "compose.yml", "docker-compose.yml", "docker-compose.yaml")):
                from .preview import launch, destroy
                stack = "vvb-dev-" + uuid.uuid4().hex[:24]
                try:
                    launch(stack, repo, revision, 0, 900, lambda line: None)
                    return "passed"
                finally:
                    destroy(stack)
            previa_isolada.exigir()
            phase = "build"
            build(root, name)
            phase = "início"
            docker("run", "-d", "--name", name, *previa_isolada.runtime_args(), "--network=none", "--cap-drop=ALL",
                   "--security-opt=no-new-privileges", "--pids-limit=128", "--memory=512m",
                   "--cpus=1", "--user=65532:65532", "--log-driver=none", "--health-interval=2s",
                   "--health-timeout=3s", "--health-retries=10", name)
            phase = "healthcheck"
            for _ in range(30):
                state = docker("inspect", "--format", "{{.State.Running}}/{{.State.Health.Status}}", name)
                if state == "true/healthy":
                    return "passed"
                if state != "true/starting":
                    break
                time.sleep(1)
            return "HEALTHCHECK falhou ou passou do tempo"
    except ValueError as e:
        return str(e)[:1400]
    except (OSError, subprocess.SubprocessError):
        return phase + " indisponível"
    finally:
        for args in (("rm", "-fv", name), ("image", "rm", name)):
            try:
                docker(*args)
            except (OSError, subprocess.SubprocessError):
                pass


def evaluate(repo, revision, checks, log):
    results = {}
    if "security" in checks:
        proofs = [security_review.recheck(repo, revision, c, checks["security"].get("threshold", "all")) for c in checks["security"]["controls"]]
        results["security"] = {"ok": bool(proofs) and all(p["status"] == "passed" for p in proofs),
                               "output": ", ".join(p["control"] + "=" + security_review.rotulo(p["status"]) + (" (" + ", ".join(p["failed"]) + ")" if p.get("failed") else "") for p in proofs),
                               "evidence": proofs}
    if "environment" in checks:
        status = (healthcheck(repo, revision) if results.get("security", {}).get("ok", True)
                  else "pulado porque a segurança falhou")
        results["environment"] = {"ok": status == "passed", "output": status}
    for key, value in results.items():
        log(f"[{key}] {revision[:12]} {value['output']}")
    return results


def verify_workspace(task, result, log):
    from . import steps
    repo = steps.workdir_path(task)
    checks = evaluate(repo, snapshot(repo), task["required_checks"], log)
    result.setdefault("gates", {}).update(checks)
    result["verified_checks"] = task["required_checks"]
    result["ok"] = all(g["ok"] for g in checks.values())


def before_push(task, repo, sha, log):
    results = evaluate(repo, sha, task["required_checks"], log)
    if not all(g["ok"] for g in results.values()):
        raise RuntimeError("Entrega bloqueada " + ", ".join(k for k, g in results.items() if not g["ok"]))
