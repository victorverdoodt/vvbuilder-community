"""A escolha de CLI, modelo e esforço de uma frente só (pedido do Victor, 14/12, plano do chat central): a pessoa (ou a
central) troca no seletor do chat da execução ou da conversa e vale por cima da regra de modelo só ali, a partir do
próximo passo. Fica em ticket.override {agent, model, esforco}; o passo do Revisor (critique) continua com a regra, para
a revisão seguir com outro olhar. O esforço vai ao worker no job do passo (job.esforco) e vira o --effort do Claude Code
e o model_reasoning_effort do Codex (adaptadores.py); as outras CLIs ignoram.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import db, esteira

router = APIRouter()

ESFORCOS = ("low", "medium", "high", "xhigh", "max")


class OverrideInput(BaseModel):
    agent: str | None = Field(default=None, max_length=60)
    model: str | None = Field(default=None, max_length=100)
    esforco: str | None = Field(default=None, max_length=10)


def validar(agent: str | None, model: str | None, esforco: str | None) -> dict:
    """O override normalizado; vazio tira. Levanta ValueError com o que está errado."""
    out: dict = {}
    if agent:
        if not esteira.e_cli(agent):
            raise ValueError(f"CLI desconhecida: {agent}")
        out["agent"] = agent
    if model:
        if not esteira.MODELO.match(model):
            raise ValueError(f"modelo inválido: {model}")
        out["model"] = model
    if esforco:
        if esforco not in ESFORCOS:
            raise ValueError(f"esforço inválido: {esforco} (use {', '.join(ESFORCOS)})")
        out["esforco"] = esforco
    return out


def aplicar(model: dict, ticket: dict | None, step: str, agente_do_job: str | None = None) -> dict:
    """O agente e o modelo do passo com o override da frente por cima (menos no Revisor). Trocar a CLI sem dizer o
    modelo usa o padrão dela, e a conta da rota (que era da outra CLI) sai."""
    ov = (ticket or {}).get("override") or {}
    if not ov or step == "critique":
        return model
    out = dict(model)
    if ov.get("agent"):
        if ov["agent"] != (out.get("agent") or agente_do_job):
            out.pop("conta", None)
            out["model"] = None
        out["agent"] = ov["agent"]
    if ov.get("model"):
        out["model"] = ov["model"]
        out.pop("conta", None)
    if ov.get("esforco"):
        out["esforco"] = ov["esforco"]
    return out


def descrever(ov: dict) -> str:
    partes = [ov.get("agent"), ov.get("model"), ov.get("esforco") and f"esforço {ov['esforco']}"]
    return ", ".join(p for p in partes if p) or "a regra de modelo"


@router.post("/api/jobs/{job_id}/override")
def escolher_modelo(job_id: int, body: OverrideInput):
    """Grava a escolha da frente (vale do próximo passo em diante); tudo vazio volta para a regra de modelo."""
    try:
        ov = validar(body.agent, body.model, body.esforco)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if db.one("SELECT 1 FROM jobs WHERE id = %s", job_id) is None:
        raise HTTPException(404, "Job não encontrado.")
    if ov:
        db.q("UPDATE jobs SET ticket = COALESCE(ticket, '{}'::jsonb) || jsonb_build_object('override', %s::jsonb) WHERE id = %s", db.j(ov), job_id)
    else:
        db.q("UPDATE jobs SET ticket = ticket - 'override' WHERE id = %s", job_id)
    db.event(job_id, "info", f"Esta frente passa a usar {descrever(ov)} a partir do próximo passo (o Revisor segue a regra).")
    return {"id": job_id, "override": ov or None}
