"""Deploy pelo GitHub Actions do próprio repositório: a esteira do cliente sem VVCloud.

Roadmap, "Esteira para cliente sem VVCloud". A etapa staging da esteira com `github_actions: deploy.yml` grava em
repos.deploy_actions {workflow, staging, production, environment} (esteira_arquivo.campos). O líder (replicas.leader_loop)
olha as duas branches de TICK_S em TICK_S:

    commit novo na staging     vira um job (agente github_actions, ticket kind deploy_actions) que dispara o workflow
                               (workflow_dispatch na branch, inputs ambiente=staging e sha) e acompanha a execução
    staging de pé              a staging vai para a produção por um PR juntado (method merge); conflito vira o job que
                               junta a produção na staging (conflicts.open_job), como na promoção do VVCloud
    commit novo na produção    outro job dispara o mesmo workflow com ambiente=production. O job do workflow declara o
                               environment do GitHub; enquanto os revisores obrigatórios dele não aprovam, a execução
                               fica em waiting e o job do VVBuilder em awaiting_production, com o link da execução
    fim                        sucesso: released; revisão recusada no environment: release_rejected; o resto:
                               release_failed (o Retomar do painel dispara de novo o mesmo sha, refazer())

A primeira ponta vista de cada branch só marca o ponto de partida: ligar a esteira não faz deploy do que já estava lá.
O workflow recebe o sha e deve fazer o checkout dele (a branch pode ter andado entre o commit e o disparo).

O GitHub App precisa da permissão Actions (escrita) para disparar workflows (github.PERMISSIONS). Instalação antiga, sem
ela, responde 403: o job falha dizendo para aceitar a permissão nova na instalação.

Os jobs ficam em running enquanto o workflow roda: o líder renova jobs.driver a cada volta, para a adoção
(conducao.adopt) e o vigia de job parado (alerta_parado) saberem que alguém os conduz.
"""

from __future__ import annotations

import time
import urllib.parse
from datetime import datetime, timedelta, timezone

from . import db, extensoes, github, replicas

TICK_S = 20             # menor que replicas.LEASE_S: a volta é também o sinal de condução dos jobs
CABECAS_S = 60          # de quanto em quanto tempo as pontas das branches são lidas
KIND = "deploy_actions"
AGENTE = "github_actions"
AMBIENTES = ("staging", "production")
PROCURA_MIN = 10        # sem o id da execução na resposta do disparo, por quanto tempo ela é procurada na lista

SCHEMA = """
CREATE TABLE IF NOT EXISTS deploys_actions (
  repo_id int NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
  env text NOT NULL,
  sha text NOT NULL,
  branch text NOT NULL,
  job_id int REFERENCES jobs(id) ON DELETE SET NULL,
  run_id bigint,
  disparado_em timestamptz,
  em timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (repo_id, env, sha)
);
CREATE INDEX IF NOT EXISTS deploys_actions_job ON deploys_actions (job_id);
"""

_cabecas_em = 0.0


def init() -> None:
    db.script(SCHEMA)
    if refazer not in extensoes.refazer:
        extensoes.refazer.append(refazer)
    replicas.leader_loop("deploy_actions", tick, TICK_S)


def tick() -> None:
    global _cabecas_em
    if time.monotonic() - _cabecas_em >= CABECAS_S:
        _cabecas_em = time.monotonic()
        for r in repos():
            try:
                vigiar(r)
            except Exception as e:  # um repositório com problema não para os outros
                db.log("deploy_actions", f"{r['full_name']}: {e}", "error")
    for row in em_andamento():
        try:
            acompanhar(row)
        except github.GitHubError as e:
            db.log("deploy_actions", f"job #{row['job_id']}: {e}", "error")


def repos() -> list[dict]:
    return db.q("""SELECT * FROM repos WHERE deploy_actions IS NOT NULL AND kind = 'github' AND connection_id IS NOT NULL
                   ORDER BY id""")


def _token(r: dict) -> str:
    return github.installation_token(r["connection_id"], r["full_name"])


def cabeca(r: dict, branch: str) -> str:
    ref = github.call("GET", f"/repos/{r['full_name']}/git/ref/heads/{urllib.parse.quote(branch)}", _token(r))
    return ref["object"]["sha"]


