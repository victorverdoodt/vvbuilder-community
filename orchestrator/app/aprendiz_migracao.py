"""A migração das contas parciais para o aprendiz hierárquico (revisão do núcleo, 3.3 e passo 4), em sombra: cada conta
antiga continua decidindo, e o replay diz em quantas decisões a conta nova (aprendiz.beta_hierarquico e
normal_hierarquico) escolheria o mesmo. A peça migra quando a concordância passa de CONCORDANCIA.

O replay é honesto com o tempo: cada decisão é refeita, na criação do job, só com os jobs que já tinham terminado (sem o
resultado do próprio job nem o de quem terminou depois), as duas contas com a mesma informação.

    condutancia   o modelo de cada passo e nível (condutancia.py). Antes: a Beta do passo/nível com o prior da lista.
                  Agora: a frota do passo (todos os níveis) encolhida a FROTA_MAX, e o passo/nível por cima. A nota
                  desconta o custo do mesmo jeito (LAMBDA · custo / C_REF_USD)
    trajetos      o trajeto da esteira por repositório e nível (condutancia_trajetos.py), em V. Antes: o sintético como
                  prior e a produção do repositório com o benchmark. Agora: o sintético, a frota (os outros
                  repositórios e o benchmark) encolhida a FROTA_MAX, e o repositório por cima
    mcps          o MCP ocioso por repositório (nucleo_mcp.ociosos_por_repo). Antes: MIN_AMOSTRAS no repositório e a
                  fração sem chamada ≥ OCIOSO. Agora: a Beta de "sem chamada" do repositório com a frota do MCP (os
                  outros repositórios) como prior; ocioso com a média ≥ OCIOSO. Vai junto o custo esperado do catálogo
                  por execução (a fração ociosa × os tokens do catálogo), que é o que o MCP ocioso gasta

    GET /api/esteira/nucleo/aprendiz/migracao
"""

from __future__ import annotations

import time
from typing import Any

from . import aprendiz, condutancia as cd, condutancia_trajetos as ct, nucleo_mcp, roteador

REPLAY_MAX = 300      # as decisões mais recentes de cada peça que o replay refaz (cada uma relê as anteriores)
DIVERGENCIAS_MAX = 20
CONCORDANCIA = 0.95   # a fração de decisões iguais para a peça migrar (revisão do núcleo, passo 4)


def _relatorio(pares: list[tuple[Any, Any, dict]]) -> dict[str, Any]:
    iguais = sum(1 for a, b, _ in pares if a == b)
    return {"decisoes": len(pares), "iguais": iguais,
            "concordancia": round(iguais / len(pares), 4) if pares else None,
            "migra": bool(pares) and iguais / len(pares) >= CONCORDANCIA,
            "divergencias": [{"antes": a, "agora": b, **ctx} for a, b, ctx in pares if a != b][:DIVERGENCIAS_MAX]}


# ------------------------------------------------------------------ condutância

def condutancia_nova(passo: str, nivel: str, candidatos: list[str], obs: list[dict], agora: float,
                     custos: dict[str, float | None]) -> str:
    """O braço que o aprendiz hierárquico escolheria: frota do passo → passo/nível, a nota com o custo."""
    frota: dict[str, list[float]] = {}
    local: dict[str, list[float]] = {}
    for o in obs:
        if o["braco"] not in candidatos:
            continue
        w = o["peso"] * cd.peso(agora - o["em"])
        cel = [frota]
        if o["nivel"] is None or o["nivel"] == nivel:
            cel.append(local)
        for c in cel:
            s = c.setdefault(o["braco"], [0.0, 0.0])
            s[0] += w * o["r"]
            s[1] += w * (1 - o["r"])
    # A frota sem a célula local: a célula de baixo não conta o próprio dado duas vezes.
    frota_sem = {b: (v[0] - local.get(b, [0.0, 0.0])[0], v[1] - local.get(b, [0.0, 0.0])[1]) for b, v in frota.items()}
    raiz = {c: cd.PRIOR_PRIMEIRO if i == 0 else cd.PRIOR_OUTROS for i, c in enumerate(candidatos)}
    post = aprendiz.beta_hierarquico([frota_sem, {b: tuple(v) for b, v in local.items()}], candidatos, raiz)
    nota = {c: a / (a + b) - (cd.LAMBDA * custos[c] / cd.C_REF_USD if custos.get(c) is not None else 0)
            for c, (a, b) in post.items()}
    return max(candidatos, key=lambda c: nota[c])


def _quando(d: dict) -> float:
    """Quando a decisão foi tomada: a criação do job (o "em" das observações é o fim dele). O replay só vê o que tinha
    terminado antes disso; sem a criação, o fim."""
    return d["em"] if d.get("decidido_em") is None else d["decidido_em"]


def replay_condutancia(obs: list[dict], niveis: dict[str, list[str]], maximo: int = REPLAY_MAX) -> dict[str, Any]:
    obs, _ = cd.ajustar_niveis(obs, niveis)
    decisoes = sorted((o for o in obs if o["origem"] == "roteado" and (niveis.get(o["nivel"]) or [])),
                      key=_quando)[-maximo:]
    pares = []
    for d in decisoes:
        t = _quando(d)
        antes = [o for o in obs if o["em"] < t and o["job"] != d["job"] and o.get("passo", "code") == d["passo"]]
        candidatos = list(niveis[d["nivel"]])
        velho = cd._contexto(d["passo"], d["nivel"], candidatos, antes, t)
        custos = {b["braco"]: b["custo_usd"] for b in velho["bracos"]}
        novo = condutancia_nova(d["passo"], d["nivel"], candidatos, antes, t, custos)
        pares.append((velho["escolheria"], novo, {"job": d["job"], "contexto": f"{d['passo']}/{d['nivel']}"}))
    return _relatorio(pares)


