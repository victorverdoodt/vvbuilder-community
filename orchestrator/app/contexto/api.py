"""As rotas do contexto bloco a bloco e a agregação que elas e o replay usam.

    GET /api/esteira/contexto?dias=30[&repo=]   tokens por bloco e passo, por aresta e por passo; o que a CLI põe a mais;
                                                 e a sombra do orçamento de contexto (D13) por passo
    GET /api/jobs/{id}/contexto                  os blocos servidos e usados em cada execução do job
    GET /api/esteira/sintetico/tokens?dias=30    o modelo de tokens do sintético calibrado no real, com o erro por passo
    GET /api/esteira/protocolo?dias=30           o protocolo em sombra: fora_do_esquema e tamanhos por aresta e CLI

A execução gravada antes da fase 0 não tem data.blocos: a medida sai do prompt e dos eventos que o agent_runs guarda
(blocos.medir), a mesma conta. Por isso as rotas leem até LIMITE execuções do período, das mais novas.
"""

from __future__ import annotations

import re
import statistics
from typing import Any, Iterable

from fastapi import APIRouter, HTTPException

from .. import db
from . import blocos

router = APIRouter()

LIMITE = 3000
_PASSO = re.compile(r"(-r[0-9]+)?(-[0-9]+)?$")

_COLUNAS = """r.id, r.job_id, r.step, r.agent, r.model, r.turns, r.input_tokens, r.output_tokens, r.cache_read_tokens,
              r.cache_creation_tokens, r.cost_usd::float AS cost_usd, r.data->'blocos' AS blocos, r.data->'contexto' AS contexto,
              CASE WHEN r.data ? 'blocos' THEN NULL ELSE r.data->>'prompt' END AS prompt,
              CASE WHEN r.data ? 'blocos' THEN NULL ELSE r.data->'events' END AS events"""


def passo(step: str | None) -> str:
    """O passo sem a rodada nem a tentativa: fix-3 é fix, code-r2 é code (como o metrics.py agrupa)."""
    return _PASSO.sub("", step or "") or "?"


def medida(r: dict) -> dict[str, Any]:
    """A medida da execução: a gravada, ou a que sai do prompt e dos eventos guardados."""
    m = r.get("blocos")
    if isinstance(m, dict) and isinstance(m.get("itens"), list):
        return m
    return blocos.medir(r.get("prompt"), r.get("events"), r.get("agent"), r.get("model"))


def _mediana(xs: list[float]) -> float | None:
    return round(statistics.median(xs), 1) if xs else None


