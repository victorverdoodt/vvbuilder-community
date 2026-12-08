"""Os estimadores do núcleo em sombra: o número fixo de hoje ao lado do quantil da medida que deveria movê-lo (revisão
de arquitetura do núcleo, passo 2). Nenhum muda o comportamento: cada um grava a medida no registro (registro.py) e
diz, onde o número de hoje é usado, quanto o quantil daria. O juiz (passo 5) é quem troca um pelo outro.

    turnos      p95 × 1,3 dos turnos por agente|modelo|passo|plano (plano: a estimativa do Planner em potência de 2),
                contra o teto de hoje (regras, estimativa com folga e fator do teto_turnos)
    duracao     p99 × 1,5 da duração do passo por repo|passo (nos gates, também a de cada grupo de teste em
                repo|gates|grupo), contra o tempo limite de hoje (STEP_TIMEOUT_S)
    orcamento   p75 do preço do prompt (os blocos da fase 0, prefixo a 0,1, como orcamento.preco) dos passos de jobs
                que passaram nos gates de primeira, por passo|nível, contra a tabela ORCAMENTO do contexto/orcamento.py.
                A entrada não cacheada somada dos turnos do passo vai para outro alvo, entrada_passo (seção 4.1)
    mcp         p75 da partida e da memória de todos os MCPs pela ponte, contra PARTIDA_MIN_S e MEMORIA_MIN_MB do
                nucleo_mcp.py (o "caro" passa a ser relativo aos outros MCPs, não um número escolhido)
    catalogo    p90 dos tokens de catálogo (o esquema dos MCPs, que vai em todo turno) que cada passo carregou nos jobs
                que passaram nos gates de primeira, por passo: o teto de catálogo do passo (revisão do núcleo, seção 7).
                Uma ferramenta forjada nova só cabe se o passo continuar abaixo dele (forja.py)

GET /api/esteira/nucleo/estimadores mostra as células do registro e, por estimador, o de hoje contra o quantil.
"""

from __future__ import annotations

import math
from decimal import Decimal
from typing import Any

from . import db, registro

TURNOS = (0.95, 1.3)
DURACAO = (0.99, 1.5)
ORCAMENTO = (0.75, 1.0)
MCP = (0.75, 1.0)
CATALOGO = (0.9, 1.0)
CATALOGO_CACHE_S = 600.0
_cat: dict[str, Any] = {"em": 0.0, "tokens": {}}


def _num(v: Any) -> float | None:
    """O número positivo (o extract do Postgres vem como Decimal), ou None."""
    if isinstance(v, bool) or not isinstance(v, (int, float, Decimal)):
        return None
    return float(v) if v > 0 else None


def _q(alvo: str, chs: list[str], qf: tuple[float, float], opcao: str = "") -> dict | None:
    r = registro.quantil(alvo, chs, qf[0], opcao)
    if not r:
        return None
    return {"valor": math.ceil(round(r[0] * qf[1], 6)), "chave": r[1], "peso": r[2], "q": qf[0], "fator": qf[1]}


# ------------------------------------------------------------------ observar

def observar_passo(job: dict, key: str, step: str, task: dict | None) -> None:
    """O passo terminou: a duração dele e as medidas dos MCPs que ele abriu. Nunca derruba o despacho."""
    try:
        t = db.one("SELECT extract(epoch FROM finished_at - claimed_at) AS s, result FROM tasks WHERE job_id = %s AND key = %s",
                   job["id"], key) or {}
        passo = step.split("-", 1)[0]
        if (s := _num(t.get("s"))) is not None:
            registro.observar("duracao", [f"{job.get('repo')}|{passo}", passo], s)
        res = t.get("result") if isinstance(t.get("result"), dict) else {}
        # Nos gates, cada grupo de teste tem a duração dele (o build de um e o teste Node de outro não se misturam): o
        # grupo é a chave mais específica. O grupo que o cache reaproveitou não rodou e não entra.
        grupos = ((res.get("gates") or {}).get("tests") or {}).get("grupos") if passo == "gates" else None
        for nome, g in (grupos or {}).items() if isinstance(grupos, dict) else ():
            if isinstance(g, dict) and not g.get("reaproveitado") and (gs := _num(g.get("segundos"))) is not None:
                registro.observar("duracao", [f"{job.get('repo')}|gates|{nome}"], gs)
        for m in res.get("mcps_medidos") or []:
            if not isinstance(m, dict):
                continue
            if (p := _num(m.get("partida_s"))) is not None:
                registro.observar("mcp_partida", ["*"], p)
            if (kb := _num(m.get("memoria_kb"))) is not None:
                registro.observar("mcp_memoria", ["*"], kb / 1024)
    except Exception as e:  # noqa: BLE001
        db.log("estimadores", f"job #{job.get('id')} {key}: medida não gravada ({e})", "warn")


