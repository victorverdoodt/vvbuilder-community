"""Repositório que vem do VVPost (kind "vvpost"; orquestrador repo_vvpost.py): o workspace aberto no VVPost manda o
histórico em bundles do Git, e o worker aplica cada um, na ordem, no repositório bare local /data/repos/<nome>.git antes
do passo (como um repositório "local"). Na entrega, a branch do job volta ao orquestrador num bundle, que a página do
plugin traz para o workspace. Antes dela, a cada gates, vai a prévia (o que o job fez até ali), para a pessoa ler o diff
no painel Git do VVPost antes de aprovar. Nada aqui usa token do GitHub: o push é de quem usa o VVPost.
"""

from __future__ import annotations

import fcntl
import os
import subprocess
import tempfile
import time
import urllib.parse
from typing import Callable

from . import midia, steps

# O último bundle aplicado fica dentro do bare: a próxima vez pede só os que vieram depois.
MARCA = "vvpost-bundle"
SEM_MANUTENCAO = (("gc.auto", "0"), ("maintenance.auto", "false"), ("receive.autogc", "false"))
# O primeiro envio do repositório: o VVPost manda os commits logo depois de pedir (o plugin devolve o sync junto da
# conversa ou da execução), e o turno da conversa começava antes e falhava com "ainda não mandou". Espera até isto.
ESPERA_PRIMEIRO_S = 90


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
        # Sem manutenção automática no bare: o clone dos jobs copia os packs dele, e o repack em segundo plano (gc ou o
        # maintenance que o fetch dispara) apagava um pack no meio da cópia. O bare é pequeno e de vida curta.
        for chave, valor in SEM_MANUTENCAO:
            steps.git(["config", chave, valor], caminho)
        feito = _aplicado(caminho)
        novos = (api("GET", f"/repos/{cfg['name']}/bundles?after={feito}") or {}).get("bundles") or []
        fim = time.monotonic() + ESPERA_PRIMEIRO_S
        if not novos and not feito:
            log(f"[vvpost] {cfg['name']}: esperando o VVPost mandar o repositório (até {ESPERA_PRIMEIRO_S} s)")
        while not novos and not feito and time.monotonic() < fim:
            time.sleep(2)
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
                refs = steps.git(["bundle", "list-heads", f.name, ref], caminho).strip()
                if refs != f"{item['head']} {ref}":
                    raise RuntimeError(f"o bundle {item['id']} não corresponde ao commit anunciado pelo VVPost")
                steps.git(["fetch", "-q", "--no-tags", "--force", "--no-auto-maintenance", f.name, f"+{ref}:{ref}"], caminho)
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


# A ref da prévia na pasta do job: existe só enquanto o bundle é montado, nunca vira branch nem entra no push.
PREVIA = "refs/vvbuilder/previa"


def _git(args: list[str], cwd: str, env: dict | None = None) -> str:
    r = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=cwd, capture_output=True, text=True,
                       env={**os.environ, **steps.GIT_ENV, **(env or {})})
    if r.returncode != 0:
        raise RuntimeError(f"git {args[0]} falhou: {r.stderr.strip()[-500:]}")
    return r.stdout


def previa(task: dict, api_bytes: Callable, log: Callable[[str], None]) -> dict | None:
    """Depois dos gates: o que o job fez até ali (commits e a árvore de trabalho, como o deliver commitaria) vira um
    commit sobre o HEAD num index à parte, sem mexer na pasta, no index nem na branch do job, e vai ao orquestrador num
    bundle só com o que o workspace do VVPost não tem. O VVPost mostra o diff no painel Git antes da aprovação."""
    cfg = task.get("repo") or {}
    if not e_vvpost(cfg) or task.get("_pasta") or (task.get("conversa") and task.get("step") != "conversa"):
        # A verificação da conversa (orquestrador conversa_verificar.py) não é aprovação: sem prévia no painel Git.
        return None
    job_id = task["job"]["id"]
    repo = f"{steps.DATA}/work/job-{job_id}/repo"
    if not os.path.isdir(os.path.join(repo, ".git")):
        return None
    base = cfg.get("default_branch") or "main"
    with tempfile.TemporaryDirectory() as pasta:
        indice = {"GIT_INDEX_FILE": os.path.join(pasta, "index")}
        _git(["read-tree", "HEAD"], repo, indice)
        _git(["add", "-A"], repo, indice)
        # A mídia das evidências nunca entra (como no deliver).
        _git(["rm", "-r", "-q", "--cached", "--ignore-unmatch", "--", midia.PASTA], repo, indice)
        if task.get("step") == "conversa":
            _git(["rm", "-r", "-q", "--cached", "--ignore-unmatch", "--", ".vvbuilder-anexos"], repo, indice)
        arvore = _git(["write-tree"], repo, indice).strip()
        pai = _git(["rev-parse", "HEAD"], repo).strip()
        head = _git(["commit-tree", arvore, "-p", pai, "-m", f"Prévia do job #{job_id} (antes da aprovação)"], repo).strip()
        _git(["update-ref", PREVIA, head], repo)
        arquivo = os.path.join(pasta, "previa.bundle")
        try:
            try:
                _git(["bundle", "create", "-q", arquivo, PREVIA, f"^refs/remotes/origin/{base}"], repo)
            except RuntimeError:
                _git(["bundle", "create", "-q", arquivo, PREVIA], repo)  # sem a principal do origin aqui: vai inteiro
        finally:
            _git(["update-ref", "-d", PREVIA], repo)
        with open(arquivo, "rb") as f:
            dados = f.read()
    api_bytes("PUT", f"/jobs/{job_id}/vvpost/previa?{urllib.parse.urlencode({'head': head, 'base': base})}", dados)
    log(f"[vvpost] prévia {head[:10]} pronta para a revisão no VVPost ({len(dados)} bytes)")
    return {"head": head, "base": base, "bytes": len(dados)}
