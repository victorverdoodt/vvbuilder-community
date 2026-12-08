"""Conflito só nos arquivos do gerente, resolvido sem agente.

Numa resolução de conflito de item de projeto (so_conflito), o conflito quase sempre vem do que o gerente gravou na
principal enquanto o item rodava: o backlog, o AGENTS.md, as notas, os ADRs. Esses arquivos ficam com a versão da
principal (o lado do merge, MERGE_HEAD), sem Coder; o resto que conflitou continua com o agente. Se nada sobrar, o job
segue só com os gates (o Coder e o Revisor não rodam).

Os padrões vêm do orquestrador (task["arquivos_do_gerente"], VVBUILDER_ARQUIVOS_DO_GERENTE), no estilo do fnmatch, em
que * também cobre a barra.

Os arquivos de catálogo ou de acréscimo (um índice de evidências, um changelog, um .jsonl) em que os dois lados só
acrescentam linhas ficam com a união dos dois (git merge-file --union), também sem agente: os padrões de UNIAO e os de
"conflitos.uniao" no vvbuilder.json da principal. O Revisor não relê esses arquivos (steps.step_critique).
"""

from __future__ import annotations

import fnmatch
import json
import os
import subprocess
import tempfile

PADRAO = ["projeto/backlog.json", "backlog.json", "AGENTS.md", "*/AGENTS.md", "NOTAS-GERENTE.md", "*/NOTAS-GERENTE.md",
          "docs/adr/*", "*/docs/adr/*"]


UNIAO = ["*.jsonl", "CHANGELOG.md", "*/CHANGELOG.md"]


def padroes_uniao(repo: str, refs: tuple[str, ...] = ("MERGE_HEAD", "HEAD")) -> list[str]:
    """UNIAO e os de "conflitos.uniao" do vvbuilder.json da principal (o lado do merge), ou do item."""
    for ref in refs:
        r = subprocess.run(["git", "show", f"{ref}:vvbuilder.json"], cwd=repo, capture_output=True, text=True)
        if r.returncode != 0:
            continue
        try:
            extra = (json.loads(r.stdout).get("conflitos") or {}).get("uniao") or []
        except (ValueError, AttributeError):
            extra = []
        return UNIAO + [p for p in extra if isinstance(p, str) and p.strip()]
    return list(UNIAO)


def em_uniao(path: str, padroes: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(path, p) for p in padroes)


def _estagio(repo: str, n: int, path: str) -> bytes | None:
    r = subprocess.run(["git", "show", f":{n}:{path}"], cwd=repo, capture_output=True)
    return r.stdout if r.returncode == 0 else None


def unir(repo: str, em_conflito: list[str], padroes: list[str], log) -> list[str]:
    """Os arquivos de acréscimo em conflito ficam com as linhas dos dois lados (a do item primeiro) e entram no índice.
    Apagado de um lado ou binário, fica para o agente. Devolve os resolvidos."""
    if subprocess.run(["git", "rev-parse", "-q", "--verify", "MERGE_HEAD"], cwd=repo, capture_output=True).returncode != 0:
        return []
    feitos = []
    for path in em_conflito:
        if not em_uniao(path, padroes):
            continue
        nosso, deles = _estagio(repo, 2, path), _estagio(repo, 3, path)
        if nosso is None or deles is None or b"\0" in nosso or b"\0" in deles:
            continue
        base = _estagio(repo, 1, path) or b""
        with tempfile.TemporaryDirectory() as d:
            arquivos = []
            for nome, dado in (("nosso", nosso), ("base", base), ("deles", deles)):
                arquivos.append(os.path.join(d, nome))
                with open(arquivos[-1], "wb") as f:
                    f.write(dado)
            r = subprocess.run(["git", "merge-file", "--union", "-p", *arquivos], capture_output=True)
        if r.returncode < 0 or not r.stdout and (nosso or deles):
            continue
        with open(os.path.join(repo, path), "wb") as f:
            f.write(r.stdout)
        subprocess.run(["git", "add", "--", path], cwd=repo, capture_output=True)
        feitos.append(path)
    if feitos:
        log(f"[worker] conflito em arquivo de acréscimo: ficaram as linhas dos dois lados em {', '.join(feitos)}")
    return feitos


def do_gerente(path: str, padroes: list[str] | None) -> bool:
    return any(fnmatch.fnmatchcase(path, p) for p in (padroes if padroes is not None else PADRAO))


def resolver(repo: str, em_conflito: list[str], padroes: list[str] | None, log) -> list[str]:
    """Os arquivos do gerente em conflito voltam à versão da principal (MERGE_HEAD; apagado lá, apagado aqui) e entram no
    índice. Devolve os resolvidos; sem merge aberto, nada."""
    if subprocess.run(["git", "rev-parse", "-q", "--verify", "MERGE_HEAD"], cwd=repo, capture_output=True).returncode != 0:
        return []
    feitos = []
    for path in em_conflito:
        if not do_gerente(path, padroes):
            continue
        r = subprocess.run(["git", "show", f"MERGE_HEAD:{path}"], cwd=repo, capture_output=True)
        full = os.path.join(repo, path)
        if r.returncode == 0:
            os.makedirs(os.path.dirname(full) or repo, exist_ok=True)
            with open(full, "wb") as f:
                f.write(r.stdout)
            subprocess.run(["git", "add", "--", path], cwd=repo, capture_output=True)
        else:
            subprocess.run(["git", "rm", "-q", "-f", "--ignore-unmatch", "--", path], cwd=repo, capture_output=True)
        feitos.append(path)
    if feitos:
        log(f"[worker] conflito em arquivo do gerente: ficou a versão da principal em {', '.join(feitos)}")
    return feitos
