"""A rodada do Coder e do Fixer: o que o passo mudou na pasta do job, medido contra o começo do passo.

O começo é a árvore da pasta (o que está no disco, com os arquivos novos e sem os ignorados) quando o passo começa,
gravada em .git/vvbuilder/rodada-<passo>. No fim, o diff entre essa árvore e a de agora é a rodada: os arquivos que o
orquestrador confere na esteira nova fix_exige_diff (graph.fix_sem_ligacao), o patch e o diffstat do passo. Comparar
árvores, e não o índice, vale também quando:

- o passo foi pausado para atualizar o worker e volta na mesma máquina: o checkpoint da pausa (steps.checkpoint) põe
  tudo no índice e a volta via só o que mudou depois dela (job 420 do DW3, 04/11: o fix-1 mexeu em quatro arquivos antes
  da pausa, a volta só escreveu o resumo, o passo terminou "(nenhuma mudança nesta rodada)" e foi para o replan);
- o agente fez commit no meio do passo.

O passo que volta em outra máquina (a pasta refeita do checkpoint) não tem a árvore: os arquivos da parte de antes da
pausa vêm no passo (_rodada_pausada, que o worker manda ao pausar) e entram na lista.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from typing import Callable

Git = Callable[[list[str], str], str]
Log = Callable[[str], None]


def _caminho(task: dict, repo: str) -> str:
    return os.path.join(repo, ".git", "vvbuilder", f"rodada-{task.get('id') or task.get('key') or task['step']}")


def arvore(repo: str) -> str:
    """A árvore do que está na pasta, por um índice temporário (o índice do repositório não muda)."""
    with tempfile.TemporaryDirectory() as d:
        indice = os.path.join(d, "index")
        real = os.path.join(repo, ".git", "index")
        if os.path.exists(real):
            shutil.copyfile(real, indice)
        env = {**os.environ, "GIT_INDEX_FILE": indice}
        for args in (["add", "-A"], ["write-tree"]):
            r = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=repo, env=env, capture_output=True, text=True)
            if r.returncode != 0:
                raise RuntimeError(f"git {args[0]} falhou: {r.stderr.strip()[-800:]}")
        return r.stdout.strip()


def _existe(repo: str, obj: str) -> bool:
    return subprocess.run(["git", "cat-file", "-e", f"{obj}^{{tree}}"], cwd=repo, capture_output=True).returncode == 0


def comecar(task: dict, repo: str, log: Log) -> str:
    """O começo da rodada: o gravado, quando o passo volta de uma pausa nesta máquina; senão a pasta de agora."""
    p = _caminho(task, repo)
    try:
        with open(p) as f:
            gravado = f.read().strip()
    except OSError:
        gravado = ""
    if gravado and _existe(repo, gravado):
        log("[worker] o passo continua de antes: a rodada é medida contra o começo do passo, de antes da pausa")
        return gravado
    inicio = arvore(repo)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        f.write(inicio + "\n")
    return inicio


def _inicio(task: dict, repo: str) -> str | None:
    try:
        with open(_caminho(task, repo)) as f:
            gravado = f.read().strip()
    except OSError:
        return None
    return gravado if gravado and _existe(repo, gravado) else None


def arquivos(task: dict, repo: str, git: Git) -> list[str]:
    """Os arquivos que o passo mudou até agora (para a pausa mandar junto, se a volta for em outra máquina)."""
    inicio = _inicio(task, repo)
    feitos = [a for a in git(["diff", "--name-only", inicio, arvore(repo)], repo).splitlines() if a.strip()] if inicio else []
    return sorted(set(feitos) | set(task.get("_rodada_pausada") or []))


def medir(task: dict, repo: str, git: Git) -> tuple[str, str, list[str]]:
    """(patch, diffstat, arquivos) da rodada, do começo do passo até agora. Sem o começo gravado (não deveria acontecer:
    comecar roda no início do passo), o que mudou fora do índice, como antes."""
    inicio = _inicio(task, repo)
    if inicio:
        fim = arvore(repo)
        patch, stat = git(["diff", inicio, fim], repo), git(["diff", "--stat", inicio, fim], repo)
        nomes = [a for a in git(["diff", "--name-only", inicio, fim], repo).splitlines() if a.strip()]
    else:
        git(["add", "-N", "."], repo)
        patch, stat = git(["diff"], repo), git(["diff", "--stat"], repo)
        nomes = [a for a in git(["diff", "--name-only"], repo).splitlines() if a.strip()]
    antes = [a for a in task.get("_rodada_pausada") or [] if a not in nomes]
    if antes:
        # A parte de antes da pausa rodou em outra máquina: o patch dela não está aqui, mas os arquivos contam.
        stat = (stat.rstrip("\n") + "\n" if stat.strip() else "") + f" (antes da pausa, em outra máquina: {', '.join(antes[:50])})\n"
    return patch, stat, nomes + antes


def terminar(task: dict, repo: str) -> None:
    try:
        os.remove(_caminho(task, repo))
    except OSError:
        pass
