"""Os passos depois dos gates: a evidência e a entrega (com a principal juntada). O release, o deploy, a tag do app e a
documentação do VVCloud são da extensão (ext_vvcloud.py)."""

from __future__ import annotations

import os
import subprocess
from typing import Callable

from . import conflito_gerente, midia, screenshots, steps


# ---------------------------------------------------------------- evidências e entrega

def step_evidence(task: dict, log: steps.Log, upload: Callable[[str, str, str], None]) -> dict:
    repo = steps.workdir(task)
    project = steps.project_of(task)
    steps.git(["add", "-A"], repo)
    base = steps.base_do_item(task, repo)
    diff = steps.git(["diff", "--cached", base], repo)
    stat = steps.git(["diff", "--cached", "--stat", base], repo)
    upload("diff.patch", "diff", diff[:400_000])
    docs = os.path.join(repo, "..", "api.md")
    code, _ = steps.run(["node", steps.CLI, "docs", "--workspace", steps.workspace_rel(task, repo), "--out", docs], repo, log, timeout=300)
    if code == 0 and os.path.exists(docs):
        upload("api.md", "docs", open(docs, encoding="utf-8").read()[:400_000])
    changed = [l.split("|")[0].strip() for l in stat.splitlines() if "|" in l]
    lines = sum(int(l.split("|")[1].split()[0]) for l in stat.splitlines() if "|" in l and l.split("|")[1].split()[:1] and l.split("|")[1].split()[0].isdigit())
    ws_rel = steps.workspace_rel(task, repo)
    contract_changed = any(steps.no_workspace(c, ws_rel) for c in changed)
    # GIF e vídeo do que o agente gravou (midia.py): vão para as evidências do job no painel, nunca para o repositório.
    media = midia.coletar(repo, log, upload)
    steps.audit(task, "evidence.done", files=len(changed), lines=lines, contractChanged=contract_changed, midia=len((media or {}).get("arquivos", [])))
    return {"files": changed, "lines": lines, "contractChanged": contract_changed, "docs": code == 0, **({"midia": media} if media else {})}


def juntar_principal_no_deliver(task: dict, repo: str, log: steps.Log) -> dict:
    """O PR do item não juntou (orchestrator/app/graph.juntar_item). Se a principal só mudou nos arquivos do gerente ou
    nos de acréscimo desde a branch, junta a principal aqui (os do gerente com a versão da principal, os de acréscimo
    com os dois lados) e envia, sem agente e sem gates: o que os gates testaram não mudou. Com task["com_gates"], a
    principal que mudou código também entra, desde que o conflito que sobrar seja só nesses arquivos: o merge fica
    commitado aqui, sem push ({"juntado": sha}), e o orquestrador roda os gates sobre ele e pede o envio
    (task["enviar_juntado"]). Senão, nada muda."""
    job, cfg = task["job"], task["repo"]
    principal = cfg["default_branch"]
    if sha := task.get("enviar_juntado"):
        return steps.enviar_juntado(task, repo, str(sha), log)
    steps.git(["fetch", "-q", "origin", f"+refs/heads/{principal}:refs/remotes/origin/{principal}"], repo, cfg)
    alvo = f"origin/{principal}"
    base = subprocess.run(["git", "merge-base", "HEAD", alvo], cwd=repo, capture_output=True, text=True).stdout.strip()
    if not base:
        return {"atualizado": False, "motivo": "sem ponto comum com a principal"}
    mudou = [a for a in steps.git(["diff", "--name-only", base, alvo], repo).splitlines() if a.strip()]
    uniao = conflito_gerente.padroes_uniao(repo, (alvo,))
    fora = [a for a in mudou if not conflito_gerente.do_gerente(a, task.get("arquivos_do_gerente")) and not conflito_gerente.em_uniao(a, uniao)]
    if fora and not task.get("com_gates"):
        return {"atualizado": False, "motivo": f"a principal mudou {len(fora)} arquivo(s) fora do gerente e dos de acréscimo ({', '.join(fora[:5])})"}
    subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "merge", "--no-ff", "--no-commit", alvo], cwd=repo, capture_output=True,
                   env={**os.environ, **steps.GIT_ENV})
    conflito_gerente.resolver(repo, steps.conflict_markers(repo), task.get("arquivos_do_gerente"), log)
    conflito_gerente.unir(repo, steps.conflict_markers(repo), uniao, log)
    if sobra := steps.conflict_markers(repo):
        subprocess.run(["git", "merge", "--abort"], cwd=repo, capture_output=True)
        return {"atualizado": False, "motivo": f"conflito que sobra em {', '.join(sobra[:5])}"}
    steps.git(["add", "-A"], repo)
    como = "com código da principal; os gates rodam antes do envio" if fora else "só arquivos do gerente e de acréscimo, sem agente"
    steps.git(["commit", "-q", "-m", f"Junta {principal} na branch do item ({', '.join(mudou[:5])})\n\nVVBuilder job #{job['id']}: {como}."], repo)
    sha = steps.git(["rev-parse", "HEAD"], repo).strip()
    if fora:
        log(f"[deliver] {principal} juntada na pasta do item @ {sha[:10]}, sem agente; a principal mudou código "
            f"({', '.join(fora[:5])}): os gates rodam antes do envio")
        return {"atualizado": False, "juntado": sha, "arquivos": mudou[:50], "codigo": fora[:50]}
    if task.get("required_checks"):
        from .verification import before_push
        before_push(task, repo, sha, log)
    steps.git(["push", "-q", "origin", f"{sha}:refs/heads/{steps.branch(job)}"], repo, cfg)
    log(f"[deliver] {steps.branch(job)} atualizada com a {principal} @ {sha[:10]} (só {', '.join(mudou[:5])}), sem agente")
    steps.audit(task, "delivered.atualizado", branch=steps.branch(job), commit=sha, arquivos=mudou[:50])
    return {"atualizado": True, "commit": sha, "arquivos": mudou[:50]}