def observar_gates_de_primeira(job: dict) -> None:
    """Os gates passaram de primeira: o prompt de cada passo de agente do job, na unidade da tabela ORCAMENTO (os blocos
    medidos na fase 0, com o prefixo a PRECO_PREFIXO, como orcamento.preco), vai para o orçamento B. A entrada não
    cacheada somada de todos os turnos do passo é outra medida, e vai para outro alvo (entrada_passo)."""
    from .contexto import orcamento as orc
    try:
        for r in db.q("""SELECT ar.step, ar.input_tokens, ar.data->'blocos'->'itens' AS itens,
                                j.result->'rotas'->ar.step->>'nivel' AS nivel
                         FROM agent_runs ar JOIN jobs j ON j.id = ar.job_id WHERE ar.job_id = %s""", job["id"]):
            passo = str(r["step"] or "?").split("-", 1)[0]
            chs = [f"{passo}|{r['nivel'] or 'media'}", passo]
            itens = [i for i in (r["itens"] or []) if isinstance(i, dict)] if isinstance(r["itens"], list) else []
            if (preco := sum(orc.preco(i) for i in itens)) > 0:
                registro.observar("orcamento", chs, preco)
            if (n := _num(r["input_tokens"])) is not None:
                registro.observar("entrada_passo", chs, n)
        toks = tokens_catalogo()
        for r in db.q("""SELECT key, result->'mcps_medidos' AS m FROM tasks WHERE job_id = %s
                         AND jsonb_typeof(result->'mcps_medidos') = 'array'""", job["id"]):
            nomes = {m.get("mcp") for m in r["m"] if isinstance(m, dict)}
            if (total := sum(toks.get(n) or 0 for n in nomes)) > 0:
                registro.observar("catalogo_passo", [str(r["key"]).split("-", 1)[0]], total)
    except Exception as e:  # noqa: BLE001
        db.log("estimadores", f"job #{job.get('id')}: orçamento não gravado ({e})", "warn")


# ------------------------------------------------------------------ a sombra onde o número é usado

def teto_turnos(agente: Any, modelo: Any, passo: str, plano: str = "") -> dict | None:
    return _q("turnos", registro.chaves_turnos(agente, modelo, passo, plano), TURNOS)


def tempo_limite(repo: str | None, passo: str, grupo: str | None = None) -> dict | None:
    return _q("duracao", ([f"{repo}|{passo}|{grupo}"] if grupo else []) + [f"{repo}|{passo}", passo], DURACAO)


def orcamento(passo: str, nivel: str | None) -> dict | None:
    return _q("orcamento", [f"{passo}|{nivel or 'media'}", passo], ORCAMENTO)


def tokens_catalogo() -> dict[str, int]:
    """Os tokens de catálogo de cada MCP (nucleo_mcp: a saída das execuções sem chamada), guardados por um tempo."""
    import time
    if time.time() - _cat["em"] > CATALOGO_CACHE_S:
        from . import nucleo_mcp
        _cat["tokens"] = {n: r["tokens_catalogo"] for n, r in nucleo_mcp.resumo(nucleo_mcp.amostras()).items()
                          if r.get("tokens_catalogo")}
        _cat["em"] = time.time()
    return _cat["tokens"]


def catalogo_passo(passo: str) -> dict | None:
    return _q("catalogo_passo", [passo], CATALOGO)


def limiares_mcp() -> dict:
    p, m = _q("mcp_partida", ["*"], MCP), _q("mcp_memoria", ["*"], MCP)
    return {"partida_s": p, "memoria_mb": m}


def comparar() -> list[dict]:
    """Cada estimador com o número de hoje e o quantil, nas chaves gerais (a visão do painel)."""
    from . import graph, nucleo_mcp
    from .contexto import orcamento as orc

    out = []
    for passo in ("plan", "code", "fix", "critique"):
        q = registro.quantil("turnos", [passo], TURNOS[0])
        out.append({"estimador": f"turnos:{passo}", "hoje": None, "quantil": math.ceil(round(q[0] * TURNOS[1], 6)) if q else None,
                    "peso": q[2] if q else 0})
    for passo in ("plan", "code", "fix", "critique", "gates"):
        q = registro.quantil("duracao", [passo], DURACAO[0])
        out.append({"estimador": f"duracao:{passo}", "hoje": graph.STEP_TIMEOUT_S,
                    "quantil": math.ceil(round(q[0] * DURACAO[1], 6)) if q else None, "peso": q[2] if q else 0})
    for nivel, tabela in orc.ORCAMENTO.items():
        for passo, hoje in tabela.items():
            q = orcamento(passo, nivel)
            out.append({"estimador": f"orcamento:{passo}|{nivel}", "hoje": hoje, "quantil": q["valor"] if q else None,
                        "peso": q["peso"] if q else 0})
    for passo in ("plan", "code", "fix", "critique"):
        q = catalogo_passo(passo)
        out.append({"estimador": f"catalogo:{passo}", "hoje": None, "quantil": q["valor"] if q else None,
                    "peso": q["peso"] if q else 0})
    lim = limiares_mcp()
    out.append({"estimador": "mcp:partida_s", "hoje": nucleo_mcp.PARTIDA_MIN_S,
                "quantil": lim["partida_s"]["valor"] if lim["partida_s"] else None,
                "peso": lim["partida_s"]["peso"] if lim["partida_s"] else 0})
    out.append({"estimador": "mcp:memoria_mb", "hoje": nucleo_mcp.MEMORIA_MIN_MB,
                "quantil": lim["memoria_mb"]["valor"] if lim["memoria_mb"] else None,
                "peso": lim["memoria_mb"]["peso"] if lim["memoria_mb"] else 0})
    return out
