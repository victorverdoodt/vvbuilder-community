"""O trem de merge (orchestrator/app/trem.py) no worker.

Com o trem ligado no projeto, o PR aprovado de um item não entra sozinho: ele espera na fila e entra num lote. Aqui ficam
as duas partes do worker:

    gates do item   os grupos `"lote": true` do vvbuilder.json não rodam (adiar_lote); o resultado diz quais ficaram
                    para o lote, e a suíte do item vai grupo a grupo.
    integração      o job do trem pede `integrar`: a pasta parte da principal (ou da base que o trem fixou), junta os PRs
                    na ordem com `git merge --no-ff` e roda os gates inteiros, com os grupos de lote. O PR que não junta
                    sai do lote (conflitados) e os outros seguem; o que a integração fez vai no resultado dos gates.

Os PRs vêm por `refs/pull/<n>/head`, com o token do passo (só GitHub). A integração é refeita quando o pedido muda (a
busca do PR que quebrou pede prefixos do lote) e não é refeita quando é o mesmo pedido (o passo seguinte do job).
"""

from __future__ import annotations

import json
import os
import subprocess
from typing import Any, Callable

MARCA = os.path.join(".git", "vvbuilder-integrar.json")


def adiar_lote(spec: Any, task: dict, log: Callable[[str], None]) -> list[str]:
    """Nos gates de um item com o trem ligado (task["trem"]), tira os grupos de lote; devolve os nomes tirados."""
    if not task.get("trem"):
        return []
    adiados = [g["nome"] for g in spec.grupos if g.get("lote")]
    if adiados:
        spec.grupos = [g for g in spec.grupos if not g.get("lote")]
        spec.adiados = adiados
        log(f"[gates] trem de merge: {', '.join(adiados)} fica(m) para o lote (rodam uma vez na integração dos PRs)")
    return adiados


def pedido(task: dict) -> dict | None:
    """{"prs": [n, ...], "base": sha ou None} do job do trem, ou None."""
    p = task.get("integrar")
    if not isinstance(p, dict) or not isinstance(p.get("prs"), list):
        return None
    prs = [int(n) for n in p["prs"] if isinstance(n, int) and not isinstance(n, bool) and n > 0]
    base = p.get("base") if isinstance(p.get("base"), str) and p.get("base") else None
    return {"prs": prs, "base": base}


def lida(repo: str) -> dict | None:
    try:
        with open(os.path.join(repo, MARCA)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def so_com_o_lote(repo: str, base: str) -> bool:
    """O PR em FETCH_HEAD junta limpo na base sozinho (git merge-tree, sem mexer na pasta). Git sem merge-tree --write-tree
    (antes do 2.38) ou erro: False, e o conflito segue como antes."""
    r = subprocess.run(["git", "merge-tree", "--write-tree", "--no-messages", base, "FETCH_HEAD"], cwd=repo,
                       capture_output=True, text=True)
    return r.returncode == 0


def integrar(repo: str, task: dict, git: Callable[..., str], ramo: str, env: dict[str, str], log: Callable[[str], None]) -> dict | None:
    """Monta na pasta a principal (ou a base) com os PRs do pedido, na ordem. git(args, cwd, auth) é o do steps.py."""
    p = pedido(task)
    if p is None:
        return None
    feito = lida(repo)
    if feito and feito.get("prs") == p["prs"] and (not p["base"] or feito.get("base") == p["base"]):
        return feito
    cfg = task["repo"]
    principal = cfg["default_branch"]
    subprocess.run(["git", "merge", "--abort"], cwd=repo, capture_output=True)
    git(["fetch", "-q", "origin", principal], repo, cfg)
    alvo = p["base"] or git(["rev-parse", "FETCH_HEAD"], repo).strip()
    git(["checkout", "-q", "-f", "-B", ramo, alvo], repo)
    git(["clean", "-fdq"], repo)  # sem -x: a build e as dependências ignoradas ficam
    incluidos: list[int] = []
    conflitados: list[dict] = []
    for n in p["prs"]:
        try:
            git(["fetch", "-q", "origin", f"refs/pull/{n}/head"], repo, cfg)
        except RuntimeError as e:
            conflitados.append({"pr": n, "arquivos": [], "motivo": f"o PR não foi buscado: {str(e)[-300:]}"})
            log(f"[trem] PR #{n}: não buscado ({str(e)[-200:]})")
            continue
        r = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "merge", "--no-ff", "--no-edit", "-m", f"trem de merge: PR #{n}",
                            "FETCH_HEAD"], cwd=repo, env={**os.environ, **env}, capture_output=True, text=True)
        if r.returncode == 0:
            incluidos.append(n)
            log(f"[trem] PR #{n} juntado na integração")
            continue
        u = subprocess.run(["git", "diff", "--name-only", "--diff-filter=U"], cwd=repo, capture_output=True, text=True)
        arquivos = [a for a in u.stdout.splitlines() if a.strip()][:50]
        subprocess.run(["git", "merge", "--abort"], cwd=repo, capture_output=True)
        if incluidos and so_com_o_lote(repo, alvo):
            # Junta limpo na base: o conflito é com um PR antes no lote, que pode nem entrar (DW3, 07/11, trem 457: o
            # #95 conflitou com o #93, o #93 foi culpado por um teste instável, e o #95 virou um job de conflito à toa).
            conflitados.append({"pr": n, "arquivos": arquivos, "com_lote": True,
                                "motivo": "conflita só com um PR antes no lote; junta limpo na principal"})
            log(f"[trem] PR #{n} conflitou só com um PR antes no lote ({', '.join(arquivos[:10])}): espera o próximo lote")
            continue
        conflitados.append({"pr": n, "arquivos": arquivos, "motivo": "conflito com a principal ou com um PR antes no lote"})
        log(f"[trem] PR #{n} conflitou ({', '.join(arquivos[:10]) or 'sem arquivo listado'}): sai do lote")
    feito = {"prs": p["prs"], "base": alvo, "incluidos": incluidos, "conflitados": conflitados,
             "head": git(["rev-parse", "HEAD"], repo).strip()}
    with open(os.path.join(repo, MARCA), "w") as f:
        json.dump(feito, f)
    return feito
