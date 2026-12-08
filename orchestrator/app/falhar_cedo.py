"""Falhar cedo, em sombra: a nota do gerente que chega com uma rodada de gates rodando, depois de uma rodada que falhou.

Caso do DW3 (423, 05/11): o gates-19 rodou sabendo que ia falhar, porque a tela A não mostrava a troca do B e a correção
estava na nota 165, que chegou com ele rodando. Ele segurou a vaga de gates que o 424 esperava. O plano é cortar a
rodada e abrir o fix com a nota. Antes de a esteira cortar de verdade, a sombra mede se cortar teria acertado.

Quando a nota chega (notas_gerente.adicionar) com gates-n rodando e a rodada n-1 falhou, a decisão "falhar_cedo" é
gravada: a regra é esperar, a sombra é cortar. Ela fecha (decisoes.fechar_abertas) quando gates-n termina:

    falhou de novo, com os mesmos gates    cortar acertava: recompensa 1, e os segundos que o corte pouparia
    falhou com outros gates                cortar acertava a falha, não o motivo: 0,5
    passou                                 cortar errava: 0

Nunca derruba a nota.
"""

from __future__ import annotations

from typing import Any

from . import db, decisoes


def _iteracao(h: dict) -> int:
    i = h.get("iteration")
    return int(i) if i is not None else -1


def _falharam(h: dict) -> list[str]:
    return sorted(k for k, ok in (h.get("gates") or {}).items() if not ok)


def avaliar_nota(job_id: int, nota: dict) -> int | None:
    try:
        t = db.one("""SELECT key, EXTRACT(EPOCH FROM now() - claimed_at)::int AS rodando_s FROM tasks
                      WHERE job_id = %s AND step = 'gates' AND status = 'running' ORDER BY id DESC LIMIT 1""", job_id)
        if not t or not str(t["key"]).startswith("gates-"):
            return None
        n = int(str(t["key"]).split("-")[1])  # gates-N ou gates-N-amb (ambiente.py)
        job = db.one("SELECT id, repo, ticket, result FROM jobs WHERE id = %s", job_id) or {}
        hist = (job.get("result") or {}).get("gate_history") or []
        antes = next((h for h in hist if _iteracao(h) == n - 1), None)
        if not antes or antes.get("ok"):
            return None
        from . import triagem

        return decisoes.registrar("falhar_cedo", "esperar", regra="esperar", modelo="cortar", opcoes=["esperar", "cortar"],
                                  job_id=job_id, task_key=t["key"], repo=job.get("repo"), projeto=triagem.projeto_do(job),
                                  contexto={"rodada": n, "falharam_antes": _falharam(antes), "nota": nota.get("id"),
                                            "urgente": bool(nota.get("urgente")), "rodando_s": t["rodando_s"]})
    except Exception as e:
        db.log("decisoes", f"job #{job_id}: sombra do falhar cedo não gravada: {e}", "warn")
        return None


def resultado(d: dict, job: dict | None, fim_s: float | None) -> tuple[dict[str, Any], float | None] | None:
    """Pura: o fim da decisão quando a rodada terminou. fim_s: segundos entre a decisão e o fim da rodada."""
    if not job:
        return None
    ctx = d.get("contexto") or {}
    n = int(ctx.get("rodada") or 0)
    h = next((h for h in ((job.get("result") or {}).get("gate_history") or []) if _iteracao(h) == n), None)
    if h is None:
        if job.get("status") in ("delivered", "released", "rejected", "failed", "gates_failed", "cancelled", "budget_exceeded"):
            return {"job": job["status"], "rodada": "sem resultado"}, None
        return None
    if h.get("ok"):
        return {"passou": True}, 0.0
    mesma = _falharam(h) == ctx.get("falharam_antes")
    return {"passou": False, "mesma_falha": mesma, "falharam": _falharam(h),
            "poupados_s": round(fim_s) if fim_s and fim_s > 0 else None}, 1.0 if mesma else 0.5


def fechar(d: dict) -> tuple[dict[str, Any], float | None] | None:
    job = db.one("SELECT status, result FROM jobs WHERE id = %s", d["job_id"]) if d.get("job_id") else None
    t = db.one("""SELECT EXTRACT(EPOCH FROM t.finished_at - d.criada) AS s FROM tasks t, decisoes d
                  WHERE d.id = %s AND t.job_id = d.job_id AND t.key = d.task_key AND t.finished_at IS NOT NULL""", d["id"])
    return resultado(d, job, float(t["s"]) if t and t["s"] is not None else None)