# ------------------------------------------------------------------ trajetos

def trajeto_novo(prior: dict[str, float], obs: list[dict], nivel: str, repo: str | None, agora: float) -> str:
    """O trajeto que o aprendiz hierárquico escolheria: sintético → frota (os outros repositórios e o benchmark) →
    repositório, em V."""
    nomes = [t.nome for t in ct.st.TRAJETOS if t.nome in prior]
    frota: dict[str, list[float]] = {}
    local: dict[str, list[float]] = {}
    for o in obs:
        if o["trajeto"] not in nomes or (o["nivel"] is not None and o["nivel"] != nivel):
            continue
        w = 0.5 ** (max(agora - o["em"], 0) / 86400 / ct.MEIA_VIDA_DIAS)
        c = local if o["origem"] == "producao" and o.get("repo") == repo else frota
        s = c.setdefault(o["trajeto"], [0.0, 0.0])
        s[0] += w * o["v"]
        s[1] += w
    raiz = {n: (prior[n], ct.PESO_SINTETICO) for n in nomes}
    post = aprendiz.normal_hierarquico([{k: tuple(v) for k, v in frota.items()}, {k: tuple(v) for k, v in local.items()}], raiz)
    return max(nomes, key=lambda n: (post[n][0], n == "hoje"))


def replay_trajetos(prior: dict[str, dict[str, float]], obs: list[dict], maximo: int = REPLAY_MAX) -> dict[str, Any]:
    decisoes = sorted((o for o in obs if o["origem"] == "producao" and o["nivel"] in prior), key=_quando)[-maximo:]
    pares = []
    for d in decisoes:
        t = _quando(d)
        antes = [o for o in obs if o["em"] < t and o.get("job") != d["job"]]
        do_repo = [o for o in antes if o["origem"] == "benchmark" or o.get("repo") == d.get("repo")]
        velho = ct.conta(prior[d["nivel"]], do_repo, d["nivel"], t)["escolheria"]
        novo = trajeto_novo(prior[d["nivel"]], antes, d["nivel"], d.get("repo"), t)
        pares.append((velho, novo, {"job": d["job"], "repo": d.get("repo"), "nivel": d["nivel"]}))
    return _relatorio(pares)


# ------------------------------------------------------------------ MCPs ociosos

def ociosos_novos(medidas: list[dict]) -> dict[tuple[str, str], dict]:
    """(MCP, repositório) → a fração ociosa esperada (a Beta do repositório com a frota do MCP como prior) e o custo
    esperado do catálogo por execução; só os que passam de OCIOSO."""
    cont: dict[tuple[str, str], list[float]] = {}
    catalogo: dict[str, list[float]] = {}
    for m in medidas:
        if not (isinstance(m, dict) and isinstance(m.get("mcp"), str) and isinstance(m.get("repo"), str)) \
                or m["mcp"] in nucleo_mcp.FIXOS:
            continue
        c = cont.setdefault((m["mcp"], m["repo"]), [0.0, 0.0])
        ocioso = not m.get("chamadas")
        c[0 if ocioso else 1] += 1
        if ocioso and isinstance(m.get("bytes_saida"), (int, float)):
            catalogo.setdefault(m["mcp"], []).append(float(m["bytes_saida"]) / nucleo_mcp.BYTES_POR_TOKEN)
    out = {}
    for (mcp, repo), (oc, ch) in cont.items():
        frota = [0.0, 0.0]
        for (m2, r2), (o2, c2) in cont.items():
            if m2 == mcp and r2 != repo:
                frota[0] += o2
                frota[1] += c2
        a, b = aprendiz.beta_hierarquico([{"o": tuple(frota)}, {"o": (oc, ch)}], ["o"], {"o": (1.0, 1.0)})["o"]
        p = a / (a + b)
        toks = sorted(catalogo.get(mcp) or [])
        if p >= nucleo_mcp.OCIOSO and toks and toks[len(toks) // 2] >= nucleo_mcp.TOKENS_MIN_OCIOSO:  # o piso da regra de hoje
            out[(mcp, repo)] = {"ociosa": round(p, 3), "execucoes": int(oc + ch),
                                "tokens_catalogo_por_execucao": round(p * toks[len(toks) // 2])}
    return out


def comparar_mcps(medidas: list[dict]) -> dict[str, Any]:
    velhos, novos = set(nucleo_mcp.ociosos_por_repo(medidas)), ociosos_novos(medidas)
    chaves = sorted({(m["mcp"], m["repo"]) for m in medidas if isinstance(m, dict) and isinstance(m.get("mcp"), str)
                     and isinstance(m.get("repo"), str) and m["mcp"] not in nucleo_mcp.FIXOS})
    pares = [(k in velhos, k in novos, {"mcp": k[0], "repo": k[1], **(novos.get(k) or {})}) for k in chaves]
    return _relatorio(pares)


# ------------------------------------------------------------------ a rota

def estado(dias: int = cd.JANELA_DIAS) -> dict[str, Any]:
    t0 = time.time()
    cfg = roteador.config(None)
    niveis = {**cfg["niveis"], "revisor": cfg.get("revisor") or []}
    out = {"condutancia": replay_condutancia(cd.observacoes(dias), niveis),
           "trajetos": replay_trajetos(ct.priores(), ct._producao(None, dias) + ct._benchmark(dias)),
           "mcps": comparar_mcps(nucleo_mcp.amostras())}
    return {**out, "criterio": CONCORDANCIA, "segundos": round(time.time() - t0, 2)}
