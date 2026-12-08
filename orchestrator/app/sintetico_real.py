"""Sombra × real: o benchmark sintético comparado ao que a esteira de verdade gravou, para ver se os dois apontam na
mesma direção e onde o sintético precisa de recalibragem. Fecha a pergunta do Victor (06/11): "com isso já conseguimos
ver se a topologia está correta ou tem como melhorar com dados?".

O ponto de encontro é a triagem, porque é lá que o sintético diz que a esteira perde (os tipos que exigem medir antes) e
é a única decisão que a esteira real grava com a classe da falha e fecha com o resultado (decisoes.resultado_triagem:
os gates seguintes passaram ou não). Dos dois lados sai a mesma tabela por classe da falha (codigo, parado, tempo, infra,
nao_alcancado, revisor) e por repetida:

    n            quantas triagens
    discorda     a fração em que a sombra sugere outra coisa que a regra (no real, escolha_modelo ≠ escolha_regra)
    fecha        a fração em que o fix da regra fechou a falha (os gates seguintes passaram), entre as fechadas

A convergência por classe é um teste de duas proporções: |z| < 2 converge, senão diverge, e com menos de MINIMO
triagens reais ainda não há dado. Quando diverge, a linha diz quais tipos sintéticos alimentam a classe: é neles que
q_fix e g_medir (sintetico_tipos.py) precisam mudar, com os casos reais como teste do gerador. A segunda tabela é a da
entrega por job (acerto, rodadas, US$ e horas), real × sintético com a política regra, a conferência grossa dos latentes.

    GET /api/esteira/sintetico/real?dias=30&mistura=dw3[&projeto=][&repo=]
    cd orchestrator && python3 -m app.sintetico_real --mistura dw3 [--real real.json]     só o lado sintético sem o banco
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from functools import lru_cache
from typing import Any

from fastapi import APIRouter

from . import sintetico as sn

router = APIRouter()

MINIMO = 10         # triagens reais fechadas por classe para a comparação valer
Z_CONVERGE = 2.0
TERMINAIS_OK = ("delivered", "released")
TERMINAIS_RUIM = ("rejected", "failed", "gates_failed", "cancelled", "budget_exceeded", "release_failed", "release_rejected")


# ------------------------------------------------------------------ o lado sintético

def triagens_sinteticas(mistura: str = "dw3", n: int = 200, sementes: int = 3, receita: sn.Receita = sn.HOJE) -> list[dict]:
    """Cada triagem do sintético com a política regra (o que a esteira real faz hoje), no formato do registro real:
    classe, repetida, escolha_regra, escolha_modelo (a sombra sobre o mesmo observável) e se os gates seguintes passaram.
    Os gates seguintes passaram quando a decisão seguinte da tarefa é a revisão; a triagem seguinte ou o fim sem revisão
    é falha (como decisoes.resultado_triagem fecha com o status do job)."""
    out = []
    for s in range(sementes):
        for t in sn.tarefas(mistura, n, s):
            r = sn.simular_tarefa(t, receita, sn.regra, s)
            ds = r["decisoes"]
            for i, d in enumerate(ds):
                if d["ponto"] != "triagem":
                    continue
                seguinte = next((e["ponto"] for e in ds[i + 1:] if e["ponto"] in ("triagem", "revisao")), None)
                obs = d["observado"]
                out.append({"tipo": r["tipo"], "classe": obs["classe"], "repetida": bool(obs["repetida"]),
                            "escolha_regra": d["escolha"], "escolha_modelo": sn.sombra_triagem(obs),
                            "fechou": None if d["escolha"] == "parar" else seguinte == "revisao"})
    return out


def entrega_sintetica(mistura: str = "dw3", n: int = 200, sementes: int = 3, receita: sn.Receita = sn.HOJE) -> dict[str, Any]:
    rs = [sn.simular_tarefa(t, receita, sn.regra, s) for s in range(sementes) for t in sn.tarefas(mistura, n, s)]
    return _entrega([{"acertou": r["acertou"], "rodadas": r["rodadas"], "usd": r["usd"], "horas": r["minutos"] / 60} for r in rs])


# ------------------------------------------------------------------ as tabelas (puras)

def _chave(x: dict) -> str:
    return f"{x['classe']}{'+repetida' if x.get('repetida') else ''}"


def por_classe(triagens: list[dict]) -> dict[str, dict]:
    """Por classe da falha (e repetida): n, discorda, fecha (entre as fechadas com fix da regra) e os tipos que a alimentam."""
    grupos: dict[str, list[dict]] = {}
    for x in triagens:
        grupos.setdefault(_chave(x), []).append(x)
    out = {}
    for k, xs in sorted(grupos.items()):
        fix = [x for x in xs if x["escolha_regra"] == "fix" and x.get("fechou") is not None]
        tipos: dict[str, int] = {}
        for x in xs:
            if x.get("tipo"):
                tipos[x["tipo"]] = tipos.get(x["tipo"], 0) + 1
        out[k] = {"n": len(xs),
                  "discorda": round(sum(1 for x in xs if x.get("escolha_modelo") not in (None, x["escolha_regra"])) / len(xs), 3),
                  "sugestoes": _contar(x.get("escolha_modelo") for x in xs),
                  "fechadas": len(fix), "fecha": round(sum(1 for x in fix if x["fechou"]) / len(fix), 3) if fix else None,
                  "tipos": dict(sorted(tipos.items(), key=lambda kv: -kv[1]))}
    return out


def _contar(valores) -> dict[str, int]:
    c: dict[str, int] = {}
    for v in valores:
        if v is not None:
            c[v] = c.get(v, 0) + 1
    return dict(sorted(c.items(), key=lambda kv: -kv[1]))


def _entrega(jobs: list[dict]) -> dict[str, Any]:
    n = len(jobs)
    if not n:
        return {"n": 0, "acertou": None, "rodadas_mediana": None, "usd": None, "horas": None}
    usd = [j["usd"] for j in jobs if j.get("usd") is not None]
    return {"n": n, "acertou": round(sum(bool(j["acertou"]) for j in jobs) / n, 3),
            "rodadas_mediana": statistics.median(j["rodadas"] for j in jobs),
            "usd": round(statistics.fmean(usd), 3) if usd else None,
            "horas": round(statistics.fmean(j["horas"] for j in jobs), 2)}


def convergencia(sintetico: dict[str, dict], real: dict[str, dict], minimo: int = MINIMO) -> dict[str, dict]:
    """Por classe: a diferença real − sintético em `fecha` e em `discorda`, o z de duas proporções e o veredito."""
    out = {}
    for k in sorted(set(sintetico) | set(real)):
        s, r = sintetico.get(k), real.get(k)
        linha: dict[str, Any] = {"sintetico": s, "real": r}
        if r is None or r["fechadas"] < minimo:
            linha["veredito"] = "sem dados" if r is None or r["n"] < minimo else "aguardando fechamento"
        elif s is None or s["fecha"] is None:
            linha["veredito"] = "só no real"   # a classe que o gerador não produz: falta um tipo
        else:
            z = _z(s["fecha"], s["fechadas"], r["fecha"], r["fechadas"])
            linha.update({"delta_fecha": round(r["fecha"] - s["fecha"], 3), "z": round(z, 2),
                          "delta_discorda": round(r["discorda"] - s["discorda"], 3),
                          "veredito": "converge" if abs(z) < Z_CONVERGE else "diverge",
                          "recalibrar": list(s["tipos"]) if abs(z) >= Z_CONVERGE else []})
        out[k] = linha
    return out


def _z(p1: float, n1: int, p2: float, n2: int) -> float:
    p = (p1 * n1 + p2 * n2) / max(1, n1 + n2)
    se = math.sqrt(max(1e-9, p * (1 - p) * (1 / max(1, n1) + 1 / max(1, n2))))
    return (p2 - p1) / se


def comparar(triagens_s: list[dict], triagens_r: list[dict], entrega_s: dict, entrega_r: dict) -> dict[str, Any]:
    cs, cr = por_classe(triagens_s), por_classe(triagens_r)
    conv = convergencia(cs, cr)
    vereditos = _contar(v["veredito"] for v in conv.values())
    return {"classes": conv, "vereditos": vereditos, "entrega": {"sintetico": entrega_s, "real": entrega_r},
            "resumo": ("sem dados reais suficientes" if not any(v["veredito"] in ("converge", "diverge") for v in conv.values())
                       else "o sintético e o real apontam na mesma direção" if not vereditos.get("diverge")
                       else "recalibrar: " + ", ".join(f"{k} ({', '.join(v['recalibrar'])})" for k, v in conv.items() if v["veredito"] == "diverge"))}


# ------------------------------------------------------------------ o lado real (banco)

def triagens_reais(dias: int = 30, projeto: int | None = None, repo: str | None = None) -> list[dict]:
    from . import db

    linhas = db.q("""SELECT contexto->>'classe' AS classe, (contexto->>'repetida')::boolean AS repetida, escolha_regra, escolha_modelo,
                            status, (resultado->>'gates_seguintes')::boolean AS gates_seguintes, resultado->>'job' AS job
                     FROM decisoes WHERE ponto = 'triagem' AND criada > now() - make_interval(days => %s)
                       AND (%s::int IS NULL OR projeto = %s) AND (%s::text IS NULL OR repo = %s)""",
                  dias, projeto, projeto, repo, repo)
    out = []
    for l in linhas:
        fechou = None
        if l["status"] == "fechada":
            fechou = bool(l["gates_seguintes"]) if l["gates_seguintes"] is not None else (l["job"] in TERMINAIS_OK if l["job"] else None)
        out.append({"classe": l["classe"] or "codigo", "repetida": bool(l["repetida"]), "escolha_regra": l["escolha_regra"],
                    "escolha_modelo": l["escolha_modelo"], "fechou": fechou})
    return out


def entrega_real(dias: int = 30, repo: str | None = None) -> dict[str, Any]:
    from . import db

    linhas = db.q("""SELECT j.status, jsonb_array_length(coalesce(j.result->'gate_history', '[]'::jsonb)) AS gates,
                            extract(epoch FROM j.updated_at - j.created_at) / 3600 AS horas,
                            (SELECT sum(cost_usd)::float FROM agent_runs a WHERE a.job_id = j.id) AS usd
                     FROM jobs j WHERE j.created_at > now() - make_interval(days => %s) AND j.status = ANY(%s)
                       AND (%s::text IS NULL OR j.repo = %s)""", dias, list(TERMINAIS_OK + TERMINAIS_RUIM), repo, repo)
    return _entrega([{"acertou": l["status"] in TERMINAIS_OK, "rodadas": max(0, int(l["gates"] or 0) - 1),
                      "usd": l["usd"], "horas": float(l["horas"] or 0)} for l in linhas])


@lru_cache(maxsize=4)
def _sintetico(mistura: str, n: int, sementes: int) -> tuple[list[dict], dict]:
    return triagens_sinteticas(mistura, n, sementes), entrega_sintetica(mistura, n, sementes)


@router.get("/api/esteira/sintetico/real")
def api_real(dias: int = 30, mistura: str = "dw3", projeto: int | None = None, repo: str | None = None,
             tarefas: int = 100, sementes: int = 2) -> dict[str, Any]:
    """Sombra × real: a triagem por classe e a entrega por job, o sintético (política regra, a mistura pedida) contra o
    que a esteira gravou nos últimos dias; o veredito por classe diz se convergem e o que recalibrar."""
    if mistura not in sn.MISTURAS:
        mistura = "dw3"
    dias = max(1, min(dias, 365))
    ts, es = _sintetico(mistura, max(10, min(tarefas, 500)), max(1, min(sementes, 5)))
    return {"dias": dias, "mistura": mistura, "projeto": projeto, "repo": repo,
            **comparar(ts, triagens_reais(dias, projeto, repo), es, entrega_real(dias, repo))}


# ------------------------------------------------------------------ texto e CLI

def tabela(r: dict[str, Any]) -> str:
    linhas = [f"sombra × real: mistura {r.get('mistura', '?')}, {r.get('dias', '?')} dias; {r['resumo']}",
              f"  {'classe':<22} {'n sint':>6} {'disc':>5} {'fecha':>6}  {'n real':>6} {'disc':>5} {'fecha':>6}  {'z':>5}  veredito"]
    for k, v in r["classes"].items():
        s, re_ = v["sintetico"] or {}, v["real"] or {}
        f = lambda a, c: (f"{a[c]:>6.2f}" if a.get(c) is not None else f"{'—':>6}")
        d = lambda a: (f"{a['discorda']:>5.2f}" if a else f"{'—':>5}")
        linhas.append(f"  {k:<22} {s.get('n', 0):>6} {d(s)} {f(s, 'fecha')}  {re_.get('n', 0):>6} {d(re_)} {f(re_, 'fecha')}  "
                      f"{v.get('z', 0):>5.2f}  {v['veredito']}" + (f" → {', '.join(v['recalibrar'])}" if v.get("recalibrar") else ""))
    e = r["entrega"]
    linhas.append(f"  entrega          {'n':>5} {'acerto':>7} {'rodadas':>8} {'US$':>7} {'horas':>6}")
    for nome, a in (("sintético", e["sintetico"]), ("real", e["real"])):
        g = lambda c, fmt: (format(a[c], fmt) if a.get(c) is not None else "—")
        linhas.append(f"    {nome:<14} {a['n']:>5} {g('acertou', '>7.2f'):>7} {g('rodadas_mediana', '>8'):>8} {g('usd', '>7.2f'):>7} {g('horas', '>6.2f'):>6}")
    return "\n".join(linhas)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="o benchmark sintético contra o registro real da esteira")
    ap.add_argument("--mistura", choices=sorted(sn.MISTURAS), default="dw3")
    ap.add_argument("--tarefas", type=int, default=200)
    ap.add_argument("--sementes", type=int, default=3)
    ap.add_argument("--real", help="JSON com {\"triagens\": [...], \"entrega\": {...}} exportado do banco (sem ele, só o sintético)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    ts, es = triagens_sinteticas(a.mistura, a.tarefas, a.sementes), entrega_sintetica(a.mistura, a.tarefas, a.sementes)
    real = json.load(open(a.real, encoding="utf-8")) if a.real else {"triagens": [], "entrega": _entrega([])}
    r = {"mistura": a.mistura, "dias": "—", **comparar(ts, real["triagens"], es, real["entrega"])}
    print(json.dumps(r, ensure_ascii=False, indent=1) if a.json else tabela(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
