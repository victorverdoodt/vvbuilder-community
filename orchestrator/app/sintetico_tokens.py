"""O modelo de tokens e cache do benchmark sintético: cada passo simulado gasta tokens em três classes de preço (entrada
nova, cache lido e gravado, saída), e o US$ sai deles pela tabela de preços, em vez de um US$ sorteado direto.

Com ele, o sintético passa a enxergar o token, para as políticas de contexto (orçamento, pacote, filtro, sessão) se
compararem nele antes de custar um benchmark com LLM.

Um passo com T turnos, prefixo P (o nosso prompt mais o que a CLI põe: system prompt e esquemas das ferramentas) e
leitura L por turno (o que as ferramentas devolvem e o que o modelo escreve) relê, a cada turno, tudo o que já veio:

    contexto do turno i   = P + i·L                     (i = 0 … T−1)
    entrada processada    = T·P + L·T(T−1)/2
    nova (sem cache)      = P + T·L                     (o prefixo na 1ª vez e o que cada turno acrescenta)
    cache lido            = processada − nova
    cache gravado         = nova, nas CLIs que cobram a gravação (Claude); 0 nas outras
    saída                 = T·S

T é lognormal em volta da mediana do passo (a sorte do sintético, com a mesma semente); P, L e S vêm de PRIOR, que reproduz
as medianas de US$ de sintetico.CUSTO_USD, ou de calibrar(), que os ajusta às execuções reais do agent_runs (as duas
equações de nova e cache lido medianos têm solução fechada em P e L). O Fixer que continua a sessão (--resume) relê o
contexto das rodadas anteriores: o prefixo cresce CRESCIMENTO_FIX por rodada, e o compactar o zera.

    cd orchestrator && python3 -m app.sintetico_tokens                 os priores e o US$ mediano de cada passo
    cd orchestrator && python3 -m app.sintetico_tokens --real runs.json  calibrado nas execuções exportadas e o erro
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from typing import Any, Iterable

# US$ por milhão: entrada, cache lido, cache gravado, saída (observability.PRICES). "forte" é o Sonnet 5.5 e "barato" o
# DeepSeek v4-pro, os dois modelos do Coder e do Fixer no DW3.
PRECO = {"forte": (2.0, 0.2, 2.5, 10.0), "barato": (1.32, 0.044, 0.0, 3.96)}
GRAVA_CACHE = {"forte": True, "barato": False}

# Turnos medianos e prefixo por passo (o prompt do passo com a sobra da CLI, ~20K tokens no Claude Code com o MCP) e a
# saída por turno. A leitura por turno sai de CUSTO_USD (resolver_leitura), para o US$ mediano bater com o de hoje.
TURNOS = {"plan": 12, "code": 30, "fix": 25, "critique": 10, "medir": 12, "replanejar": 8, "conferir": 6, "dividir": 8,
          "mapa": 14, "evidencia": 4}
PREFIXO = {"plan": 24_000, "code": 30_000, "fix": 28_000, "critique": 26_000, "medir": 22_000, "replanejar": 22_000,
           "conferir": 20_000, "dividir": 22_000, "mapa": 22_000, "evidencia": 16_000}
SAIDA_TURNO = {"plan": 350, "code": 450, "fix": 350, "critique": 300}
SAIDA_PADRAO = 250
CRESCIMENTO_FIX = 0.15
ERRO_MAX = 0.25  # o critério de saída da fase 0: o sintético reproduz a mediana de US$ do real com até 25% de erro


def classes(t: int, p: float, l: float, s: float, modelo: str) -> dict[str, float]:
    """Os tokens de um passo de t turnos, por classe de preço."""
    t = max(1, int(t))
    processada = t * p + l * t * (t - 1) / 2
    nova = p + t * l
    return {"turnos": t, "nova": nova, "cache_lido": max(0.0, processada - nova),
            "cache_gravado": nova if GRAVA_CACHE.get(modelo) else 0.0, "saida": t * s}


def usd(tok: dict[str, float], modelo: str) -> float:
    pr = PRECO[modelo]
    return (tok["nova"] * pr[0] + tok["cache_lido"] * pr[1] + tok["cache_gravado"] * pr[2] + tok["saida"] * pr[3]) / 1e6


def resolver_leitura(alvo_usd: float, t: int, p: float, s: float, modelo: str) -> float:
    """A leitura por turno L com que o passo mediano custa alvo_usd: o US$ é linear em L. Sem solução positiva, 0."""
    base = usd(classes(t, p, 0.0, s, modelo), modelo)
    um = usd(classes(t, p, 1.0, s, modelo), modelo) - base
    return max(0.0, (alvo_usd - base) / um) if um > 0 else 0.0


def prior(custo_usd: dict[str, dict[str, float]]) -> dict[tuple[str, str], dict[str, float]]:
    """Os parâmetros de cada (passo, modelo) que reproduzem a mediana de CUSTO_USD; o prefixo encolhe quando nem a
    leitura zero cabe no alvo (o passo barato de poucos turnos)."""
    out = {}
    for nome, por_modelo in custo_usd.items():
        if nome not in TURNOS:
            continue
        for modelo, alvo in por_modelo.items():
            t, p, s = TURNOS[nome], float(PREFIXO[nome]), float(SAIDA_TURNO.get(nome, SAIDA_PADRAO))
            while p > 2000 and usd(classes(t, p, 0.0, s, modelo), modelo) > alvo:
                p *= 0.8
            out[(nome, modelo)] = {"turnos": t, "prefixo": round(p), "leitura": round(resolver_leitura(alvo, t, p, s, modelo), 1), "saida": s}
    return out


def passo(param: dict[str, float], modelo: str, fator_turnos: float, rodada: int = 1, compactar: bool = False) -> dict[str, Any]:
    """Os tokens e o US$ de um passo sorteado: fator_turnos é a sorte (lognormal em volta de 1); da 2ª rodada do Fixer em
    diante, sem compactar, o prefixo carrega o contexto das anteriores."""
    t = max(1, round(param["turnos"] * fator_turnos))
    p = param["prefixo"] * ((1 + CRESCIMENTO_FIX * (rodada - 1)) if not compactar else 1.0)
    tok = classes(t, p, param["leitura"], param["saida"], modelo)
    return {**{k: int(round(v)) for k, v in tok.items()}, "usd": round(usd(tok, modelo), 5)}


# ------------------------------------------------------------------ calibrar nas execuções reais

def classe_do_modelo(model: str | None, preco_entrada: float | None) -> str:
    """forte ou barato, pelo preço de entrada da tabela (≥ US$ 1,50 por milhão é forte); sem preço, pelo nome."""
    if preco_entrada is not None:
        return "forte" if preco_entrada >= 1.5 else "barato"
    nome = (model or "").lower()
    return "forte" if any(x in nome for x in ("sonnet", "opus", "gpt-5", "gemini-3-pro", "2.5-pro")) else "barato"


def ajustar(t: float, nova: float, lido: float) -> tuple[float, float]:
    """P e L das medianas: nova = P + T·L e nova + lido = T·P + L·T(T−1)/2. Com T = 1, todo o novo é prefixo."""
    if t <= 1:
        return nova, 0.0
    # Da primeira, P = nova − T·L; na segunda, T·nova − T²·L + L·T(T−1)/2 = nova + lido.
    coef = t * t - t * (t - 1) / 2
    l = max(0.0, (t * nova - nova - lido) / coef) if coef else 0.0
    if l == 0.0:
        return max(0.0, (nova + lido) / t), 0.0
    return max(0.0, nova - t * l), l


def calibrar(execucoes: Iterable[dict], passo_de=lambda s: s) -> dict[tuple[str, str], dict[str, Any]]:
    """Por (passo, classe do modelo), das execuções com tokens: as medianas reais (turnos, nova, cache lido, saída, US$) e os
    parâmetros P, L e S que as reproduzem. execucoes: linhas do agent_runs (step, model, turns, input_tokens,
    cache_read_tokens, output_tokens, cost_usd e, opcional, preco_entrada)."""
    grupos: dict[tuple[str, str], list[dict]] = {}
    for r in execucoes:
        if not isinstance(r.get("input_tokens"), (int, float)) or not r.get("turns"):
            continue
        chave = (passo_de(str(r.get("step") or "")), classe_do_modelo(r.get("model"), r.get("preco_entrada")))
        grupos.setdefault(chave, []).append(r)
    out = {}
    for chave, rs in grupos.items():
        med = {k: statistics.median([float(r.get(c) or 0) for r in rs]) for k, c in
               (("turnos", "turns"), ("nova", "input_tokens"), ("cache_lido", "cache_read_tokens"), ("saida", "output_tokens"))}
        custos = [float(r["cost_usd"]) for r in rs if isinstance(r.get("cost_usd"), (int, float))]
        p, l = ajustar(med["turnos"], med["nova"], med["cache_lido"])
        out[chave] = {"n": len(rs), "real": {**{k: round(v, 1) for k, v in med.items()}, "usd": round(statistics.median(custos), 4) if custos else None},
                      "param": {"turnos": med["turnos"], "prefixo": round(p), "leitura": round(l, 1),
                                "saida": round(med["saida"] / med["turnos"], 1) if med["turnos"] else 0.0}}
    return out


def mediana_sintetica(param: dict[str, float], modelo: str, sigma: float = 0.5, n: int = 401) -> float:
    """O US$ mediano do passo sob a sorte lognormal dos turnos (quantis determinísticos, sem semente)."""
    normal = statistics.NormalDist()
    custos = sorted(passo(param, modelo, math.exp(sigma * normal.inv_cdf((i + 0.5) / n)))["usd"] for i in range(n))
    return custos[n // 2]


def erro(calibrado: dict[tuple[str, str], dict[str, Any]]) -> dict[str, Any]:
    """Por (passo, modelo): o US$ mediano real, o do sintético com os parâmetros calibrados e o erro relativo; passa quando
    todo grupo com US$ real fica até ERRO_MAX."""
    linhas = []
    for (nome, modelo), c in sorted(calibrado.items()):
        real = c["real"].get("usd")
        sint = mediana_sintetica(c["param"], modelo)
        e = abs(sint - real) / real if real else None
        linhas.append({"passo": nome, "modelo": modelo, "n": c["n"], "usd_real": real, "usd_sintetico": round(sint, 4),
                       "erro": round(e, 3) if e is not None else None, "ok": e is None or e <= ERRO_MAX})
    return {"erro_max": ERRO_MAX, "ok": all(x["ok"] for x in linhas), "linhas": linhas}


def main(argv: list[str] | None = None) -> int:
    from . import sintetico

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--real", help="JSON com as execuções do agent_runs (lista de linhas) para calibrar")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.real:
        with open(a.real, encoding="utf-8") as f:
            linhas = json.load(f)
        from .contexto.api import passo as passo_de
        r: Any = erro(calibrar(linhas, passo_de))
    else:
        r = [{"passo": n, "modelo": m, **p, "usd_mediano": round(mediana_sintetica(p, m), 4), "custo_usd_hoje": sintetico.CUSTO_USD[n][m]}
             for (n, m), p in sorted(prior(sintetico.CUSTO_USD).items())]
    print(json.dumps(r, ensure_ascii=False, indent=1 if a.json else None, default=str))
    return 0 if not isinstance(r, dict) or r["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
