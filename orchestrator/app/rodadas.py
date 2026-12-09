"""Voltar a uma rodada: o estado da pasta do job depois de cada Coder e Fixer, guardado à parte, e o caminho de volta a
ele quando a correção piorou (a ideia dos checkpoints por turno do t3code, MIT, que guarda o estado em refs ocultas do
git; aqui, com o job podendo trocar de máquina, o estado é o mesmo checkpoint que já vai ao orquestrador).

O worker manda o checkpoint (base e patch sobre ela) depois de cada passo que muda a pasta (api_worker.task_checkpoint).
O de "code" e o de cada "fix-N" ficam também em job_rodadas, os GUARDAR mais novos por job. O patch da rodada sozinha
(o que o Fixer mudou nela) já é o artefato fix-N.patch da aba Rodadas; aqui fica o estado inteiro.

POST /api/jobs/{id}/rodadas/{chave}/voltar, num job parado (VOLTA), põe o estado daquela rodada no checkpoint do job com
"forcar": o próximo passo refaz a pasta a partir dele mesmo na máquina que tem a pasta (worker main.restore_checkpoint).
O job volta nos gates (api_jobs.retomar_nos_gates), e daí segue como sempre: evidências, Revisor, score e aprovação.
"""

from __future__ import annotations

import re

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import db

router = APIRouter()

GUARDAR = 12
RODADA = re.compile(r"^(code|fix-\d+)$")
VOLTA = ("gates_failed", "failed", "awaiting_approval")


def guardar(job_id: int, task_key: str, base: str, ref: str | None, patch: str, merge_head: str | None) -> None:
    if not RODADA.match(task_key or ""):
        return
    db.q("""INSERT INTO job_rodadas (job_id, task_key, base, ref, patch, merge_head, em) VALUES (%s, %s, %s, %s, %s, %s, now())
            ON CONFLICT (job_id, task_key) DO UPDATE SET base = EXCLUDED.base, ref = EXCLUDED.ref, patch = EXCLUDED.patch,
              merge_head = EXCLUDED.merge_head, em = now()""", job_id, task_key, base, ref, patch, merge_head)
    db.q("""DELETE FROM job_rodadas WHERE job_id = %s AND task_key NOT IN
              (SELECT task_key FROM job_rodadas WHERE job_id = %s ORDER BY em DESC LIMIT %s)""", job_id, job_id, GUARDAR)


def _contar(patch: str) -> dict:
    mais = menos = 0
    arquivos = set()
    for linha in (patch or "").splitlines():
        if linha.startswith("+++ b/"):
            arquivos.add(linha[6:])
        elif linha.startswith("+") and not linha.startswith("+++"):
            mais += 1
        elif linha.startswith("-") and not linha.startswith("---"):
            menos += 1
    return {"arquivos": len(arquivos), "mais": mais, "menos": menos}


@router.get("/api/jobs/{job_id}/rodadas")
def listar(job_id: int):
    """As rodadas guardadas do job, da mais velha à mais nova, e se o job pode voltar a uma delas agora."""
    job = db.one("SELECT status FROM jobs WHERE id = %s", job_id)
    if job is None:
        raise HTTPException(404)
    atual = db.one("SELECT task_key FROM job_checkpoints WHERE job_id = %s", job_id) or {}
    rows = db.q("SELECT task_key, em, patch FROM job_rodadas WHERE job_id = %s ORDER BY em", job_id)
    return {"pode_voltar": job["status"] in VOLTA, "atual": atual.get("task_key"),
            "rodadas": [{"task_key": r["task_key"], "em": r["em"], **_contar(r["patch"])} for r in rows]}


class Pedido(BaseModel):
    by: str = Field(default="painel", max_length=80)


@router.post("/api/jobs/{job_id}/rodadas/{task_key}/voltar")
def voltar(job_id: int, task_key: str, body: Pedido | None = None):
    by = body.by if body else "painel"
    job = db.one("SELECT status FROM jobs WHERE id = %s", job_id)
    if job is None:
        raise HTTPException(404)
    if job["status"] not in VOLTA:
        raise HTTPException(409, "Só um job parado nos gates, que falhou ou que espera aprovação volta a uma rodada.")
    from . import assumir
    assumir.exigir_livre(job_id)
    r = db.one("SELECT base, ref, patch, merge_head FROM job_rodadas WHERE job_id = %s AND task_key = %s", job_id, task_key)
    if r is None:
        raise HTTPException(404, f"A rodada {task_key} não está guardada neste job.")
    db.q("""INSERT INTO job_checkpoints (job_id, base, ref, patch, merge_head, task_key, worker, forcar, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, NULL, true, now())
            ON CONFLICT (job_id) DO UPDATE SET base = EXCLUDED.base, ref = EXCLUDED.ref, patch = EXCLUDED.patch,
              merge_head = EXCLUDED.merge_head, task_key = EXCLUDED.task_key, forcar = true, updated_at = now()""",
         job_id, r["base"], r["ref"], r["patch"], r["merge_head"], task_key)
    db.event(job_id, "info", f"Voltou à rodada {task_key} a pedido de {(by or 'painel').strip()[:80]}: a pasta do job é refeita do "
             "estado dela e o job volta nos gates.")
    from . import api_jobs
    api_jobs.retomar_nos_gates(job_id)
    return {"ok": True}
