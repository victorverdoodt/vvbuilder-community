"""Quantas voltas a esteira dá antes de uma intervenção humana, por projeto (GET /api/metrics/intervencoes).

Só leitura das tabelas que já existem (jobs, tasks, job_events). Para cada job criado na janela que teve alguma
intervenção:

    voltas            as rodadas de correção (tasks fix-N) criadas antes da primeira intervenção; à parte, as rodadas de
                      gates e de Revisor (gates-N, critique-N) do mesmo trecho
    intervenção       chegar ao painel (review: aguardando aprovação humana), pausar pelo teto de correções (esperar-nota
                      do "o teto de N rodadas"), decidir no painel (aprovar, recusar, pedir mudança), nota manual do gerente
                      ou de uma pessoa (as automáticas da esteira não contam), segurar o job (esperar-nota manual),
                      cancelar ou retomar com mais correções
    tipo              "pausa" (painel, teto, decisão no painel) ou "nota manual no meio" (nota, segurar, cancelar,
                      retomar antes de qualquer pausa)
    trava do gerente  o esperar-nota que só aplica a regra de uma correção por vez ("gerente, aguardando decisão ...").
                      A visão "sem travas" ignora essas travas e mostra só as intervenções humanas de fato

Um item de projeto com vários jobs conta como jobs separados; os jobs sem nenhuma intervenção (releases, benchmark,
aprovação automática) ficam de fora.
"""

from __future__ import annotations

import re
import statistics
from collections import Counter, defaultdict
from typing import Any

from . import db

_EVENTOS = (r"^(Mudança pedida por|Aprovado por|Recusado por|Cancelado por|Retomado |Job retomado|Nota do gerente nº|"
            r"review: aguardando aprovação humana)|pôs o job para aguardar a nota do gerente")
_NOTA = re.compile(r"^Nota do gerente nº \d+ \(([^)]*)\)")
FAIXAS = ("0", "1", "2", "3-5", "6+")
PAUSAS = ("painel", "teto", "decisao")
# Os eventos de intervenção são info ou step; os de log (99% da tabela) nunca são, e o regex neles levava 30 s ou mais
# por janela de 30 dias (1,6 milhão de linhas). O começo do texto basta: o "pôs o job" vem logo depois do by (até 120).
KINDS = ("info", "step", "warn", "error")


def classe(texto: str) -> str | None:
    """A intervenção que o evento marca, ou None quando ele não é intervenção humana."""
    if texto.startswith("review: aguardando aprovação humana"):
        return "painel"
    if "pôs o job para aguardar a nota do gerente" in texto:
        if texto.startswith("o teto de"):
            return "teto"
        if texto.startswith("gerente") and "aguardando decisão" in texto:
            return "trava_gerente"
        return "segurar"
    if texto.startswith("Nota do gerente nº"):
        m = _NOTA.match(texto)
        return None if m and m.group(1).startswith("esteira") else "nota"
    if texto.startswith("Aprovado automaticamente"):
        return None
    if texto.startswith(("Mudança pedida por", "Aprovado por", "Recusado por")):
        return "decisao"
    if texto.startswith("Cancelado por retomar"):
        return None  # o projeto trocou de tentativa: não foi uma pessoa
    if texto.startswith(("Cancelado por", "Retomado ", "Job retomado")):
        return "retomar_cancelar"
    return None


def faixa(n: int) -> str:
    return str(n) if n <= 2 else "3-5" if n <= 5 else "6+"


def _quantil(v: list[int], p: float) -> int:
    v = sorted(v)
    return v[min(len(v) - 1, int(round(p * (len(v) - 1))))]


