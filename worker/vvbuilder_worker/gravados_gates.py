"""O que os gates gravam nos arquivos versionados do item volta ao que o agente deixou.

Os comandos dos gates (a build, a recomp, os testes) podem regravar arquivos que estão no repositório: um JSON gerado,
uma evidência com o sha do binário. Isso não é trabalho do item: entrava no diff do Revisor, que barrava por escopo
(o slus01436.json e o evidencias/recomp.json do job 314 do DW3, regravados pela recomp no operador arm64), e no PR.

Antes dos gates, foto() guarda a árvore como o agente deixou (num índice temporário: o índice do repositório, com um
merge aberto, não muda). Depois, desfazer() devolve cada arquivo que os gates mudaram, apagaram ou criaram fora do
.gitignore. O que o repositório quer que os gates gravem (uma spec que a build regera, por exemplo) vai em
`gates_gravam` no vvbuilder.json, com padrões no estilo do fnmatch (o * também cobre a barra).
"""

from __future__ import annotations

import fnmatch
import json
import os
import shutil
import subprocess
import tempfile
from typing import Callable

Log = Callable[[str], None]


def _git(repo: str, idx: str, *args: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "GIT_INDEX_FILE": idx}
    return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=repo, env=env, capture_output=True)


def _arvore(repo: str) -> str | None:
    real = os.path.join(repo, ".git", "index")
    with tempfile.TemporaryDirectory() as d:
        idx = os.path.join(d, "index")
        if os.path.exists(real):
            shutil.copyfile(real, idx)
        if _git(repo, idx, "add", "-A").returncode != 0:
            return None
        r = _git(repo, idx, "write-tree")
        return r.stdout.decode().strip() if r.returncode == 0 else None


def foto(repo: str) -> str | None:
    """A árvore de agora (o que o agente deixou), ou None se o git não deu."""
    return _arvore(repo) if os.path.isdir(os.path.join(repo, ".git")) else None


def manter(repo: str) -> list[str]:
    try:
        with open(os.path.join(repo, "vvbuilder.json"), encoding="utf-8") as f:
            v = json.load(f).get("gates_gravam") or []
    except (OSError, ValueError, AttributeError):
        return []
    return [p for p in v if isinstance(p, str) and p] if isinstance(v, list) else []


def desfazer(repo: str, antes: str | None, log: Log) -> list[str]:
    """Devolve à foto os arquivos que os gates mudaram (menos os de gates_gravam). Devolve os desfeitos."""
    if not antes:
        return []
    depois = _arvore(repo)
    if not depois or depois == antes:
        return []
    r = subprocess.run(["git", "diff-tree", "-r", "--no-renames", "--name-status", "-z", antes, depois], cwd=repo, capture_output=True)
    if r.returncode != 0:
        log(f"[gates] não deu para conferir o que os gates gravaram: {r.stderr.decode(errors='replace').strip()[-300:]}")
        return []
    partes = r.stdout.decode(errors="surrogateescape").split("\0")
    pares = list(zip(partes[0::2], partes[1::2]))
    padroes = manter(repo)
    feitos = []
    for status, path in pares:
        if not path or any(fnmatch.fnmatchcase(path, p) for p in padroes):
            continue
        full = os.path.join(repo, path)
        if status == "A":
            if os.path.lexists(full):
                os.remove(full)
        else:
            blob = subprocess.run(["git", "show", f"{antes}:{path}"], cwd=repo, capture_output=True)
            if blob.returncode != 0:
                continue
            if os.path.lexists(full) and not os.path.isfile(full):
                continue
            os.makedirs(os.path.dirname(full) or repo, exist_ok=True)
            with open(full, "wb") as f:
                f.write(blob.stdout)
        feitos.append(path)
    if feitos:
        mostra = ", ".join(feitos[:10]) + (f" e mais {len(feitos) - 10}" if len(feitos) > 10 else "")
        log(f"[gates] os gates gravaram em arquivos versionados; voltaram ao que o agente deixou: {mostra}"
            " (o que os gates devem gravar vai em gates_gravam no vvbuilder.json)")
    return feitos
