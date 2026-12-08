"""O alarme de regressão de tokens: o passo que passou a gastar muito mais que antes, com o suspeito apontado.

Em 07/11, depois que o REA passou a subir (#320), a mediana de tokens de entrada por execução do Planner no DW3 foi de
0,2 M para 2,4 M, e ninguém viu até alguém comparar à mão: o REA devolvia 305 KB de catálogo, que a CLI põe em todo
turno, sem uma chamada. O núcleo dos MCPs (nucleo_mcp.py) decide com calma, em semanas; isto acusa em horas.

A cada volta do núcleo, por repositório e passo (o papel: plan, code, fix, critique...):

    recente   as últimas RECENTE_N execuções do repositório e passo, das últimas RECENTE_H horas (o repositório com um job
              por dia também entra: a janela é por execução, e as horas só tiram o que já é velho)
    base      as execuções antes delas, nos BASE_DIAS dias anteriores
    alarme    as duas com MIN_N execuções ou mais, e a mediana de tokens de entrada (entrada + cache lido + cache
              criado) da recente FATOR vezes a da base ou mais

O suspeito vem do mcps_medidos de cada passo: o MCP que aparece em mais execuções recentes que antes, ou com o catálogo
maior, pesado pelos tokens que ele põe em cada turno (os bytes que chegaram ao agente sem chamada, 4 por token). O
alarme vai para os logs do painel (fonte "regressao") uma vez por repositório e passo a cada REPETIR_H horas.

Limite: o catálogo de um MCP só é medido nas execuções em que ele não foi chamado (o resto dos bytes são respostas).
O MCP chamado em toda execução cujo catálogo cresceu não vira suspeito, e o aviso manda olhar o prompt, o modelo e os
turnos. A medida separada do catálogo (o enxuto da ponte já conta os bytes dele) fecha isso depois.

Nenhuma regra é de um projeto ou de um MCP: tudo sai das medidas.

    GET  /api/esteira/regressao          as comparações de agora, com o alarme e o suspeito de cada uma
"""

from __future__ import annotations

import time
from statistics import median
from typing import Any

from fastapi import APIRouter

from . import db

router = APIRouter()

RECENTE_N = 8
RECENTE_H = 48
BASE_DIAS = 7
MIN_N = 5
FATOR = 2.0
REPETIR_H = 12
BYTES_POR_TOKEN = 4
SUSPEITO_MIN_TOKENS = 2000  # o MCP com catálogo menor que isso não explica um salto de milhões

_avisados: dict[tuple[str, str], float] = {}


def linhas() -> list[dict]:
    return db.q(
        """SELECT j.repo, split_part(coalesce(r.step, ''), '-', 1) AS passo,
                  coalesce(r.input_tokens, 0) + coalesce(r.cache_read_tokens, 0) + coalesce(r.cache_creation_tokens, 0) AS tokens,
                  r.created_at > now() - make_interval(hours => %s) AS novo,
                  CASE WHEN jsonb_typeof(t.result->'mcps_medidos') = 'array' THEN t.result->'mcps_medidos' END AS mcps
           FROM agent_runs r JOIN jobs j ON j.id = r.job_id LEFT JOIN tasks t ON t.id = r.task_id
           WHERE r.created_at > now() - make_interval(hours => %s) AND coalesce(r.step, '') <> ''
           ORDER BY r.created_at DESC, r.id DESC LIMIT 20000""", RECENTE_H, RECENTE_H + BASE_DIAS * 24)


def _mcps(rs: list[dict]) -> dict[str, dict]:
    """Por MCP: em quantas execuções apareceu, as chamadas e os tokens de catálogo (a mediana sem chamada)."""
    out: dict[str, dict] = {}
    for r in rs:
        vistos = set()
        for m in r.get("mcps") or []:
            if not isinstance(m, dict) or not isinstance(m.get("mcp"), str) or m["mcp"] in vistos:
                continue
            vistos.add(m["mcp"])
            o = out.setdefault(m["mcp"], {"execucoes": 0, "chamadas": 0, "catalogo": []})
            o["execucoes"] += 1
            o["chamadas"] += int(m.get("chamadas") or 0)
            if not m.get("chamadas") and isinstance(m.get("bytes_saida"), (int, float)):
                o["catalogo"].append(m["bytes_saida"] / BYTES_POR_TOKEN)
    return out


