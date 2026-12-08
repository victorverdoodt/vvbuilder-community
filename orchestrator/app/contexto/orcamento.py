"""O orçamento de contexto de um passo (D13): quais blocos entram, e em que tamanho, dentro de B(passo, nível, rodada).

É a mochila da seção 4.2 do plano do orquestrador token-eficiente, resolvida de forma gulosa e determinística:

    maximizar  Σ u_b · g(x_b)          g(x) = √x: o primeiro quarto de um bloco vale mais que o último
    sujeito a  Σ preço_b · x_b ≤ B    preço = tokens × 0,1 no prefixo (vem do cache) e × 1 no variável
               x_b ∈ DEGRAUS_b         (0, ¼, ½, 1) para os blocos de tamanho variável, (0, 1) para os outros

Os obrigatórios (as regras, a issue, o que o passo precisa para existir: as falhas no Fixer, o diff no Revisor, o plano no
Coder) entram inteiros antes da mochila e não saem nem estourando o orçamento. O resto entra por u/preço do degrau, com
desempate pela ordem do prompt. A utilidade u_b(passo, bloco) é a fração dos arquivos citados que o agente tocou, com
meia-vida de 30 dias, encolhida para o prior PRIOR_UTIL com PESO_PRIOR pseudo-execuções: o bloco que nunca citou arquivo
fica no prior.

Nenhum LLM decide: a escolha é função da medida do prompt, das utilidades do registro e do nível. Em sombra (fase 1), o
compositor só grava o que escolheria; o prompt de hoje continua saindo.
"""

from __future__ import annotations

import math
import time
from typing import Any

from .. import db

VERSAO = 1

# B(passo, nível) em tokens não cacheados equivalentes (tabela 4.5 do plano: Z1/Z2 simples, Z3 a Z6 média, Z7 a Z9
# complexa, Z10 a Z12 máxima). Teto da mochila, não meta.
NIVEIS = ("simples", "media", "complexa", "maxima")
ORCAMENTO = {"simples": {"plan": 6000, "code": 20000, "fix": 12000, "critique": 10000},
             "media": {"plan": 10000, "code": 40000, "fix": 20000, "critique": 16000},
             "complexa": {"plan": 14000, "code": 60000, "fix": 30000, "critique": 24000},
             "maxima": {"plan": 18000, "code": 80000, "fix": 40000, "critique": 30000}}
CRESCIMENTO_FIX = 0.25  # por rodada do Fixer, até o fix do nível seguinte
PRECO_PREFIXO = 0.1     # o prefixo que vem do cache custa um décimo (prompt caching)

OBRIGATORIOS = {"regras_papel", "mandato", "gates", "job", "issue", "ciclo_curto", "notas", "pausa"}
OBRIGATORIOS_DO_PASSO = {"code": {"plano"}, "fix": {"falhas"}, "critique": {"diff", "visual", "smoke"}, "plan": set()}
VARIAVEIS = {"mapa", "trechos", "memoria", "similares", "indice", "historico", "trechos_falha", "fatos", "provas", "diff", "falhas"}
DEGRAUS_VARIAVEL = (0.0, 0.25, 0.5, 1.0)
DEGRAUS_INTEIRO = (0.0, 1.0)

# A utilidade antes do registro: o que o benchmark de mecanismos e o DW3 mostraram (sem mapa +60% de custo, sem guarda
# +5%; o histórico e a passagem evitam o Fixer redescobrir; a memória e os parecidos ajudam pouco por job).
PRIOR_UTIL = {"mapa": 0.6, "trechos": 0.7, "trechos_falha": 0.8, "falhas": 0.9, "historico": 0.5, "passagem": 0.6,
              "plano": 0.9, "memoria": 0.3, "similares": 0.25, "indice": 0.6, "fatos": 0.4, "provas": 0.3, "cobertura": 0.5,
              "criterio": 0.6, "fluxo": 0.6, "replanejamento": 0.7, "revisao_anterior": 0.6, "diff": 0.9}
PRIOR_PADRAO = 0.5
PESO_PRIOR = 5.0
MEIA_VIDA_DIAS = 30.0
CACHE_S = 600.0

_cache: dict[str, Any] = {"em": 0.0, "stats": None}


