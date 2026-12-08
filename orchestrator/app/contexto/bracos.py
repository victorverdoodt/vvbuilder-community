"""Os braços do benchmark do orquestrador token-eficiente, prontos para rodar: um POST cria uma rodada por braço, com os
mesmos agentes e casos, e o GET compara cada braço com a base.

Cada braço é um conjunto de mecanismos por cima do padrão (benchmark.RodadaInput.mecanismos), e cada fase do plano
acrescenta o dela. A base roda junto (a esteira de hoje), para a comparação ser na mesma hora, com os mesmos prompts e os
mesmos casos. "tudo" liga todos os braços de uma vez: o que a esteira seria com o plano inteiro.

    POST /api/esteira/token-eficiente {"agentes": [...], "teto_usd": 60}   cria a campanha (uma rodada por braço)
                                         "bracos": ["trajeto:agentless", ...] roda um trajeto do sintético (sintetico_trajetos.py)
    GET  /api/esteira/token-eficiente                                       os braços e as campanhas, com a comparação

O teto da campanha se divide igual entre as rodadas (cada uma para quando passa do dela). Nada aqui roda sem o POST.
"""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .. import benchmark, db, mecanismos

router = APIRouter()

# braço → (mecanismos da rodada, a fase do plano, o que mede)
BRACOS: dict[str, tuple[dict[str, bool], int, str]] = {
    "base": ({}, 0, "a esteira de hoje, para comparar na mesma hora"),
    "filtro_saida": ({"filtro_saida": True}, 2, "o resultado de ferramenta acima de 10K tokens com começo, fim e resumo"),
    "ferramentas_evidencia": ({"ferramentas_evidencia": True}, 2, "só as ferramentas que o registro mostra em uso"),
    "indice": ({"indice": True}, 2, "os arquivos prováveis do índice próprio no Planner e no Coder sem plano"),
    "mcp_enxuto": ({"mcp_enxuto": True}, 2, "o tools/list do MCP do VVPost curto, com describe_tool para o resto"),
    "web": ({"web": True}, 2, "buscar e ler a internet pelo portão, sem saída no sandbox"),
}

# As métricas da comparação (benchmark.summarize) e se maior é melhor.
METRICAS = {"taxa_acerto": True, "taxa_corrigiu": True, "custo_por_acerto": False, "tokens_por_acerto": False,
            "correcoes_media": False, "total_p50_s": False}
NOTA = "token-eficiente"


def bracos(nomes: list[str] | None = None) -> dict[str, dict[str, Any]]:
    """Os mecanismos de cada braço pedido (todos sem a lista), com a base sempre e "tudo" quando pedido."""
    from .. import sintetico_trajetos as st
    trajetos = {f"trajeto:{t.nome}": t for t in st.TRAJETOS if t.nome != "hoje"}
    pedidos = list(nomes or [n for n in BRACOS if n != "base"])
    desconhecidos = [n for n in pedidos if n not in BRACOS and n != "tudo" and n not in trajetos]
    if desconhecidos:
        raise ValueError(f"braço(s) desconhecido(s): {', '.join(desconhecidos)} (use {', '.join([*BRACOS, 'tudo', *trajetos])})")
    out = {"base": {}}
    for n in pedidos:
        if n == "tudo":
            out["tudo"] = {k: v for b, (m, _, _) in BRACOS.items() for k, v in m.items()}
        elif n in trajetos:
            # O trajeto do sintético (sintetico_trajetos.py): os mecanismos que a rodada sabe ligar e o plano ("_plano").
            t = trajetos[n]
            out[n] = {**{st.CHAVE[m]: True for m in t.mecanismos if st.CHAVE.get(m)},
                      **({"_plano": "nunca"} if t.forma.get("plan") is False else {})}
        elif n != "base":
            out[n] = dict(BRACOS[n][0])
    return out


class CampanhaInput(BaseModel):
    agentes: list[benchmark.AgenteInput] = Field(min_length=1, max_length=6)
    bracos: list[str] | None = None
    casos: list[str] | None = None
    repeticoes: int = Field(default=1, ge=1, le=5)
    paralelo: int = Field(default=2, ge=1, le=8)
    teto_usd: float = Field(default=60, gt=0, le=1000)


def criar(body: CampanhaInput) -> dict[str, Any]:
    try:
        plano = bracos(body.bracos)
    except ValueError as e:
        raise HTTPException(400, str(e))
    campanha = time.strftime("%Y%m%d-%H%M%S")
    teto = round(body.teto_usd / len(plano), 2)
    rodadas = {}
    for nome, mec in plano.items():
        mec = dict(mec)
        forma = mec.pop("_plano", None)
        r = benchmark.create(benchmark.RodadaInput(agentes=body.agentes, casos=body.casos, repeticoes=body.repeticoes, paralelo=body.paralelo,
                                                   teto_usd=teto, mecanismos=mec, plano=forma, note=f"{NOTA} {campanha}: braço {nome}"))
        db.q("UPDATE bench_runs SET config = config || %s WHERE id = %s", db.j({"campanha": campanha, "braco": nome}), r["id"])
        rodadas[nome] = r
    db.log("benchmark", f"campanha token-eficiente {campanha}: {len(plano)} braço(s), teto US$ {body.teto_usd:.2f}")
    return {"campanha": campanha, "teto_por_rodada": teto, "rodadas": rodadas}


def comparar(base: dict, braco: dict) -> dict[str, Any]:
    """A diferença de cada métrica do braço contra a base (relativa, quando a base não é zero) e se o braço ganhou nela."""
    out = {}
    for m, maior in METRICAS.items():
        a, b = base.get(m), braco.get(m)
        if a is None or b is None:
            out[m] = None
            continue
        out[m] = {"base": a, "braco": b, "delta": round((b - a) / a, 4) if a else None, "ganhou": b > a if maior else b < a}
    return out


def campanhas(limite: int = 10) -> list[dict]:
    rows = db.q("""SELECT id, status, config->>'campanha' AS campanha, config->>'braco' AS braco FROM bench_runs
                   WHERE config ? 'campanha' ORDER BY id DESC LIMIT %s""", limite * (len(BRACOS) + 1))
    por: dict[str, dict] = {}
    for r in rows:
        por.setdefault(r["campanha"], {})[r["braco"]] = r
    out = []
    for nome, rodadas in list(por.items())[:limite]:
        totais = {b: benchmark.summarize(benchmark._results(r["id"])) | {"run": r["id"], "status": r["status"]} for b, r in rodadas.items()}
        base = totais.get("base") or {}
        out.append({"campanha": nome, "bracos": {b: {**t, "contra_base": comparar(base, t) if b != "base" else None} for b, t in totais.items()}})
    return out


@router.get("/api/esteira/token-eficiente")
def api_bracos(limite: int = 10) -> dict:
    return {"bracos": {n: {"mecanismos": m, "fase": f, "mede": d} for n, (m, f, d) in BRACOS.items()},
            "mecanismos": [n for n in mecanismos.NOMES], "campanhas": campanhas(max(1, min(limite, 50)))}


@router.post("/api/esteira/token-eficiente", status_code=201)
def api_criar(body: CampanhaInput) -> dict:
    return criar(body)