def agregar(execucoes: Iterable[dict]) -> dict[str, Any]:
    """Por (passo, bloco): execuções em que o bloco veio, tokens somados e medianos, citados, usados e a fração usada (entre os
    que citam arquivo). Por aresta: o mesmo. Por passo: o prompt mediano, a fração prefixo, os lidos e os fora (o que o
    agente buscou sem nenhum bloco citar), com os tokens reais da execução. E a sobra da CLI por agente."""
    por_bloco: dict[tuple[str, str], dict[str, Any]] = {}
    por_aresta: dict[str, dict[str, Any]] = {}
    por_passo: dict[str, dict[str, list]] = {}
    lista = list(execucoes)
    for r in lista:
        m = medida(r)
        p = passo(r.get("step"))
        pp = por_passo.setdefault(p, {k: [] for k in ("prompt", "prefixo", "lidos", "fora", "entrada", "cache_read", "saida", "turnos", "usd")})
        pp["prompt"].append(m.get("tokens") or 0)
        pp["prefixo"].append(sum(b["tokens"] for b in m["itens"] if b.get("classe") == "prefixo"))
        pp["lidos"].append(m.get("lidos") or 0)
        pp["fora"].append(m.get("fora") or 0)
        for k, col in (("entrada", "input_tokens"), ("cache_read", "cache_read_tokens"), ("saida", "output_tokens"), ("turnos", "turns"), ("usd", "cost_usd")):
            if isinstance(r.get(col), (int, float)):
                pp[k].append(r[col])
        for b in m["itens"]:
            for chave, alvo in (((p, b["nome"]), por_bloco), ((b.get("aresta"),), por_aresta)):
                if chave[-1] is None:
                    continue
                a = alvo.setdefault(chave if len(chave) > 1 else chave[0], {"execucoes": 0, "tokens": [], "citados": 0, "usados": 0, "com_citacao": 0,
                                                                           "estabilidade": b.get("estabilidade")})
                a["execucoes"] += 1
                a["tokens"].append(b.get("tokens") or 0)
                a["citados"] += b.get("citados") or 0
                a["usados"] += b.get("usados") or 0
                a["com_citacao"] += 1 if b.get("citados") else 0

    def fechar(a: dict) -> dict:
        t = a.pop("tokens")
        return {**a, "tokens": sum(t), "tokens_p50": _mediana(t), "uso": round(a["usados"] / a["citados"], 3) if a["citados"] else None}
    blocos_out = [{"passo": p, "bloco": n, **fechar(a)} for (p, n), a in por_bloco.items()]
    blocos_out.sort(key=lambda x: (-x["tokens"], x["passo"], x["bloco"]))
    arestas = [{"aresta": n, **fechar(a)} for n, a in por_aresta.items()]
    arestas.sort(key=lambda x: -x["tokens"])
    passos = []
    for p, pp in por_passo.items():
        prompt = sum(pp["prompt"])
        passos.append({"passo": p, "execucoes": len(pp["prompt"]), "prompt_p50": _mediana(pp["prompt"]),
                       "prefixo_fracao": round(sum(pp["prefixo"]) / prompt, 3) if prompt else None,
                       **{f"{k}_p50": _mediana(pp[k]) for k in ("lidos", "fora", "entrada", "cache_read", "saida", "turnos", "usd")}})
    passos.sort(key=lambda x: -(x["execucoes"]))
    sobra = blocos.sobra_da_cli({"agent": r.get("agent"), "model": r.get("model"), "turns": r.get("turns"),
                                 "data": {"prompt": r.get("prompt"), "contexto": r.get("contexto")}} for r in lista if r.get("prompt"))
    return {"execucoes": len(lista), "blocos": blocos_out, "arestas": arestas, "passos": passos, "sobra_cli": sobra}


def execucoes(dias: int = 30, repo: str | None = None, job_id: int | None = None, limite: int = LIMITE) -> list[dict]:
    filtro, args = ["r.step IS NOT NULL"], []
    if job_id is not None:
        filtro.append("r.job_id = %s")
        args.append(job_id)
    else:
        filtro.append("r.started_at > now() - make_interval(days => %s)")
        args.append(dias)
    if repo:
        filtro.append("j.repo = %s")
        args.append(repo)
    return db.q(f"SELECT {_COLUNAS} FROM agent_runs r JOIN jobs j ON j.id = r.job_id WHERE {' AND '.join(filtro)} "
                f"ORDER BY r.id DESC LIMIT %s", *args, limite)


def sombra(dias: int = 30, repo: str | None = None) -> list[dict]:
    """D13 em sombra, por passo: quantas decisões, em quantas o orçamento cortaria algo, os tokens que pouparia, os
    arquivos que faltariam e a recompensa média (> 0: a sombra gasta menos que hoje, com as faltas contadas)."""
    return db.q("""SELECT contexto->>'passo' AS passo, count(*) AS decisoes,
                          avg(CASE WHEN escolha_modelo <> escolha_regra THEN 1 ELSE 0 END)::float AS corta,
                          sum((resultado->>'poupado')::float)::bigint AS poupado, sum((resultado->>'faltas')::float) AS faltas,
                          sum((resultado->>'custo_hoje')::float)::bigint AS custo_hoje, avg(recompensa) AS recompensa
                   FROM decisoes WHERE ponto = 'contexto' AND status = 'fechada' AND criada > now() - make_interval(days => %s)
                     AND (%s::text IS NULL OR repo = %s)
                   GROUP BY 1 ORDER BY 2 DESC""", dias, repo, repo)


