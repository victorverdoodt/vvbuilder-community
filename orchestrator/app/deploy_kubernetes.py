"""Deploy no Kubernetes do cliente: a imagem do commit sobe no Deployment de staging e, aprovada no painel, no de produção.

Roadmap, "Esteira para cliente sem VVCloud", o provedor Kubernetes (Victor, 09/12). A etapa staging da esteira com
`kubernetes: <cluster>` grava em repos.deploy_kubernetes {branch, imagem, staging: {cluster, namespace, deployment,
container}, producao: {...}} (esteira_arquivo.campos). O cluster é uma conexão (kubernetes.py). A imagem é a que o CI do
próprio repositório publica para cada commit; o VVBuilder não faz build, só escolhe a versão:

    commit novo na branch      vira um job (agente kubernetes, ticket kind deploy_kubernetes) que troca a imagem do
                               contêiner do Deployment de staging pela do commit (imagem com {sha} ou {sha_curto}) e
                               acompanha o rollout. Enquanto o CI não publicou a imagem, o Kubernetes tenta de novo
                               sozinho (ImagePullBackOff); o prazo é o progressDeadlineSeconds do Deployment ou ROLLOUT_MAX_MIN
    staging pronto             o job fica em awaiting_production; o pedido de produção anterior ainda aberto do mesmo
                               repositório é cancelado (a versão nova o supera)
    aprovado no painel         POST /api/jobs/{id}/producao {aprovar: true}: a mesma imagem sobe no Deployment de produção
                               (promove a imagem testada, não refaz o build); pronto, released
    recusado                   release_rejected; nada sobe
    rollout que falhou         release_failed (o Kubernetes mantém as réplicas antigas no ar); o Retomar aplica de novo

A primeira ponta vista da branch só marca o ponto de partida. Os jobs ficam em running enquanto o rollout anda: o líder
renova jobs.driver a cada volta, como no deploy pelo GitHub Actions (deploy_actions.py).
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import db, deploy_actions, extensoes, kubernetes, replicas

router = APIRouter()

TICK_S = 20
CABECAS_S = 60
ROLLOUT_MAX_MIN = 30
KIND = "deploy_kubernetes"
AGENTE = "kubernetes"

SCHEMA = """
CREATE TABLE IF NOT EXISTS deploys_kubernetes (
  repo_id int NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
  sha text NOT NULL,
  branch text NOT NULL,
  job_id int REFERENCES jobs(id) ON DELETE SET NULL,
  imagem text,
  fase text NOT NULL DEFAULT 'marca',
  aplicado_em timestamptz,
  em timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (repo_id, sha)
);
CREATE INDEX IF NOT EXISTS deploys_kubernetes_job ON deploys_kubernetes (job_id);
"""

_cabecas_em = 0.0


def init() -> None:
    db.script(SCHEMA)
    if refazer not in extensoes.refazer:
        extensoes.refazer.append(refazer)
    replicas.leader_loop("deploy_kubernetes", tick, TICK_S)


def imagem_do(modelo: str, sha: str) -> str:
    return modelo.replace("{sha_curto}", sha[:7]).replace("{sha}", sha)


def tick() -> None:
    global _cabecas_em
    if time.monotonic() - _cabecas_em >= CABECAS_S:
        _cabecas_em = time.monotonic()
        for r in db.q("""SELECT * FROM repos WHERE deploy_kubernetes IS NOT NULL AND kind = 'github' AND connection_id IS NOT NULL
                         ORDER BY id"""):
            try:
                vigiar(r)
            except Exception as e:  # um repositório com problema não para os outros
                db.log("deploy_kubernetes", f"{r['full_name']}: {e}", "error")
    for row in db.q("""SELECT d.*, j.status, r.deploy_kubernetes AS cfg, r.full_name FROM deploys_kubernetes d
                       JOIN jobs j ON j.id = d.job_id JOIN repos r ON r.id = d.repo_id
                       WHERE j.status = 'running' AND d.fase IN ('staging', 'producao') ORDER BY d.job_id"""):
        try:
            acompanhar(row)
        except kubernetes.KubernetesError as e:
            db.log("deploy_kubernetes", f"job #{row['job_id']}: {e}", "error")


def vigiar(r: dict) -> None:
    cfg = r["deploy_kubernetes"] or {}
    branch = cfg.get("branch") or r["default_branch"]
    sha = deploy_actions.cabeca(r, branch)
    if db.one("SELECT 1 FROM deploys_kubernetes WHERE repo_id = %s AND sha = %s", r["id"], sha):
        return
    if db.one("SELECT 1 FROM deploys_kubernetes WHERE repo_id = %s LIMIT 1", r["id"]) is None:
        db.q("INSERT INTO deploys_kubernetes (repo_id, sha, branch) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING", r["id"], sha, branch)
        db.log("deploy_kubernetes", f"{r['full_name']}: {branch} ({sha[:7]}) ligada ao deploy no Kubernetes; o próximo commit sobe")
        return
    iniciar(r, branch, sha)


def _onde(alvo: dict) -> str:
    return f"{alvo['deployment']} em {alvo['namespace']} ({alvo['cluster']})"


def iniciar(r: dict, branch: str, sha: str) -> int | None:
    cfg = r["deploy_kubernetes"]
    imagem = imagem_do(cfg["imagem"], sha)
    job = db.one("""INSERT INTO jobs (title, issue, repo, agent, max_fixes, require_approval, status, current_step, ticket)
                    VALUES (%s, %s, %s, %s, 0, false, 'running', 'release', %s) RETURNING id""",
                 f"Deploy de {branch} ({sha[:7]}) no Kubernetes", f"Commit {sha} na {branch} de {r['full_name']}: imagem {imagem}.",
                 r["name"], AGENTE, db.j({"kind": KIND, "branch": branch, "sha": sha, "imagem": imagem}))
    assert job is not None
    if db.one("""INSERT INTO deploys_kubernetes (repo_id, sha, branch, job_id, imagem, fase) VALUES (%s, %s, %s, %s, %s, 'staging')
                 ON CONFLICT DO NOTHING RETURNING 1""", r["id"], sha, branch, job["id"], imagem) is None:
        db.q("DELETE FROM jobs WHERE id = %s", job["id"])
        return None
    db.event(job["id"], "info", f"Commit novo na {branch}: a imagem {imagem} sobe em staging ({_onde(cfg['staging'])}).", "release")
    aplicar(job["id"], cfg["staging"], imagem, "staging")
    return job["id"]


def aplicar(job_id: int, alvo: dict, imagem: str, fase: str) -> bool:
    passo = "release" if fase == "staging" else "production"
    try:
        c = kubernetes.cluster(alvo["cluster"])
        nome, antes = kubernetes.trocar_imagem(c, alvo["namespace"], alvo["deployment"], alvo.get("container"), imagem)
    except kubernetes.KubernetesError as e:
        dica = " A conta de serviço precisa de get e patch em deployments do namespace." if e.status == 403 else ""
        db.q("UPDATE deploys_kubernetes SET fase = %s, aplicado_em = NULL WHERE job_id = %s", fase, job_id)
        deploy_actions.terminar(job_id, "release_failed", f"A troca da imagem em {_onde(alvo)} falhou: {e}.{dica}", passo)
        return False
    db.q("UPDATE deploys_kubernetes SET fase = %s, aplicado_em = now() WHERE job_id = %s", fase, job_id)
    db.set_job(job_id, status="running", current_step=passo)
    db.merge_result(job_id, {"kubernetes": {fase: {**alvo, "container": nome, "imagem": imagem, "antes": antes}}})
    db.event(job_id, "info", f"{_onde(alvo)}: contêiner {nome} de {antes or '?'} para {imagem}; acompanhando o rollout.", passo)
    deploy_actions.conduzir(job_id)
    return True


def acompanhar(row: dict) -> None:
    job_id, fase, cfg = row["job_id"], row["fase"], row["cfg"] or {}
    deploy_actions.conduzir(job_id)
    alvo = cfg.get("staging" if fase == "staging" else "producao")
    passo = "release" if fase == "staging" else "production"
    if not alvo:
        deploy_actions.terminar(job_id, "release_failed", "O repositório não tem mais o deploy no Kubernetes na esteira.", passo)
        return
    c = kubernetes.cluster(alvo["cluster"])
    dep = kubernetes.ler(c, alvo["namespace"], alvo["deployment"])
    atual = kubernetes.contentor(dep, alvo.get("container")).get("image")
    if atual != row["imagem"]:
        deploy_actions.terminar(job_id, "release_failed", f"Outra mudança trocou a imagem de {_onde(alvo)} para {atual} durante o rollout.", passo)
        return
    estado, texto = kubernetes.rollout(dep)
    if estado == "andando":
        if row["aplicado_em"] and datetime.now(timezone.utc) - row["aplicado_em"] > timedelta(minutes=ROLLOUT_MAX_MIN):
            deploy_actions.terminar(job_id, "release_failed", f"O rollout em {_onde(alvo)} não terminou em {ROLLOUT_MAX_MIN} min ({texto}); "
                                                              "as réplicas antigas seguem no ar.", passo)
        return
    if estado == "falhou":
        deploy_actions.terminar(job_id, "release_failed", f"O rollout em {_onde(alvo)} falhou: {texto}; as réplicas antigas seguem no ar.", passo)
        return
    if fase == "producao":
        db.q("UPDATE deploys_kubernetes SET fase = 'fim' WHERE job_id = %s", job_id)
        deploy_actions.terminar(job_id, "released", f"Produção no ar: {_onde(alvo)} com {row['imagem']} ({texto}).", passo)
        return
    db.q("UPDATE deploys_kubernetes SET fase = 'aguardando' WHERE job_id = %s", job_id)
    db.set_job(job_id, status="awaiting_production", current_step="production", driver=None, driver_seen=None)
    db.event(job_id, "info", f"Staging no ar ({texto}). A produção ({_onde(cfg['producao'])}) espera a aprovação no painel.", "release")
    for velho in db.q("""SELECT d.job_id FROM deploys_kubernetes d JOIN jobs j ON j.id = d.job_id
                         WHERE d.repo_id = %s AND d.job_id <> %s AND j.status = 'awaiting_production'""", row["repo_id"], job_id):
        db.q("UPDATE deploys_kubernetes SET fase = 'fim' WHERE job_id = %s", velho["job_id"])
        db.set_job(velho["job_id"], status="cancelled", current_step=None)
        db.event(velho["job_id"], "info", f"Superado pelo job #{job_id} (commit {row['sha'][:7]}): o pedido de produção passou para ele.", "production")


class Producao(BaseModel):
    aprovar: bool
    nota: str = Field(default="", max_length=2000)
    by: str = Field(default="painel", max_length=120)


def decidir(job_id: int, aprovar: bool, quem: str, nota: str = "") -> None:
    row = db.one("""SELECT d.*, j.status, r.deploy_kubernetes AS cfg FROM deploys_kubernetes d JOIN jobs j ON j.id = d.job_id
                    JOIN repos r ON r.id = d.repo_id WHERE d.job_id = %s""", job_id)
    if row is None:
        raise HTTPException(409, "A produção deste job não é aprovada no VVBuilder (só o deploy no Kubernetes; a do VVCloud é no painel dele).")
    if row["status"] != "awaiting_production":
        raise HTTPException(409, "O job não está esperando a aprovação da produção.")
    nota = f": {nota.strip()}" if nota.strip() else ""
    if not aprovar:
        db.q("UPDATE deploys_kubernetes SET fase = 'fim' WHERE job_id = %s", job_id)
        deploy_actions.terminar(job_id, "release_rejected", f"Produção recusada por {quem}{nota}.", "production")
        return
    db.event(job_id, "info", f"Produção aprovada por {quem}{nota}.", "production")
    aplicar(job_id, row["cfg"]["producao"], row["imagem"], "producao")


@router.post("/api/jobs/{job_id}/producao")
def aprovar_producao(job_id: int, body: Producao):
    """Aprovar ou recusar a produção de um deploy no Kubernetes que espera (awaiting_production)."""
    decidir(job_id, body.aprovar, body.by.strip() or "painel", body.nota)
    return {"ok": True}


def refazer(job_id: int, job: dict) -> bool:
    """O Retomar do painel: a mesma imagem de novo, na fase em que falhou."""
    t = job.get("ticket") or {}
    if t.get("kind") != KIND:
        return False
    row = db.one("""SELECT d.*, r.deploy_kubernetes AS cfg FROM deploys_kubernetes d JOIN repos r ON r.id = d.repo_id
                    WHERE d.job_id = %s""", job_id)
    alvo = ((row or {}).get("cfg") or {}).get("producao" if (row or {}).get("fase") == "producao" else "staging")
    if not row or not alvo:
        db.event(job_id, "error", "O repositório não tem mais o deploy no Kubernetes na esteira.", "release")
        return True
    db.event(job_id, "info", "Retomado: a imagem é aplicada de novo.", "release")
    aplicar(job_id, alvo, row["imagem"], "producao" if row["fase"] == "producao" else "staging")
    return True

