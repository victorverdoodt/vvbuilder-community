"""Recheck an immutable Git tree with the installed security kit, never workspace scripts."""
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

KIT = Path("/opt/vv-security")
BASE = {"node-lock", "python-pins", "explicit-nonroot", "env-ignore"}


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
            raise ValueError("path")
        total += int(size)
        if total > 150 * 1024**2 or len(files) >= 15000:
            raise ValueError("limit")
        files.append((root / path, oid, int(size)))
    data = git("cat-file", "--batch", input=b"".join(oid + b"\n" for _, oid, _ in files))
    pos = 0
    for path, oid, size in files:
        end = data.index(b"\n", pos)
        if data[pos:end].split() != [oid, b"blob", str(size).encode()]:
            raise ValueError("blob")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data[end + 1:end + 1 + size])
        pos = end + size + 2


def recheck(repo, sha, control):
    proof = {"commit": sha, "control": control, "status": "unavailable"}
    try:
        if not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", sha):
            return proof
        if control not in BASE | {"gitleaks", "trivy", "osv"}:
            return proof
        args = [str(KIT / "check.py")] if control in BASE else [str(KIT / "runner.py"), control]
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
            if control in BASE:
                passed = next(c["passed"] for c in report["checks"] if c["name"] == control)
            else:
                if not report.get("files"):
                    return proof
                passed = not report["findings"]
            proof["status"] = "passed" if passed is True else "failed"
    except (OSError, ValueError, TypeError, AttributeError, KeyError, StopIteration, subprocess.SubprocessError):
        pass
    return proof