def vigiar(r: dict) -> None:
    """Commit novo em cada branch vira um job; a primeira ponta vista só marca o começo."""
    cfg = r["deploy_actions"] or {}
    for env in AMBIENTES:
        branch = cfg.get(env)
        if not branch:
            continue
        sha = cabeca(r, branch)
        if db.one("SELECT 1 FROM deploys_actions WHERE repo_id = %s AND env = %s AND sha = %s", r["id"], env, sha):
            continue
        if db.one("SELECT 1 FROM deploys_actions WHERE repo_id = %s AND env = %s LIMIT 1", r["id"], env) is None:
            db.q("INSERT INTO deploys_actions (repo_id, env, sha, branch) VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                 r["id"], env, sha, branch)
            db.log("deploy_actions", f"{r['full_name']}: {branch} ({sha[:7]}) ligada ao deploy pelo GitHub Actions; "
                                     "o próximo commit dispara o workflow")
            continue
        iniciar(r, env, branch, sha)


def iniciar(r: dict, env: str, branch: str, sha: str) -> int | None:
    cfg = r["deploy_actions"]
    onde = "staging" if env == "staging" else f"produção (environment {cfg.get('environment') or 'production'})"
    job = db.one("""INSERT INTO jobs (title, issue, repo, agent, max_fixes, require_approval, status, current_step, ticket)
                    VALUES (%s, %s, %s, %s, 0, false, 'running', 'deploy', %s) RETURNING id""",
                 f"Deploy de {branch} ({sha[:7]}) em {onde} pelo GitHub Actions",
                 f"Commit {sha} na {branch} de {r['full_name']}: workflow {cfg['workflow']} com ambiente={env}.",
                 r["name"], AGENTE, db.j({"kind": KIND, "env": env, "branch": branch, "sha": sha, "workflow": cfg["workflow"]}))
    assert job is not None
    if db.one("""INSERT INTO deploys_actions (repo_id, env, sha, branch, job_id) VALUES (%s, %s, %s, %s, %s)
                 ON CONFLICT DO NOTHING RETURNING 1""", r["id"], env, sha, branch, job["id"]) is None:
        db.q("DELETE FROM jobs WHERE id = %s", job["id"])  # outra volta pegou o mesmo commit
        return None
    db.event(job["id"], "info", f"Commit novo na {branch}: deploy em {onde} pelo workflow {cfg['workflow']}.", "deploy")
    disparar(job["id"], r, env, branch, sha)
    return job["id"]


def disparar(job_id: int, r: dict, env: str, branch: str, sha: str) -> None:
    wf = r["deploy_actions"]["workflow"]
    agora = datetime.now(timezone.utc)
    try:
        res = github.call("POST", f"/repos/{r['full_name']}/actions/workflows/{urllib.parse.quote(wf)}/dispatches", _token(r),
                          {"ref": branch, "inputs": {"ambiente": env, "sha": sha}, "return_run_details": True})
    except github.GitHubError as e:
        if e.status == 403:
            motivo = ("o GitHub App do VVBuilder não tem a permissão Actions (escrita) neste repositório: aceite a "
                      "permissão nova na instalação do app e refaça pelo Retomar")
        elif e.status == 404:
            motivo = f"o workflow {wf} não existe na {branch} de {r['full_name']}"
        elif e.status == 422:
            motivo = f"o workflow {wf} não aceita workflow_dispatch com os inputs ambiente e sha ({e})"
        else:
            motivo = str(e)
        terminar(job_id, "release_failed", f"O disparo do workflow falhou: {motivo}.")
        return
    run_id = (res or {}).get("workflow_run_id")
    db.q("UPDATE deploys_actions SET run_id = %s, disparado_em = %s WHERE job_id = %s", run_id, agora, job_id)
    url = (res or {}).get("html_url")
    db.merge_result(job_id, {"actions": {"run_id": run_id, "url": url, "env": env}})
    db.event(job_id, "info", f"Workflow {wf} disparado com ambiente={env}" + (f": {url}" if url else "."), "deploy")
    conduzir(job_id)


def conduzir(job_id: int) -> None:
    db.q("UPDATE jobs SET driver = %s, driver_seen = now() WHERE id = %s", replicas.NAME, job_id)


def em_andamento() -> list[dict]:
    return db.q("""SELECT d.*, j.status, j.result, r.full_name, r.connection_id, r.id AS rid
                   FROM deploys_actions d JOIN jobs j ON j.id = d.job_id JOIN repos r ON r.id = d.repo_id
                   WHERE j.status IN ('running', 'awaiting_production') AND d.disparado_em IS NOT NULL ORDER BY d.job_id""")


def achar_execucao(row: dict) -> int | None:
    """Sem o id na resposta do disparo (GitHub Enterprise antigo): a execução de workflow_dispatch naquela branch criada
    depois do disparo e ainda sem dono."""
    wf = urllib.parse.quote(((db.one("SELECT deploy_actions FROM repos WHERE id = %s", row["rid"]) or {})
                             .get("deploy_actions") or {}).get("workflow") or "")
    desde = (row["disparado_em"] - timedelta(seconds=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    lista = github.call("GET", f"/repos/{row['full_name']}/actions/workflows/{wf}/runs?event=workflow_dispatch"
                               f"&branch={urllib.parse.quote(row['branch'])}&created=%3E%3D{desde}&per_page=20", _token(row))
    usados = {x["run_id"] for x in db.q("SELECT run_id FROM deploys_actions WHERE repo_id = %s AND run_id IS NOT NULL", row["rid"])}
    for run in sorted((lista or {}).get("workflow_runs") or [], key=lambda x: x.get("created_at") or ""):
        if run["id"] not in usados:
            db.q("UPDATE deploys_actions SET run_id = %s WHERE job_id = %s", run["id"], row["job_id"])
            db.merge_result(row["job_id"], {"actions": {**((row["result"] or {}).get("actions") or {}), "run_id": run["id"],
                                                         "url": run.get("html_url")}})
            return int(run["id"])
    return None


def acompanhar(row: dict) -> None:
    job_id = row["job_id"]
    if row["status"] == "running":
        conduzir(job_id)
    run_id = row["run_id"] or achar_execucao(row)
    if run_id is None:
        if datetime.now(timezone.utc) - row["disparado_em"] > timedelta(minutes=PROCURA_MIN):
            terminar(job_id, "release_failed", f"O workflow foi disparado e a execução não apareceu em {PROCURA_MIN} min.")
        return
    run = github.call("GET", f"/repos/{row['full_name']}/actions/runs/{run_id}", _token(row))
    url = run.get("html_url")
    if run.get("status") == "waiting" and row["env"] == "production":
        if row["status"] != "awaiting_production":
            db.set_job(job_id, status="awaiting_production", current_step="production", driver=None, driver_seen=None)
            env = ((db.one("SELECT deploy_actions FROM repos WHERE id = %s", row["rid"]) or {}).get("deploy_actions") or {}).get("environment")
            db.event(job_id, "info", f"A produção espera a aprovação do environment {env or 'production'} no GitHub: {url}", "production")
        return
    if run.get("status") != "completed":
        if row["status"] == "awaiting_production":  # aprovada: o deploy roda
            db.set_job(job_id, status="running", current_step="production")
            conduzir(job_id)
            db.event(job_id, "info", "Produção aprovada no GitHub; o workflow faz o deploy.", "production")
        return
    passo = "production" if row["env"] == "production" else "deploy"
    if run.get("conclusion") == "success":
        terminar(job_id, "released", f"Workflow concluído: {url}", passo)
        if row["env"] == "staging":
            promover(job_id, row["rid"], row["branch"], row["sha"])
        return
    if row["env"] == "production" and recusada(row, run_id):
        terminar(job_id, "release_rejected", f"A produção foi recusada no environment do GitHub: {url}", passo)
        return
    terminar(job_id, "release_failed", f"O workflow terminou em {run.get('conclusion') or '?'}: {url}", passo)


def recusada(row: dict, run_id: int) -> bool:
    try:
        aprovacoes = github.call("GET", f"/repos/{row['full_name']}/actions/runs/{run_id}/approvals", _token(row)) or []
    except github.GitHubError:
        return False
    return any(a.get("state") == "rejected" for a in aprovacoes)


def terminar(job_id: int, status: str, texto: str, passo: str = "deploy") -> None:
    db.set_job(job_id, status=status, current_step=None, driver=None, driver_seen=None)
    db.event(job_id, "error" if status != "released" else "info", texto, passo)


def promover(job_id: int, repo_id: int, branch: str, sha: str) -> None:
    """Staging de pé: a branch vai para a de produção por um PR juntado. O commit novo na produção é o próximo job."""
    from . import conflicts

    r = db.one("SELECT * FROM repos WHERE id = %s", repo_id)
    cfg = (r or {}).get("deploy_actions") or {}
    production = cfg.get("production")
    if not r or not production or cfg.get("staging") != branch:
        return
    cid, full, up = r["connection_id"], r["full_name"], None
    titulo = f"Promover {branch} para {production} ({sha[:7]})"
    try:
        up = github.open_pull_request(cid, full, branch, production, titulo,
                                      f"Promoção automática do VVBuilder depois do staging de {branch} @ {sha[:7]} (job #{job_id}).\n\n"
                                      f"O commit na {production} dispara o workflow com ambiente=production, que espera a "
                                      f"aprovação do environment {cfg.get('environment') or 'production'}.")
        github.merge_pull_request(cid, full, int(up["number"]), titulo, method="merge")
        db.event(job_id, "info", f"{branch} promovida para {production} (PR #{up['number']}); a produção sai do próximo commit.", "deploy")
    except github.GitHubError as e:
        if "No commits between" in str(e):
            return  # outro caminho já promoveu este commit
        if up is not None and conflicts.is_conflict(e):
            fix = conflicts.open_job(r, branch, production, int(up["number"]), job_id)
            db.event(job_id, "error", f"A promoção {branch} → {production} (PR #{up['number']}) tem conflito; segue pelo job #{fix}.", "deploy")
            return
        db.event(job_id, "error", f"A promoção {branch} → {production} falhou: {e}", "deploy")


def refazer(job_id: int, job: dict) -> bool:
    """O Retomar do painel: o mesmo sha, disparado de novo."""
    t = job.get("ticket") or {}
    if t.get("kind") != KIND:
        return False
    r = db.one("""SELECT r.* FROM repos r JOIN deploys_actions d ON d.repo_id = r.id WHERE d.job_id = %s""", job_id)
    if not r or not r.get("deploy_actions"):
        db.event(job_id, "error", "O repositório não tem mais o deploy pelo GitHub Actions na esteira.", "deploy")
        return True
    db.set_job(job_id, status="running", current_step="deploy")
    db.q("UPDATE deploys_actions SET run_id = NULL, disparado_em = NULL WHERE job_id = %s", job_id)
    db.event(job_id, "info", "Retomado: o workflow é disparado de novo para o mesmo commit.", "deploy")
    disparar(job_id, r, t["env"], t["branch"], t["sha"])
    return True