@router.get("/api/esteira/contexto")
def api_contexto(dias: int = 30, repo: str | None = None) -> dict[str, Any]:
    dias = max(1, min(dias, 365))
    try:
        d13 = sombra(dias, repo)
    except Exception:  # noqa: BLE001 - sem a tabela decisoes (instalação nova), sem a sombra
        d13 = []
    return {"dias": dias, "repo": repo, **agregar(execucoes(dias, repo)), "sombra": d13}


@router.get("/api/jobs/{job_id}/contexto")
def api_job_contexto(job_id: int) -> dict[str, Any]:
    if db.one("SELECT id FROM jobs WHERE id = %s", job_id) is None:
        raise HTTPException(404, "job não encontrado")
    out = []
    for r in reversed(execucoes(job_id=job_id)):
        m = medida(r)
        out.append({"id": r["id"], "step": r["step"], "agent": r["agent"], "model": r["model"], "turns": r["turns"],
                    "input_tokens": r["input_tokens"], "cache_read_tokens": r["cache_read_tokens"], "output_tokens": r["output_tokens"],
                    "cost_usd": r["cost_usd"], **m})
    return {"job": job_id, "execucoes": out}


@router.get("/api/esteira/sintetico/tokens")
def api_tokens(dias: int = 30, repo: str | None = None) -> dict[str, Any]:
    """O modelo de tokens do sintético calibrado nas execuções reais do período e o erro do US$ mediano por (passo,
    modelo): o critério de saída da fase 0 é todo grupo até sintetico_tokens.ERRO_MAX."""
    from .. import observability, sintetico_tokens

    linhas = []
    for r in execucoes(max(1, min(dias, 365)), repo):
        preco = observability.price(r.get("model"))
        linhas.append({**r, "preco_entrada": preco[0] if preco else None})
    cal = sintetico_tokens.calibrar(linhas, passo)
    return {"dias": dias, "repo": repo, **sintetico_tokens.erro(cal),
            "parametros": [{"passo": p, "modelo": m, "n": c["n"], **c["param"], "real": c["real"]} for (p, m), c in sorted(cal.items())]}


@router.get("/api/esteira/protocolo")
def api_protocolo(dias: int = 30, repo: str | None = None) -> dict[str, Any]:
    """O protocolo em sombra: por aresta e por CLI, quantas passagens, a taxa de fora_do_esquema (o critério da fase 1 é
    < 5% por CLI) e os caracteres medianos do texto de hoje e do pacote. E os esquemas e o vocabulário."""
    from .. import protocolo

    linhas = db.q("""SELECT r.data->'protocolo'->>'aresta' AS aresta, r.agent, count(*) AS passagens,
                            avg(CASE WHEN (r.data->'protocolo'->>'fora_do_esquema')::boolean THEN 1 ELSE 0 END)::float AS fora_do_esquema,
                            percentile_cont(0.5) WITHIN GROUP (ORDER BY (r.data->'protocolo'->>'chars_texto')::int) AS chars_texto_p50,
                            percentile_cont(0.5) WITHIN GROUP (ORDER BY (r.data->'protocolo'->>'chars_pacote')::int) AS chars_pacote_p50
                     FROM agent_runs r JOIN jobs j ON j.id = r.job_id
                     WHERE r.started_at > now() - make_interval(days => %s) AND jsonb_typeof(r.data->'protocolo') = 'object'
                       AND (%s::text IS NULL OR j.repo = %s)
                     GROUP BY 1, 2 ORDER BY 1, 2""", max(1, min(dias, 365)), repo, repo)
    return {"dias": dias, "repo": repo, "versao": protocolo.VERSAO, "linhas": linhas, "tetos": protocolo.TETO,
            "vocabulario": {"verbos": protocolo.VERBOS, "classes": protocolo.CLASSES, "papeis": protocolo.PAPEIS_ARQUIVO},
            "esquemas": protocolo.ESQUEMAS}
