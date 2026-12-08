"""O braço puro do SWE-bench no grafo (benchmark_swe.PURO): o job do benchmark que só roda o Coder.

O mesmo modelo, no mesmo sandbox e pelo mesmo portão (a chave do painel não sai do worker), com o enunciado e uma
instrução neutra no lugar do prompt da esteira: sem plano (o ticket vem com plano "nunca"), gates, Revisor, Fixer nem
entrega. O prompt vai em "prompt_puro", e não em "prompt", para o despacho não pôr nele a memória, os jobs parecidos nem
o índice (grafo_despacho). O diff que o Coder deixou é a predição (o passo oracle do benchmark), como na esteira.
"""

from __future__ import annotations

from . import benchmark_swe, db, graph


def eh_puro(job: dict) -> bool:
    t = graph._ticket(job)
    return t.get("kind") == "benchmark" and bool(t.get("puro"))


def code(job: dict) -> graph.State:
    t = graph._ticket(job)
    r = graph.dispatch(job, "code", "code", {"puro": True, "prompt_puro": benchmark_swe.prompt_puro(str(t.get("case") or ""), job["issue"])})
    db.merge_result(job["id"], {"code": r})
    return {"code": r, "gate_files": [], "session": r.get("session") or "", "passagens": [],
            "attempts": [{"round": 0, "who": "Coder (braço puro)", "summary": str(r.get("summary") or "")[-graph.ATTEMPT_MAX:]}]}


def after_code(state: graph.State) -> str:
    return "puro" if eh_puro(graph.job_of(state)) else "gates"


def fim(state: graph.State) -> graph.State:
    """O que o Coder deixou é a entrega do braço puro: o job fecha sem gates nem PR, e o benchmark pede a predição."""
    job_id = state["job_id"]
    db.merge_result(job_id, {"delivery": {"puro": True}})
    db.set_job(job_id, status="delivered", current_step=None)
    db.event(job_id, "info", "Braço puro: o diff do Coder vai para a nota do harness, sem gates, Revisor nem Fixer.", "code")
    return {}