def suspeitos(recentes: list[dict], base: list[dict]) -> list[dict]:
    """Os MCPs que mais explicam a subida: (presença de agora × catálogo de agora) − (presença de antes × catálogo de
    antes), em tokens por turno."""
    a, b = _mcps(recentes), _mcps(base)
    out = []
    for nome, m in a.items():
        tok = median(m["catalogo"]) if m["catalogo"] else 0.0
        antes = b.get(nome) or {"execucoes": 0, "catalogo": []}
        tok_antes = median(antes["catalogo"]) if antes["catalogo"] else 0.0
        pres, pres_antes = m["execucoes"] / max(1, len(recentes)), antes["execucoes"] / max(1, len(base))
        peso = pres * tok - pres_antes * tok_antes
        if tok >= SUSPEITO_MIN_TOKENS and peso > 0:
            out.append({"mcp": nome, "tokens_catalogo": round(tok), "tokens_catalogo_antes": round(tok_antes),
                        "presenca": round(pres, 2), "presenca_antes": round(pres_antes, 2), "chamadas": m["chamadas"],
                        "peso": round(peso)})
    return sorted(out, key=lambda s: -s["peso"])


def comparar(rows: list[dict]) -> list[dict]:
    grupos: dict[tuple[str, str], dict[str, list[dict]]] = {}
    for r in rows:
        if not r.get("repo") or not r.get("passo"):
            continue
        # As linhas chegam da mais nova para a mais velha: as RECENTE_N primeiras das últimas RECENTE_H horas são as recentes.
        g = grupos.setdefault((r["repo"], r["passo"]), {"recente": [], "base": []})
        g["recente" if r.get("novo") and not g["base"] and len(g["recente"]) < RECENTE_N else "base"].append(r)
    out = []
    for (repo, passo), g in sorted(grupos.items()):
        rec, base = g["recente"], g["base"]
        if len(rec) < MIN_N or len(base) < MIN_N:
            continue
        m_rec, m_base = median(float(r["tokens"] or 0) for r in rec), median(float(r["tokens"] or 0) for r in base)
        fator = m_rec / m_base if m_base else None
        c = {"repo": repo, "passo": passo, "n": len(rec), "n_base": len(base), "mediana": round(m_rec),
             "mediana_base": round(m_base), "fator": round(fator, 2) if fator else None,
             "alarme": bool(fator and fator >= FATOR)}
        if c["alarme"]:
            c["suspeitos"] = suspeitos(rec, base)[:3]
        out.append(c)
    return out


def _m(tokens: float) -> str:
    return f"{tokens / 1e6:.1f} M".replace(".", ",") if tokens >= 1e5 else f"{tokens / 1e3:.0f} mil"


def texto(c: dict) -> str:
    t = (f"{c['repo']}, passo {c['passo']}: a mediana de tokens de entrada por execução foi a {_m(c['mediana'])} nas "
         f"últimas {c['n']} execuções, contra {_m(c['mediana_base'])} nos {BASE_DIAS} dias antes "
         f"({c['n_base']} execuções): {c['fator']:.1f}×.".replace(".0×", "×"))
    if s := (c.get("suspeitos") or [None])[0]:
        t += (f" Suspeito: o MCP {s['mcp']}, com ~{_m(s['tokens_catalogo'])} tokens de catálogo por turno, em "
              f"{round(s['presenca'] * 100)} % das execuções de agora (antes, {round(s['presenca_antes'] * 100)} %), "
              f"com {s['chamadas']} chamada(s).")
    else:
        t += " Nenhum MCP explica a subida: veja o prompt, o modelo e os turnos do passo."
    return t


def tick(rows: list[dict] | None = None, agora: float | None = None) -> int:
    """Uma volta: acusa cada regressão nova. Devolve quantas acusou. Nunca derruba a volta do núcleo."""
    try:
        comps = comparar(linhas() if rows is None else rows)
    except Exception as e:  # noqa: BLE001
        db.log("regressao", f"comparação de tokens: {e}", "warn")
        return 0
    agora = time.time() if agora is None else agora
    n = 0
    for c in comps:
        chave = (c["repo"], c["passo"])
        if not c["alarme"] or (chave in _avisados and agora - _avisados[chave] < REPETIR_H * 3600):
            continue
        _avisados[chave] = agora
        db.log("regressao", texto(c), "warn")
        n += 1
    return n


@router.get("/api/esteira/regressao")
def api_regressao() -> dict[str, Any]:
    comps = comparar(linhas())
    return {"recente_n": RECENTE_N, "recente_h": RECENTE_H, "base_dias": BASE_DIAS, "fator": FATOR, "min_n": MIN_N,
            "alarmes": [{**c, "texto": texto(c)} for c in comps if c["alarme"]], "comparacoes": comps}
