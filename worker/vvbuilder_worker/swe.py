"""SWE-bench no worker (orchestrator benchmark_swe.py): o repositório da instância no commit base, a predição (o diff do
job contra esse commit) e os gates de um repositório Python sem o vvbuilder.json nem o contrato no VVPost.

O repositório: o worker busca só o commit base (fetch raso pelo SHA, que o GitHub aceita), sem o histórico depois dele
nem as outras branches, para o agente não achar a correção num commit futuro. Um repositório local por commit, como os
outros casos do benchmark.

Os gates: o ambiente da instância (as dependências do projeto na versão certa) vive na imagem do harness oficial, que
não entra no sandbox do job. Aqui eles conferem o que dá para conferir sem esse ambiente: o job mudou alguma coisa e os
.py mudados compilam. A nota de verdade é a do harness, depois.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile

from . import steps

COMMIT = re.compile(r"^[0-9a-f]{40}$")
# O que é do VVBuilder dentro da pasta do job e não entra na predição.
FORA = (":(exclude,glob).vvbuilder*", ":(exclude,glob).vvbuilder*/**", ":(exclude,glob)**/__pycache__/**", ":(exclude,glob)**/*.pyc")


def _git(args: list[str], cwd: str, env: dict | None = None, timeout: int = 900) -> str:
    r = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=cwd, env={**os.environ, **steps.GIT_ENV, **(env or {})},
                       capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(f"git {args[0]} falhou: {r.stderr.strip()[-1500:]}")
    return r.stdout


def repo_do_commit(name: str, seed: dict) -> str:
    """O repositório local (bare) da instância, com a branch main no commit base e nada depois dele."""
    commit, url = seed.get("commit") or "", seed.get("git") or ""
    if not COMMIT.match(commit) or not url or url.startswith("-"):
        raise RuntimeError(f"instância do SWE-bench {name} sem repositório ou commit base válido")
    bare = f"{steps.DATA}/bench/{name}-{commit[:12]}.git"
    if os.path.isdir(bare):
        return bare
    os.makedirs(f"{steps.DATA}/bench", exist_ok=True)
    staging = f"{bare}.tmp-{os.getpid()}"
    shutil.rmtree(staging, ignore_errors=True)
    try:
        _git(["init", "-q", "--bare", "-b", "main", staging], steps.DATA)
        _git(["fetch", "-q", "--depth", "1", "--no-tags", url, commit], staging)
        _git(["update-ref", "refs/heads/main", commit], staging)
        _git(["symbolic-ref", "HEAD", "refs/heads/main"], staging)
        os.rename(staging, bare)
    except OSError:  # outra faixa criou ao mesmo tempo: vale a dela
        shutil.rmtree(staging, ignore_errors=True)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return bare


def diff(repo: str, base: str) -> str:
    """O diff de tudo o que o job deixou (commitado ou não, arquivos novos inclusive) contra o commit base, num índice à
    parte para não mexer no do job."""
    if not COMMIT.match(base or ""):
        raise RuntimeError("commit base da predição inválido")
    with tempfile.TemporaryDirectory() as tmp:
        env = {"GIT_INDEX_FILE": os.path.join(tmp, "index")}
        _git(["read-tree", base], repo, env)
        _git(["add", "-A", "--", ".", *FORA], repo, env)
        return _git(["diff", "--cached", "--no-color", "--no-ext-diff", base, "--", ".", *FORA], repo, env)


def predicao(repo: str, oraculo: dict, log: steps.Log) -> dict:
    patch = diff(repo, oraculo["base"])
    arquivos = re.findall(r"^diff --git a/(\S+) ", patch, re.M)
    log(f"== Predição do SWE-bench: {len(arquivos)} arquivo(s), {len(patch)} caracteres de diff contra {oraculo['base'][:10]}")
    return {"tipo": "predicao", "ok": bool(patch.strip()), "patch": patch, "arquivos": arquivos}


def gates(task: dict, repo: str, log: steps.Log) -> dict:
    """Os gates de uma instância: mudou alguma coisa e os .py mudados compilam (sem gravar __pycache__ na pasta)."""
    base = (task["repo"].get("swe") or {}).get("base") or ""
    gs: dict[str, dict] = {}
    log("== Gate SWE-bench 1: o job mudou o código")
    patch = diff(repo, base)
    mudados = [f for f in re.findall(r"^diff --git a/\S+ b/(\S+)$", patch, re.M) if os.path.isfile(os.path.join(repo, f))]
    gs["mudou"] = {"ok": bool(patch.strip()), "output": f"{len(mudados)} arquivo(s) mudado(s): {', '.join(mudados[:30])}" if patch.strip()
                   else "nenhuma mudança contra o commit base"}
    py = [f for f in mudados if f.endswith(".py")]
    if py:
        log(f"== Gate SWE-bench 2: os {len(py)} .py mudados compilam")
        compila = "import sys\nfor f in sys.argv[1:]:\n    compile(open(f, 'rb').read(), f, 'exec')"
        code, out = steps.run(["python3", "-c", compila, *py], repo, log, timeout=300)
        gs["sintaxe"] = {"ok": code == 0, "exitCode": code, **steps.saida_gate(repo, "sintaxe", out or "ok")}
    return steps.finish_gates(task, gs)