def orcamento(passo: str, nivel: str | None, rodada: int = 1) -> int:
    """B(passo, nível, rodada): o Fixer sobe 25% por rodada até o fix do nível seguinte (o do máximo é o teto dele)."""
    n = nivel if nivel in ORCAMENTO else "media"
    base = ORCAMENTO[n].get(passo) or ORCAMENTO[n]["code"]
    if passo != "fix" or rodada <= 1:
        return int(base)
    seguinte = NIVEIS[min(NIVEIS.index(n) + 1, len(NIVEIS) - 1)]
    teto = ORCAMENTO[seguinte]["fix"] * (1 + CRESCIMENTO_FIX if seguinte == n else 1)
    return int(min(base * (1 + CRESCIMENTO_FIX) ** (rodada - 1), teto))


def obrigatorio(bloco: str, passo: str) -> bool:
    return bloco in OBRIGATORIOS or bloco in OBRIGATORIOS_DO_PASSO.get(passo, set())


def utilidade(bloco: str, passo: str, stats: dict | None = None) -> float:
    """u_b(passo): (prior · PESO_PRIOR + usados) / (PESO_PRIOR + citados), com as contagens já com a meia-vida."""
    prior = PRIOR_UTIL.get(bloco, PRIOR_PADRAO)
    usados, citados = (stats or {}).get((passo, bloco), (0.0, 0.0))
    return (prior * PESO_PRIOR + usados) / (PESO_PRIOR + citados)


def preco(item: dict) -> float:
    return float(item.get("tokens") or 0) * (PRECO_PREFIXO if item.get("classe") == "prefixo" else 1.0)


def escolher(itens: list[dict], passo: str, nivel: str | None, rodada: int = 1, stats: dict | None = None,
             orcamento_b: int | None = None) -> dict[str, Any]:
    """A fração de cada bloco (nome → 0, ¼, ½ ou 1) e as contas. Pura e determinística."""
    b = orcamento_b if orcamento_b is not None else orcamento(passo, nivel, rodada)
    escolha: dict[str, float] = {}
    custo = 0.0
    candidatos = []
    for i, it in enumerate(itens):
        nome = it["nome"]
        if obrigatorio(nome, passo) or not it.get("tokens"):
            escolha[nome] = 1.0
            custo += preco(it)
            continue
        escolha[nome] = 0.0
        u, p = utilidade(nome, passo, stats), preco(it)
        degraus = DEGRAUS_VARIAVEL if nome in VARIAVEIS else DEGRAUS_INTEIRO
        for a, d in zip(degraus, degraus[1:]):
            ganho = u * (math.sqrt(d) - math.sqrt(a))
            c = p * (d - a)
            candidatos.append((-(ganho / c) if c else -math.inf, i, d, a, nome, c))
    custo_obrigatorio = custo
    for _, _, d, a, nome, c in sorted(candidatos):
        # O degrau só entra em cima do anterior do mesmo bloco (√x é côncava: a ordem por razão já garante quase sempre).
        if abs(escolha[nome] - a) > 1e-9:
            continue
        if custo + c <= b:
            escolha[nome] = d
            custo += c
    hoje = sum(preco(it) for it in itens)
    return {"versao": VERSAO, "orcamento": b, "custo_obrigatorio": round(custo_obrigatorio), "custo": round(custo),
            "custo_hoje": round(hoje), "escolha": escolha}


# ------------------------------------------------------------------ o registro

def utilidades(dias: int = 90, agora: float | None = None) -> dict[tuple[str, str], tuple[float, float]]:
    """(usados, citados) por (passo, bloco) das execuções com data.blocos, cada uma pesando 0,5^(idade/30 dias). Cache de
    CACHE_S segundos no processo."""
    agora = agora or time.time()
    if _cache["stats"] is not None and agora - _cache["em"] < CACHE_S:
        return _cache["stats"]
    rows = db.q("""SELECT regexp_replace(r.step, '(-r[0-9]+)?(-[0-9]+)?$', '') AS passo, b->>'nome' AS bloco,
                          sum((b->>'usados')::float * power(0.5, extract(epoch FROM now() - r.started_at) / 86400 / %s)) AS usados,
                          sum((b->>'citados')::float * power(0.5, extract(epoch FROM now() - r.started_at) / 86400 / %s)) AS citados
                   FROM agent_runs r, jsonb_array_elements(r.data->'blocos'->'itens') b
                   WHERE r.started_at > now() - make_interval(days => %s) AND r.step IS NOT NULL AND jsonb_typeof(r.data->'blocos'->'itens') = 'array'
                   GROUP BY 1, 2""", MEIA_VIDA_DIAS, MEIA_VIDA_DIAS, dias)
    stats = {(r["passo"], r["bloco"]): (float(r["usados"] or 0), float(r["citados"] or 0)) for r in rows}
    _cache.update(em=agora, stats=stats)
    return stats
