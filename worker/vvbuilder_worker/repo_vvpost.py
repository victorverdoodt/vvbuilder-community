"""Repositório que vem do VVPost (kind "vvpost"; orquestrador repo_vvpost.py): o workspace aberto no VVPost manda o
histórico em bundles do Git, e o worker aplica cada um, na ordem, no repositório bare local /data/repos/<nome>.git antes
do passo (como um repositório "local"). Na entrega, a branch do job volta ao orquestrador num bundle, que a página do
plugin traz para o workspace. Nada aqui usa token do GitHub: o push é de quem usa o VVPost.
"""

from __future__ import annotations

import fcntl
import os
import tempfile
import urllib.parse
from typing import Callable

from . import steps

# O último bundle aplicado fica dentro do bare: a próxima vez pede só os que vieram depois.
MARCA = "vvpost-bundle"


def e_vvpost(cfg: dict | None) -> bool:
    return bool(cfg) and cfg.get("kind") == "vvpost"


def bare(cfg: dict) -> str:
    return f"{steps.DATA}/repos/{cfg['name']}.git"


def _aplicado(caminho: str) -> int:
    try:
        with open(os.path.join(caminho, MARCA), encoding="utf-8") as f:
            return int(f.read().strip() or 0)
    except (OSError, ValueError):
        return 0


def sincronizar(task: dict, api: Callable, api_bytes: Callable, log: Callable[[str], None]) -> int:
    """Aplica no bare os bundles que o VVPost mandou desde a última vez. Devolve quantos aplicou."""
    cfg = task.get("repo") or {}
    if not e_vvpost(cfg):
        return 0
    caminho = bare(cfg)
    os.makedirs(os.path.dirname(caminho), exist_ok=True)
    with open(f"{caminho}.lock", "w") as trava:
        fcntl.flock(trava, fcntl.LOCK_EX)  # dois passos do mesmo repositório na máquina não aplicam juntos
        if not os.path.isdir(caminho):
            steps.git(["init", "-q", "--bare", "-b", cfg.get("default_branch") or "main", caminho], os.path.dirname(caminho))
        feito = _aplicado(caminho)
        novos = (api("GET", f"/repos/{cfg['name']}/bundles?after={feito}") or {}).get("bundles") or []
        if not novos and not feito:
            raise RuntimeError(f"o VVPost ainda não mandou o repositório {cfg['name']}: abra a página do VVBuilder no VVPost, "
                               "com o workspace do repositório aberto, e use Enviar o repositório")
        for item in novos:
            dados = api_bytes("GET", f"/repos/{cfg['name']}/bundles/{item['id']}")
            if dados is None:
                raise RuntimeError(f"o bundle {item['id']} de {cfg['name']} sumiu do orquestrador")
            with tempfile.NamedTemporaryFile(suffix=".bundle", dir=os.path.dirname(caminho)) as f:
                f.write(dados)
                f.flush()
                ref = f"refs/heads/{item['ref']}"
                steps.git(["fetch", "-q", "--no-tags", "--force", f.name, f"+{ref}:{ref}"], caminho)
            with open(os.path.join(caminho, MARCA), "w", encoding="utf-8") as m:
                m.write(str(item["id"]))
            log(f"[vvpost] {cfg['name']}: {item['ref']} @ {item['head'][:10]} do VVPost aplicado")
        return len(novos)


def entregar(task: dict, result: dict, api_bytes: Callable, log: Callable[[str], None]) -> dict:
    """Depois do deliver (o branch do job já está no bare): o branch vai ao orquestrador num bundle, para a página do
    VVPost trazer para o workspace. Só o que o job fez: os commits da principal o workspace já tem."""
    cfg = task.get("repo") or {}
    if not e_vvpost(cfg) or not isinstance(result, dict) or not result.get("branch"):
        return result
    caminho, branch = bare(cfg), result["branch"]
    base = cfg.get("default_branch") or "main"
    head = steps.git(["rev-parse", f"refs/heads/{branch}"], caminho).strip()
    with tempfile.TemporaryDirectory(dir=os.path.dirname(caminho)) as pasta:
        arquivo = os.path.join(pasta, "job.bundle")
        try:
            steps.git(["bundle", "create", "-q", arquivo, f"refs/heads/{branch}", f"^refs/heads/{base}"], caminho)
        except RuntimeError:
            # O branch sem nada além da principal (o git recusa bundle vazio): vai inteiro.
            steps.git(["bundle", "create", "-q", arquivo, f"refs/heads/{branch}"], caminho)
        with open(arquivo, "rb") as f:
            dados = f.read()
    api_bytes("PUT", f"/jobs/{task['job']['id']}/vvpost?{urllib.parse.urlencode({'branch': branch, 'head': head})}", dados)
    log(f"[vvpost] {branch} @ {head[:10]} pronto para o VVPost trazer ({len(dados)} bytes)")
    return {**result, "vvpost": {"branch": branch, "head": head, "bytes": len(dados)}}
