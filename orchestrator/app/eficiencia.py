"""O que cada passo de agente gasta e quanto do gasto mudou alguma coisa (GET /api/esteira/efeito-por-passo).

O piloto do SWE-bench (08/11) mostrou a esteira com 5 a 7 vezes os tokens do agente sozinho, em casos sem nenhuma
correção e com o Revisor aprovando tudo: o excesso estava em plano, gates e revisão. Para cortar com os dados da
esteira e não com palpite, cada execução de passo é contada como "com efeito" quando o resultado dela mudou o rumo do
job, e o resto do gasto do passo é o que custou sem mudar nada:

    critique (e auditoria)   efeito quando o veredito não foi "aprovar" (achou o que corrigir)
    fix-N                    efeito quando os gates seguintes (gates-N) passaram
    code                     efeito quando os primeiros gates passaram
    os outros (plan, ...)    sem medida de efeito própria: só o gasto

"Sem efeito" é "não mudou o rumo", não "inútil": a revisão que aprova é o seguro contra a entrega errada, e cortá-la pelo
token poupado é somar de novo, não a chave da moeda (entrega.chave). Antes de cortar a revisão, cruze com o sinal da
errada (errada.py): a fração dos jobs que a revisão aprovou e viraram entrega errada diz se a aprovação valeu o custo.
Para fix e code a medida é direta.

Tokens = entrada + saída + leitura de cache, como o relatório do SWE-bench (scripts/swebench/relatorio.py:por_passo).
O passo é o nome antes do número da rodada (fix-2 conta como fix; plan-criterio-1 como plan-criterio).
"""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter

from . import db

router = APIRouter()
_RODADA = re.compile(r"-\d+$")


def efeito(passo: str, key: str, veredito: str | None, gates: dict[int, bool]) -> bool | None:
    """True/False quando o passo tem medida de efeito; None quando não tem."""
    if passo in ("critique", "auditoria"):
        return None if veredito is None else veredito != "aprovar"
    if passo == "fix":
        n = key.rpartition("-")[2]
        return gates.get(int(n)) if n.isdigit() else None
    if passo == "code":
        return gates.get(0)
    return None


def medir(rows: list[dict], gates_por_job: dict[int, dict[int, bool]]) -> list[dict[str, Any]]:
    soma: dict[str, dict[str, Any]] = {}
    for r in rows:
        key = str(r["step"] or "?")
        passo = _RODADA.sub("", key)
        s = soma.setdefault(passo, {"passo": passo, "execucoes": 0, "tokens": 0, "usd": 0.0, "medidas": 0,
                                    "com_efeito": 0, "tokens_sem_efeito": 0})
        tokens = int(r["tokens"] or 0)
        s["execucoes"] += 1
        s["tokens"] += tokens
        s["usd"] += float(r["usd"] or 0)
        e = efeito(passo, key, r.get("veredito"), gates_por_job.get(r["job_id"], {}))
        if e is not None:
            s["medidas"] += 1
            s["com_efeito"] += bool(e)
            s["tokens_sem_efeito"] += 0 if e else tokens
    total = sum(s["tokens"] for s in soma.values()) or 1
    return [{**s, "usd": round(s["usd"], 4), "parte": round(s["tokens"] / total, 4),
             "efeito": round(s["com_efeito"] / s["medidas"], 4) if s["medidas"] else None}
            for s in sorted(soma.values(), key=lambda s: -s["tokens"])]


@router.get("/api/esteira/efeito-por-passo")
def efeito_por_passo(dias: int = 7, repo: str | None = None) -> dict[str, Any]:
    rows = db.q("""
        SELECT r.job_id, r.step, coalesce(r.input_tokens, 0) + coalesce(r.output_tokens, 0) + coalesce(r.cache_read_tokens, 0) AS tokens,
               r.cost_usd::float AS usd, t.result->>'veredito' AS veredito
        FROM agent_runs r JOIN jobs j ON j.id = r.job_id LEFT JOIN tasks t ON t.id = r.task_id
        WHERE r.started_at > now() - make_interval(days => %s) AND (%s::text IS NULL OR j.repo = %s)""", dias, repo, repo)
    gates: dict[int, dict[int, bool]] = {}
    for j in db.q("SELECT id, result->'gate_history' AS h FROM jobs WHERE id = ANY(%s)", list({r["job_id"] for r in rows})):
        gates[j["id"]] = {int(h.get("iteration") or 0): bool(h.get("ok")) for h in (j["h"] or []) if isinstance(h, dict)}
    passos = medir(rows, gates)
    return {"dias": dias, "repo": repo, "tokens": sum(p["tokens"] for p in passos),
            "tokens_sem_efeito": sum(p["tokens_sem_efeito"] for p in passos), "passos": passos}