def enviar_juntado(task: dict, repo: str, sha: str, log: steps.Log) -> dict:
    """Envia o merge com a principal que os gates aprovaram, se a pasta ainda está nele (outra máquina refaz a pasta do
    checkpoint, sem esse commit)."""
    job, cfg = task["job"], task["repo"]
    if steps.git(["rev-parse", "HEAD"], repo).strip() != sha:
        return {"atualizado": False, "motivo": f"a pasta do job não está mais no merge {sha[:10]} (o job mudou de máquina?)"}
    if task.get("required_checks"):
        from .verification import before_push
        before_push(task, repo, sha, log)
    steps.git(["push", "-q", "origin", f"{sha}:refs/heads/{steps.branch(job)}"], repo, cfg)
    log(f"[deliver] {steps.branch(job)} atualizada com a principal @ {sha[:10]} depois dos gates, sem agente")
    steps.audit(task, "delivered.atualizado", branch=steps.branch(job), commit=sha, gates=True)
    return {"atualizado": True, "commit": sha}


def step_deliver(task: dict, log: steps.Log, upload: Callable[[str, str, str], None]) -> dict:
    job, cfg = task["job"], task["repo"]
    repo = steps.workdir(task)
    if task.get("juntar_principal"):
        return steps.juntar_principal_no_deliver(task, repo, log)
    steps.git(["add", "-A"], repo)
    # A mídia das evidências (midia.py) nunca entra no commit, mesmo que alguém a tenha versionado antes.
    steps.git(["rm", "-r", "-q", "--cached", "--ignore-unmatch", "--", midia.PASTA], repo)
    # Merge de conflito (merge_from) resolvido ficando com o lado da develop deixa a árvore igual ao HEAD:
    # sem o MERGE_HEAD na conta, o merge nunca seria gravado e o PR sairia sem commits.
    merging = os.path.exists(os.path.join(repo, ".git", "MERGE_HEAD"))
    if merging or steps.git(["status", "--porcelain"], repo).strip():
        steps.git(["commit", "-q", "-m", f"{job['title']}\n\nVVBuilder job #{job['id']} (agente: {job['agent']}).\nAprovado por: {task.get('approvedBy') or 'automático'}"], repo)
    sha = steps.git(["rev-parse", "HEAD"], repo).strip()
    if task.get("required_checks"):
        from .verification import before_push
        before_push(task, repo, sha, log)
    steps.git(["push", "-q", "origin", f"{sha}:refs/heads/{steps.branch(job)}"], repo, cfg)
    log(f"[deliver] {steps.branch(job)} @ {sha[:10]} enviado para {cfg.get('full_name') or cfg['name']}")
    out: dict = {"branch": steps.branch(job), "commit": sha}
    if control := task.get("security_control"):
        from .security_review import recheck
        out["security"] = recheck(repo, sha, control)
        log(f"[security] {control} @ {sha[:10]} · {out['security']['status']}")
    # As capturas da rodada que passou vão para a branch de evidências; falhar aqui não desfaz a entrega.
    try:
        published = screenshots.publish(repo, job["id"], steps.git, cfg, steps.GIT_ENV, log)
        if published:
            out["screenshots"] = published
    except RuntimeError as e:
        log(f"[evidências] as capturas não foram publicadas: {e}")
        out["screenshotsError"] = str(e)[-500:]
    steps.audit(task, "delivered", branch=steps.branch(job), commit=sha, approvedBy=task.get("approvedBy"), screenshots=len((out.get("screenshots") or {}).get("files", [])))
    return out


def checkout_commit(task: dict, sha: str) -> str:
    """Pasta do job com o repositório exatamente naquele commit (deploy por branch)."""
    repo = steps.workdir(task)
    steps.git(["fetch", "-q", "origin", sha], repo, task["repo"])
    steps.git(["checkout", "-q", "--detach", sha], repo)
    return repo
