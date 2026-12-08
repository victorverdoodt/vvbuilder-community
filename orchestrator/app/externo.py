"""Rodada externa: um comando de fora da esteira (o juiz do ReviewBench, por exemplo) num contêiner do worker, com as
chaves do painel pelo portão, sem que elas saiam do worker.

POST /api/externos cria um job (ticket kind "externo", repositório "externo") com um passo só, "external": o worker
(worker/externo.py) grava os arquivos de entrada, sobe a imagem na rede interna do job com o token dele no lugar das
chaves e devolve os arquivos de saída como artefatos do job. O portão mede os tokens de cada chamada ao modelo, e o
custo entra no uso e nos tetos como o de um agente. A imagem tem de estar na lista VVBUILDER_EXTERNAL_IMAGES do worker.
Cancelar é o cancelamento de sempre (POST /api/jobs/{id}/cancel).
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, field_validator

from . import db, observability, replicas

router = APIRouter()

REPO = "externo"
# Quanto o orquestrador espera além do limite do contêiner (subir a imagem, devolver os arquivos).
FOLGA_S = 600
ENTRADA_MAX = 20 << 20


class ExternoInput(BaseModel):
    titulo: str = Field(min_length=1, max_length=150)
    imagem: str = Field(min_length=1, max_length=300)
    comando: list[str] = Field(default_factory=list, max_length=60)
    workdir: str | None = Field(default=None, max_length=300)
    # Arquivos de entrada (texto), relativos a /work/in no contêiner.
    arquivos: dict[str, str] = Field(default_factory=dict)
    # Padrões (glob) do que volta de /work/out; sem eles, tudo o que está na raiz.
    saidas: list[str] = Field(default_factory=lambda: ["*"], max_length=20)
    env: dict[str, str] = Field(default_factory=dict)
    timeout_s: int = Field(default=3600, ge=60, le=6 * 3600)
    teto_usd: float | None = Field(default=None, gt=0, le=1000)
    note: str | None = Field(default=None, max_length=300)

    @field_validator("arquivos")
    @classmethod
    def _tamanho(cls, v: dict[str, str]) -> dict[str, str]:
        if sum(len(k) + len(c) for k, c in v.items()) > ENTRADA_MAX:
            raise ValueError(f"os arquivos de entrada passam de {ENTRADA_MAX >> 20} MB")
        if any(k.startswith("/") or ".." in k.split("/") for k in v):
            raise ValueError("caminho de arquivo de entrada absoluto ou com ..")
        return v


def init() -> None:
    db.q("""INSERT INTO repos (name, kind, default_branch) VALUES (%s, 'externo', 'main') ON CONFLICT (name) DO NOTHING""", REPO)


def create(body: ExternoInput) -> dict:
    init()
    config = body.model_dump(exclude={"arquivos", "titulo", "note"})
    ticket = {"kind": "externo", "external_id": f"externo-{body.imagem}", "config": config, "note": body.note}
    issue = (f"Rodada externa: `{body.imagem} {' '.join(body.comando)}` com {len(body.arquivos)} arquivo(s) de entrada."
             + (f"\n\n{body.note}" if body.note else ""))
    job = db.one("""INSERT INTO jobs (title, issue, repo, agent, max_fixes, require_approval, status, ticket)
                    VALUES (%s, %s, %s, 'externo', 0, false, 'running', %s) RETURNING id""",
                 f"[externo] {body.titulo}"[:200], issue, REPO, db.j(ticket))
    assert job is not None
    # Os arquivos de entrada ficam só no passo (o payload da task), não no ticket que o painel lista.
    db.merge_result(job["id"], {"externo_entrada": {"arquivos": len(body.arquivos), "bytes": sum(len(c) for c in body.arquivos.values())}})
    db.event(job["id"], "info", f"Rodada externa com {body.imagem}: {len(body.arquivos)} arquivo(s) de entrada, até {body.timeout_s} s"
                                + (f", teto de US$ {body.teto_usd:.2f}" if body.teto_usd else "") + ".")
    db.log("externo", f"rodada externa #{job['id']} ({body.imagem}) criada")
    resume(job["id"], body.arquivos)
    return {"id": job["id"]}


def resume(job_id: int, arquivos: dict[str, str] | None = None) -> None:
    """Conduz (ou retoma, depois de um reinício: o passo na fila é o mesmo) a rodada em segundo plano."""
    if not replicas.spawn(job_id, run, job_id, arquivos, name=f"externo-{job_id}"):
        db.log("externo", f"rodada externa #{job_id}: outra réplica já conduz")


def run(job_id: int, arquivos: dict[str, str] | None) -> None:
    from .graph import Cancelled, StepFailed, dispatch

    job = db.one("SELECT id, title, issue, repo, agent, ticket FROM jobs WHERE id = %s", job_id)
    assert job is not None
    config = dict(job["ticket"]["config"])
    # A tabela de preços vai junto: o worker estima o gasto durante a execução para parar no teto da rodada.
    extra = {"externo": {**config, "arquivos": arquivos or {}, "precos": {k: list(v) for k, v in observability._prices().items()}}}
    task = db.one("SELECT status FROM tasks WHERE job_id = %s AND key = 'external'", job_id)
    if arquivos is None and (task is None or task["status"] == "cancelled"):
        # Retomada (reinício, botão de parar) sem o passo na fila: os arquivos de entrada só existiam nele.
        db.set_job(job_id, status="failed", current_step=None)
        db.event(job_id, "error", "A rodada externa parou antes de terminar e os arquivos de entrada não ficam guardados: crie outra.")
        return
    try:
        out = dispatch(job, "external", "external", extra, timeout_s=int(config.get("timeout_s") or 3600) + FOLGA_S)
    except Cancelled:
        return
    except StepFailed as e:
        db.set_job(job_id, status="failed", current_step=None)
        db.log("externo", f"rodada externa #{job_id} falhou: {e}", "error")
        return
    db.merge_result(job_id, {"externo": out})
    ok = bool(out.get("ok"))
    db.event(job_id, "info" if ok else "error", f"O comando saiu com {out.get('exit_code')}; {len(out.get('arquivos') or [])} arquivo(s) de saída nos artefatos.", "external")
    db.set_job(job_id, status="delivered" if ok else "failed", current_step=None)


def view(job_id: int) -> dict:
    job = db.one("SELECT id, title, status, ticket, result, created_at, updated_at FROM jobs WHERE id = %s AND ticket->>'kind' = 'externo'", job_id)
    if job is None:
        raise HTTPException(404)
    arts = db.q("SELECT id, name, length(content) AS size FROM artifacts WHERE job_id = %s AND kind = 'externo' ORDER BY id", job_id)
    usage = observability.jobs_usage([job_id]).get(job_id) or {}
    return {"id": job["id"], "titulo": job["title"], "status": job["status"], "config": job["ticket"].get("config"), "note": job["ticket"].get("note"),
            "resultado": (job["result"] or {}).get("externo"), "arquivos": [{**a, "url": f"/api/jobs/{job_id}/artifacts/{a['id']}"} for a in arts],
            "custo_usd": usage.get("cost_usd"), "custo_estimado": bool(usage.get("cost_estimated")), "tokens_in": usage.get("tokens_in"),
            "tokens_out": usage.get("tokens_out"), "cache_read": usage.get("cache_read"), "created_at": job["created_at"], "updated_at": job["updated_at"]}


@router.post("/api/externos", status_code=201)
def post_externo(body: ExternoInput):
    return create(body)


@router.get("/api/externos")
def list_externos(limit: int = 20):
    rows = db.q("SELECT id FROM jobs WHERE ticket->>'kind' = 'externo' ORDER BY id DESC LIMIT %s", max(1, min(limit, 100)))
    return [view(r["id"]) for r in rows]


@router.get("/api/externos/{job_id}")
def get_externo(job_id: int):
    return view(job_id)
