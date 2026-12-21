"""Revalida uma árvore Git imutável com o kit de segurança instalado, nunca com scripts do workspace."""
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

KIT = Path("/opt/vv-security")
BASE = {"node-lock", "python-pins", "explicit-nonroot", "env-ignore"}
# O status da prova é valor de protocolo (o orquestrador compara "unavailable"); o texto para pessoas sai daqui.
ROTULOS = {"passed": "passou", "failed": "falhou", "unavailable": "indisponível"}


def rotulo(status):
    return ROTULOS.get(status, status)


def materialize(repo, sha, root):
    def git(*args, **opts):
        return subprocess.run(["git", "-C", str(repo), *args], check=True, timeout=45,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **opts).stdout

    files = []
    total = 0
    for record in git("ls-tree", "-rzl", sha).split(b"\0"):
        if not record:
            continue
        spec, name = record.split(b"\t", 1)
        mode, kind, oid, size = spec.split()
        if mode not in (b"100644", b"100755") or kind != b"blob":
            continue
        path = Path(name.decode("utf8"))
        if path.is_absolute() or ".." in path.parts or ".git" in path.parts:
            raise ValueError("caminho fora do repositório")
        total += int(size)
        if total > 150 * 1024**2 or len(files) >= 15000:
            raise ValueError("repositório passa do limite de arquivos ou de tamanho")
        files.append((root / path, oid, int(size), mode))
    data = git("cat-file", "--batch", input=b"".join(oid + b"\n" for _, oid, _, _ in files))
    pos = 0
    for path, oid, size, mode in files:
        end = data.index(b"\n", pos)
        if data[pos:end].split() != [oid, b"blob", str(size).encode()]:
            raise ValueError("blob diferente do esperado")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data[end + 1:end + 1 + size])
        if mode == b"100755":
            path.chmod(0o755)
        pos = end + size + 2


def blocking(findings, threshold):
    ranks = {"all": 0, "info": 0, "low": 1, "medium": 2, "moderate": 2, "high": 3, "critical": 4}
    return [x for x in findings if ranks.get(str(x.get("severity")).lower(), 5) >= ranks[threshold]]


def recheck(repo, sha, control, threshold="all"):
    proof = {"commit": sha, "control": control, "status": "unavailable"}
    try:
        if not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", sha):
            return proof
        if control not in BASE | {"baseline", "gitleaks", "trivy", "osv"}:
            return proof
        args = [str(KIT / "check.py")] if control in BASE | {"baseline"} else [str(KIT / "runner.py"), control]
        if not Path(args[0]).is_file():
            return proof
        with tempfile.TemporaryDirectory() as folder:
            materialize(repo, sha, Path(folder))
            result = subprocess.run([sys.executable, "-I", *args], cwd=folder, timeout=230,
                                    env={"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8"},
                                    capture_output=True, check=True)
            report = json.loads(result.stdout)
            if not isinstance(report.get("findings"), list) or report.get("error"):
                return proof
            denied = blocking(report["findings"], threshold)
            proof.update(threshold=threshold, findings=len(report["findings"]), blocking=len(denied))
            if control == "baseline":
                checks = report["checks"]
                if not checks:
                    return proof
                proof["failed"] = [c["name"] for c in checks if c["passed"] is not True and c["name"] in BASE]
                passed = not denied and (bool(report["findings"]) or all(c["passed"] is True for c in checks))
            elif control in BASE:
                passed = next(c["passed"] for c in report["checks"] if c["name"] == control)
            else:
                if not report.get("files"):
                    return proof
                passed = not denied
            proof["status"] = "passed" if passed is True else "failed"
    except (OSError, ValueError, TypeError, AttributeError, KeyError, StopIteration, subprocess.SubprocessError):
        pass
    return proof