def _resumo(linhas: list[dict]) -> dict[str, Any]:
    if not linhas:
        return {"jobs": 0}
    fix = [x["fix"] for x in linhas]
    voltas = [x["gates_revisor"] for x in linhas]
    dist = Counter(faixa(n) for n in fix)
    tipo = Counter("pausa" if x["primeira"] in PAUSAS else "nota manual no meio" for x in linhas)
    painel = [x for x in linhas if x["chegou_ao_painel"]]
    limpo = sum(1 for x in painel if not x["nota_antes_do_painel"])
    return {
        "jobs": len(linhas),
        "correcoes": {"mediana": statistics.median(fix), "p75": _quantil(fix, .75), "p90": _quantil(fix, .9), "max": max(fix),
                      "distribuicao": {f: dist.get(f, 0) for f in FAIXAS}},
        "gates_revisor": {"mediana": statistics.median(voltas), "p90": _quantil(voltas, .9), "max": max(voltas)},
        "primeira": {"pausa": tipo.get("pausa", 0), "nota manual no meio": tipo.get("nota manual no meio", 0)},
        "chegaram_ao_painel": len(painel),
        "painel_sem_nota_manual": limpo,
        "fracao_painel_sem_nota": round(limpo / len(painel), 3) if painel else None,
    }


def _por_job(eventos: list[tuple], tarefas: list[tuple], ignorar: frozenset[str]) -> dict | None:
    marcados = [(at, c) for at, c in eventos if c and c not in ignorar]
    if not marcados:
        return None
    t0, primeira = marcados[0]
    antes = [k for t, k in tarefas if t < t0]
    painel = [at for at, c in marcados if c == "painel"]
    manuais = ("nota", "segurar", "retomar_cancelar", "trava_gerente")
    return {
        "fix": sum(1 for k in antes if k.startswith("fix")),
        "gates_revisor": sum(1 for k in antes if k.startswith(("gates", "critique"))),
        "primeira": primeira,
        "chegou_ao_painel": bool(painel),
        "nota_antes_do_painel": bool(painel) and any(c in manuais and at < painel[0] for at, c in marcados),
    }


def intervencoes(days: int = 30) -> dict[str, Any]:
    """Por projeto, as duas visões: todas as intervenções e sem as travas do gerente."""
    jobs = db.q("""SELECT id, ticket->>'kind' AS kind, ticket->>'projeto' AS projeto FROM jobs
                   WHERE created_at > now() - make_interval(days => %s)""", days)
    ids = [j["id"] for j in jobs]
    if not ids:
        return {"dias": days, "projetos": []}
    eventos: dict[int, list[tuple]] = defaultdict(list)
    for r in db.q("SELECT job_id, at, text FROM job_events WHERE job_id = ANY(%s) AND kind = ANY(%s) "
                  "AND left(text, 300) ~ %s ORDER BY at, id", ids, list(KINDS), _EVENTOS):
        eventos[r["job_id"]].append((r["at"], classe(r["text"])))
    tarefas: dict[int, list[tuple]] = defaultdict(list)
    for r in db.q("SELECT job_id, key, created_at FROM tasks WHERE job_id = ANY(%s) AND key ~ '^(fix|gates|critique)'", ids):
        if r["created_at"]:
            tarefas[r["job_id"]].append((r["created_at"], r["key"]))
    grupos: dict[str, dict[str, list]] = defaultdict(lambda: {"todas": [], "sem_travas": []})
    for j in jobs:
        nome = f"projeto {j['projeto']}" if j["kind"] == "projeto" and j["projeto"] else (j["kind"] or "sem tipo")
        for visao, ignorar in (("todas", frozenset()), ("sem_travas", frozenset({"trava_gerente"}))):
            linha = _por_job(eventos.get(j["id"], []), tarefas.get(j["id"], []), ignorar)
            if linha:
                grupos[nome][visao].append(linha)
    projetos = [{"grupo": nome, "todas": _resumo(v["todas"]), "sem_travas": _resumo(v["sem_travas"])}
                for nome, v in sorted(grupos.items(), key=lambda kv: -len(kv[1]["todas"]))]
    return {"dias": days, "projetos": projetos}
