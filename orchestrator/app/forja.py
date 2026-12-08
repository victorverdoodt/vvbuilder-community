"""A forja, em sombra: que ferramenta nova (ou que forma nova de uma ferramenta) daria mais na moeda única, pelo que os
agentes já fizeram. Não forja nada; mede e propõe, com a conta. É a fase 6 do orquestrador token-eficiente (Jinki: a
ferramenta carrega o critério de quem a forjou).

Cada chamada de ferramenta do registro (agent_runs.data.events, com o instante de cada evento) vira uma assinatura (a
ferramenta e, nos comandos, o programa e o subcomando: "Bash: npm run build") com o que custou:

    tokens   o turno da chamada e a saída que voltou ao modelo (caracteres / 3,5), em tokens de entrada cheios: o turno
             é o que ele traz de novo (NOVO_TURNO_TOKENS, ao preço cheio) mais o contexto que ele relê do cache (a
             mediana do passo, cache lido / turnos; sem medida, CONTEXTO_TURNO_TOKENS) a PRECO_PREFIXO. É a mesma base
             do custo do catálogo de um MCP novo, que também é token relido do cache
    tempo    do pedido à resposta
    recursos a série do passo (tasks.result.medida.serie, worker/ajuste.py): CPU·s, pico de memória acima do início,
             disco gravado e a GPU da máquina enquanto a chamada rodava

O recurso caro não tem forma única. Para cada assinatura, a forja confere as formas em que ele cabe e estima o ganho
de cada uma, no mês, na moeda única (US$ · LAMBDA_USD + horas · LAMBDA_H) e em capacidade (CPU·h, GB·h de RAM, GB de
disco, GPU·h liberados para outros jobs):

    script       o mesmo comando, sem erro, no mesmo passo de muitos jobs: o orquestrador roda antes e entrega o resultado
    cache        repetido no mesmo job: o resultado guardado pelo estado da árvore, sem rodar de novo
    servico      caro para começar (tempo, memória, GPU) e usado por vários jobs: um processo de vida longa que os
                 agentes consultam, com o estado quente
    lote         chamadas de jobs diferentes ao mesmo tempo: uma fila que roda uma vez para todos, sem cópias na memória
    incremental  grava muito no disco a cada vez: a saída anterior reaproveitada, só o que mudou refeito
    saida        a resposta grande que o modelo lê: uma ferramenta que devolve o resumo (ou o filtro_saida)
    macro        a mesma sequência de chamadas em muitos jobs: uma ferramenta só no lugar dos turnos

As frações de ganho de cada forma são priores (FRACAO) até a forma forjada passar pelo braço do benchmark; a forja diz
de onde vem cada número.

Scripts antes de MCPs (revisão do núcleo, seção 7): as formas que o agente chama durante o passo (servico e macro)
viram um MCP, e o esquema de um MCP vai em todo turno de toda execução do passo que o recebe. O ganho delas é líquido
desse catálogo: os tokens de esquema da ferramenta nova (a mediana dos MCPs medidos, nucleo_mcp; sem medida,
CATALOGO_TOKENS) × os turnos medianos do passo × as execuções do passo no mês, ao preço do token cacheado. As outras
formas (script, cache, saida, lote, incremental) não custam nada por turno. A escolha é a de maior ganho líquido por
assinatura, as que não pagam o custo de forjar (CUSTO_FORJA em V, uma vez) ficam de fora, e a forma MCP diz se cabe no
teto de catálogo do passo (estimadores.catalogo_passo: o p90 do que os passos que passaram de primeira carregaram).
A que não cabe fica barrada e a próxima forma vence. O teto é um orçamento, não uma prova: passar de primeira com
aquele catálogo é correlação, não efeito dele.

A ferramenta forjada é um alvo como os outros (forja:<forma>:<assinatura>): nasce em sombra, sobe pelo juiz, volta
sozinha e é medida de novo depois de 7 dias fora, como o MCP ocioso do nucleo_mcp. Nunca roda no contêiner do agente.
O ganho aqui é só custo e só ordena as propostas: o juiz olha a entrega antes (juiz.julgar), e a ferramenta que custa
uma entrega volta, economize o que economizar.

    GET /api/esteira/forja?repo=dono/r&dias=30
"""

from __future__ import annotations

import json
import re
import shlex
from collections import Counter, defaultdict
from typing import Any, Iterable

from fastapi import APIRouter

from . import db, decisoes_replay as dr
from .contexto.orcamento import PRECO_PREFIXO

router = APIRouter()

NOVO_TURNO_TOKENS = 500      # o que um turno traz de novo ao preço cheio: a chamada e o texto curto que a acompanha
CONTEXTO_TURNO_TOKENS = 30_000  # o contexto que cada turno relê do cache, até haver a mediana medida do passo
CHARS_POR_TOKEN = 3.5
USD_POR_MTOK = 3.0           # entrada não cacheada de um modelo médio; o custo real por job está em agent_runs
EXECUCOES = 1500
MIN_JOBS = 3                 # a assinatura que aparece em menos jobs que isso não vira proposta
MIN_JOBS_MACRO = 5
CUSTO_FORJA = 1.0            # V de forjar e provar uma ferramenta (o braço do benchmark, a revisão): abaixo, não paga
PESADO_S = 30.0
PESADO_MB = 1024.0
DISCO_MB = 500.0
SAIDA_CHARS = 20000
CATALOGO_TOKENS = 800        # o esquema de uma ferramenta nova, até haver MCPs medidos pela ponte
FORMAS_MCP = ("servico", "macro")   # o agente chama durante o passo: vira MCP e paga catálogo em todo turno
SHELL = {"bash", "shell", "run_shell_command", "execute_command", "exec_command", "local_shell"}
EXECUTORES = {"npm", "yarn", "pnpm", "npx", "node", "python", "python3", "pip", "pip3", "uv", "poetry", "dotnet", "cargo",
              "go", "make", "cmake", "ninja", "docker", "git", "gradle", "./gradlew", "mvn", "bun", "deno", "pytest", "vvpost"}
PREFIXOS = {"sudo", "timeout", "time", "nice", "env", "xvfb-run"}

# A fração do custo que cada forma tira, com a fonte. Priores até o braço da forma forjada medir.
FRACAO: dict[str, tuple[float, str]] = {
    "script": (1.0, "o turno e a saída somem: o resultado chega pronto no prompt (Agentless, Xia et al., 2024)"),
    "cache": (1.0, "a repetição no mesmo estado não roda (memoização; build cache do Bazel e do Gradle)"),
    "servico": (0.6, "o começo (carregar, analisar, aquecer) fica fora de cada chamada; o oráculo do DW3 tirou o Ghidra "
                     "e o emulador de cada sandbox"),
    "lote": (0.5, "uma execução para as chamadas que se sobrepõem (batching de inferência; fila única)"),
    "incremental": (0.5, "só o que mudou é refeito (builds incrementais; ccache)"),
    "saida": (0.8, "o resumo no lugar da saída inteira (filtro_saida: começo, fim e erros)"),
    "macro": (1.0, "os turnos do meio da sequência somem (a ferramenta composta do Jinki; Code execution with MCP)"),
}


# ------------------------------------------------------------------ as chamadas

def _comando(entrada: Any) -> Any:
    """O comando da chamada de shell. O registro guarda a entrada como objeto ou como o texto JSON dele, às vezes cortado
    no meio (o opencode e o claude-code mandam {"command": ...}): o texto que não abre como JSON sai pela chave."""
    if isinstance(entrada, str) and entrada.lstrip().startswith("{"):
        try:
            entrada = json.loads(entrada)
        except ValueError:
            m = re.search(r'"(?:command|cmd)"\s*:\s*"((?:[^"\\]|\\.)*)', entrada)
            if not m:
                return ""
            try:
                return json.loads(f'"{m.group(1)}"')
            except ValueError:
                return m.group(1).rstrip("\\")
    if isinstance(entrada, dict):
        return entrada.get("command") or entrada.get("cmd")
    return entrada


def assinatura(nome: str, entrada: Any) -> str:
    """A ferramenta e, nos comandos, o programa e o subcomando, sem caminhos nem valores."""
    nome = str(nome or "?")
    if nome.lower() not in SHELL:
        return nome
    cmd = _comando(entrada)
    if isinstance(cmd, list):
        cmd = " ".join(map(str, cmd))
    cmd = str(cmd or "")
    trecho = re.split(r"&&|\|\||;|\||\n", cmd)
    partes: list[str] = []
    for t in trecho:
        try:
            p = shlex.split(t)
        except ValueError:
            p = t.split()
        while p and (p[0] in PREFIXOS or re.fullmatch(r"\w+=\S*", p[0]) or re.fullmatch(r"-\S+|\d+[smh]?", p[0])):
            p = p[1:]
        if p and p[0] != "cd":
            partes = p
            break
    if not partes:
        return f"{nome}: ?"
    prog = partes[0].rsplit("/", 1)[-1] if not partes[0].startswith("./") else partes[0]
    resto = [x for x in partes[1:] if not x.startswith("-") and "/" not in x and "." not in x and "=" not in x][:2]
    if prog in ("python", "python3") and len(partes) > 2 and partes[1] == "-m":
        resto = ["-m", partes[2]]
    elif prog not in EXECUTORES:
        resto = []
    elif prog in ("npm", "yarn", "pnpm", "bun") and resto[:1] == ["run"]:
        resto = resto[:2]
    else:
        resto = resto[:1]
    return f"{nome}: {' '.join([prog, *resto])}"


def _na_janela(serie: list, t0: float, t1: float) -> dict[str, float]:
    """O recurso da série entre t0 e t1: CPU·s, pico de memória acima do início, disco gravado, GPU."""
    if not serie:
        return {}
    pontos = [p for p in serie if t0 <= p[0] <= t1]
    antes = [p for p in serie if p[0] < t0]
    if not pontos:
        return {"amostras": 0}
    passo = (serie[-1][0] - serie[0][0]) / (len(serie) - 1) if len(serie) > 1 else 20.0
    base_mb = antes[-1][2] if antes else pontos[0][2]
    out = {"amostras": len(pontos), "cpu_s": sum(p[1] for p in pontos) * passo,
           "mem_mb": max(0.0, max(p[2] for p in pontos) - base_mb)}
    discos = [p[3] for p in (antes[-1:] + pontos) if len(p) > 3 and p[3] is not None]
    if len(discos) > 1:
        out["disco_mb"] = max(0.0, discos[-1] - discos[0])
    gpus = [p[4] for p in pontos if len(p) > 4 and p[4] is not None]
    if gpus:
        out["gpu_s"] = sum(gpus) / 100 * passo
    return out


def chamadas(events: Iterable[Any] | None, serie: list | None = None) -> list[dict[str, Any]]:
    """Cada chamada da execução: a assinatura, o tempo, os caracteres da saída, se deu erro e o recurso da janela."""
    usos: dict[Any, dict] = {}
    out = []
    for e in events or []:
        if not isinstance(e, dict):
            continue
        if e.get("kind") == "tool_use":
            c = {"sig": assinatura(e.get("name"), e.get("input")), "t0": float(e.get("t") or 0), "t1": None, "chars": 0,
                 "erro": False}
            usos[e.get("id")] = c
            out.append(c)
        elif e.get("kind") == "tool_result" and (c := usos.get(e.get("id"))) is not None and c["t1"] is None:
            c["t1"] = float(e.get("t") or c["t0"])
            c["chars"] = len(str(e.get("output") or ""))
            c["erro"] = bool(e.get("error"))
    for c in out:
        c["s"] = max(0.0, (c["t1"] or c["t0"]) - c["t0"])
        c.update(_na_janela(serie or [], c["t0"], c["t1"] or c["t0"]))
    return out


# ------------------------------------------------------------------ o agregado e as formas

def _p(xs: list[float], q: float) -> float:
    s = sorted(xs)
    return s[min(len(s) - 1, int(q * len(s)))] if s else 0.0


def agregar(execucoes: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Por assinatura: jobs, chamadas, repetições no mesmo job, sobreposição entre jobs e os custos."""
    por: dict[str, dict] = defaultdict(lambda: {"jobs": set(), "passos": Counter(), "chamadas": [], "por_job": Counter()})
    for ex in execucoes:
        for c in ex["chamadas"]:
            a = por[c["sig"]]
            a["jobs"].add(ex["job"])
            a["passos"][ex["passo"]] += 1
            a["chamadas"].append({**c, "job": ex["job"]})
            a["por_job"][ex["job"]] += 1
    out = {}
    for sig, a in por.items():
        cs = a["chamadas"]
        n = len(cs)
        janelas = sorted((c["t0"], c["t0"] + c["s"], c["job"]) for c in cs if c["s"] > 0)
        sobrepoe = sum(1 for i, (t0, _, j) in enumerate(janelas) if any(t1 > t0 and j2 != j for _, t1, j2 in janelas[max(0, i - 20):i]))
        out[sig] = {
            "jobs": len(a["jobs"]), "chamadas": n, "passo": a["passos"].most_common(1)[0][0],
            "repetidas": sum(v - 1 for v in a["por_job"].values()), "sobrepostas": sobrepoe,
            "erro": round(sum(c["erro"] for c in cs) / n, 3),
            "s_p50": round(_p([c["s"] for c in cs], 0.5), 1), "s_total": round(sum(c["s"] for c in cs), 1),
            "chars_media": round(sum(c["chars"] for c in cs) / n),
            "cpu_s": round(sum(c.get("cpu_s", 0) for c in cs), 1), "mem_mb_p90": round(_p([c.get("mem_mb", 0) for c in cs], 0.9)),
            "disco_mb": round(sum(c.get("disco_mb", 0) for c in cs), 1), "gpu_s": round(sum(c.get("gpu_s", 0) for c in cs), 1),
            "medidas": sum(1 for c in cs if c.get("amostras")),
        }
    return out


def sequencias(execucoes: list[dict[str, Any]], n: int = 3) -> dict[tuple[str, ...], dict[str, int]]:
    """As sequências de n assinaturas seguidas e em quantos jobs (e quantas vezes) cada uma apareceu."""
    jobs: dict[tuple, set] = defaultdict(set)
    vezes: Counter = Counter()
    for ex in execucoes:
        sigs = [c["sig"] for c in ex["chamadas"]]
        for i in range(len(sigs) - n + 1):
            g = tuple(sigs[i:i + n])
            if len(set(g)) > 1:
                jobs[g].add(ex["job"])
                vezes[g] += 1
    return {g: {"jobs": len(j), "vezes": vezes[g]} for g, j in jobs.items()}


def _v(tokens: float, segundos: float) -> float:
    return tokens / 1e6 * USD_POR_MTOK * dr.LAMBDA_USD + segundos / 3600 * dr.LAMBDA_H


def turno_tokens(contexto: float | None = None) -> float:
    """Um turno em tokens de entrada cheios: o novo ao preço cheio e o contexto relido a PRECO_PREFIXO."""
    return NOVO_TURNO_TOKENS + (CONTEXTO_TURNO_TOKENS if contexto is None else contexto) * PRECO_PREFIXO


def formas(a: dict[str, Any], meses: float, contexto: float | None = None) -> list[dict[str, Any]]:
    """As formas em que a assinatura cabe e o ganho de cada uma no mês: V, tokens, horas e capacidade. `contexto` é o
    contexto relido por turno no passo da assinatura."""
    n, por_mes = a["chamadas"], 1 / max(meses, 1e-9)
    turno = turno_tokens(contexto)
    tok_chamada = turno + a["chars_media"] / CHARS_POR_TOKEN
    media_s = a["s_total"] / n
    cpu, mem, disco, gpu = a["cpu_s"] / n, a["mem_mb_p90"], a["disco_mb"] / n, a["gpu_s"] / n
    out = []

    def forma(nome: str, vezes: float, tokens: float, s: float, cpu_s: float = 0, mem_mb_s: float = 0, disco_mb: float = 0,
              gpu_s: float = 0) -> None:
        f, fonte = FRACAO[nome]
        g = {k: v * f * vezes * por_mes for k, v in {"tokens": tokens, "s": s, "cpu_s": cpu_s, "mem_mb_s": mem_mb_s,
                                                       "disco_mb": disco_mb, "gpu_s": gpu_s}.items()}
        out.append({"forma": nome, "fonte": fonte, "fracao": f, "v_mes": round(_v(g["tokens"], g["s"]), 3),
                    "tokens_mes": round(g["tokens"]), "horas_mes": round(g["s"] / 3600, 2),
                    "capacidade_mes": {"cpu_h": round(g["cpu_s"] / 3600, 2), "ram_gb_h": round(g["mem_mb_s"] / 1024 / 3600, 2),
                                       "disco_gb": round(g["disco_mb"] / 1024, 2), "gpu_h": round(g["gpu_s"] / 3600, 2)}})

    if a["jobs"] >= MIN_JOBS and a["erro"] <= 0.05 and a["sig"].split(": ", 1)[0].lower() in SHELL:
        forma("script", n, tok_chamada, media_s, cpu, mem * media_s, disco, gpu)
    if a["repetidas"]:
        forma("cache", a["repetidas"], tok_chamada - turno, media_s, cpu, mem * media_s, disco, gpu)
    if a["jobs"] >= MIN_JOBS and (a["s_p50"] >= PESADO_S or mem >= PESADO_MB or gpu > 0):
        forma("servico", n, 0, media_s, cpu, mem * media_s, 0, gpu)
    if a["sobrepostas"]:
        forma("lote", a["sobrepostas"], 0, 0, cpu, mem * media_s, disco, gpu)
    if disco >= DISCO_MB:
        forma("incremental", n, 0, media_s, cpu, 0, disco, 0)
    if a["chars_media"] >= SAIDA_CHARS:
        forma("saida", n, a["chars_media"] / CHARS_POR_TOKEN, 0)
    return sorted(out, key=lambda x: -x["v_mes"])


def passos(execucoes: list[dict[str, Any]], meses: float) -> dict[str, dict[str, float]]:
    """Por passo: as execuções no mês, os turnos medianos (o que multiplica o catálogo de um MCP novo) e o contexto
    relido por turno (cache lido / turnos), mediano; None sem medida."""
    por: dict[str, list[float]] = defaultdict(list)
    ctx: dict[str, list[float]] = defaultdict(list)
    for ex in execucoes:
        t = float(ex.get("turnos") or len(ex["chamadas"]))
        por[ex["passo"]].append(t)
        if ex.get("cache_lido") and t > 0:
            ctx[ex["passo"]].append(float(ex["cache_lido"]) / t)
    return {p: {"execucoes_mes": len(ts) / max(meses, 1e-9), "turnos_p50": _p(ts, 0.5),
                "contexto_p50": _p(ctx[p], 0.5) if ctx[p] else None} for p, ts in por.items()}


def liquido(fs: list[dict[str, Any]], passo: dict[str, float] | None, catalogo_tokens: float,
            teto: dict[str, float] | None = None) -> list[dict[str, Any]]:
    """As formas pelo ganho líquido do catálogo: a forma MCP desconta o esquema dela em todo turno do passo, ao preço do
    token cacheado, e diz se cabe no teto de catálogo do passo ({"atual", "teto"}). A que não cabe fica barrada
    ("barrada": "teto_catalogo") e vai para o fim: a escolha é a primeira não barrada (em geral um script).

    O catálogo conta uma vez por execução do passo, como o teto (catalogo_passo soma os esquemas de cada execução), e o
    custo por turno multiplica pelos turnos medianos."""
    out = []
    for f in fs:
        if f["forma"] in FORMAS_MCP:
            tokens = catalogo_tokens * (passo or {}).get("turnos_p50", 0) * (passo or {}).get("execucoes_mes", 0)
            custo = _v(tokens * PRECO_PREFIXO, 0)
            cabe = (teto["atual"] + catalogo_tokens <= teto["teto"]) if teto and teto.get("teto") else None
            f = {**f, "mcp": True, "tokens_catalogo_mes": round(tokens), "custo_catalogo_mes": round(custo, 3),
                 "v_liquido_mes": round(f["v_mes"] - custo, 3), "cabe_no_catalogo": cabe}
            if cabe is False:
                f["barrada"] = "teto_catalogo"
        else:
            f = {**f, "mcp": False, "custo_catalogo_mes": 0.0, "v_liquido_mes": f["v_mes"]}
        out.append(f)
    return sorted(out, key=lambda x: ("barrada" in x, -x["v_liquido_mes"], x["mcp"]))


def propor(execucoes: list[dict[str, Any]], dias: int, catalogo_tokens: float = CATALOGO_TOKENS,
           tetos: dict[str, dict[str, float]] | None = None) -> dict[str, Any]:
    """As propostas da forja, da que mais rende à que menos pelo ganho líquido do catálogo: uma por assinatura (a melhor
    forma) e as macros. Pura: `tetos` é o catálogo de cada passo ({"atual", "teto"}), quando há medida."""
    meses = dias / 30
    agg = agregar(execucoes)
    por_passo = passos(execucoes, meses)
    props, barradas = [], []
    for sig, a in agg.items():
        pp = por_passo.get(a["passo"]) or {}
        fs = liquido(formas({**a, "sig": sig}, meses, pp.get("contexto_p50")), pp, catalogo_tokens,
                     (tetos or {}).get(a["passo"]))
        livres = [f for f in fs if "barrada" not in f]
        barradas += [{"assinatura": sig, "forma": f["forma"], "v_liquido_mes": f["v_liquido_mes"]}
                     for f in fs if "barrada" in f and f["v_liquido_mes"] * 12 >= CUSTO_FORJA]
        if livres and livres[0]["v_liquido_mes"] * 12 >= CUSTO_FORJA:
            props.append({"assinatura": sig, **{k: a[k] for k in ("jobs", "chamadas", "passo", "s_p50", "medidas")},
                          "escolhida": livres[0]["forma"], "formas": fs, "_v": livres[0]["v_liquido_mes"]})
    for n in (2, 3):
        for g, c in sequencias(execucoes, n).items():
            if c["jobs"] < MIN_JOBS_MACRO:
                continue
            passo = agg[g[0]]["passo"] if g[0] in agg else None
            pp = por_passo.get(passo or "") or {}
            tokens = (n - 1) * turno_tokens(pp.get("contexto_p50")) * c["vezes"] / meses
            fs = liquido([{"forma": "macro", "fonte": FRACAO["macro"][1], "fracao": 1.0, "v_mes": round(_v(tokens, 0), 3),
                           "tokens_mes": round(tokens), "horas_mes": 0.0, "capacidade_mes": {}}],
                         pp, catalogo_tokens, (tetos or {}).get(passo or ""))
            if fs[0]["v_liquido_mes"] * 12 < CUSTO_FORJA:
                continue
            if "barrada" in fs[0]:
                barradas.append({"assinatura": " → ".join(g), "forma": "macro", "v_liquido_mes": fs[0]["v_liquido_mes"]})
                continue
            props.append({"assinatura": " → ".join(g), "jobs": c["jobs"], "chamadas": c["vezes"], "passo": passo,
                          "escolhida": "macro", "formas": fs, "_v": fs[0]["v_liquido_mes"]})
    props.sort(key=lambda p: -p["_v"])
    for p in props:
        del p["_v"]
    barradas.sort(key=lambda b: -b["v_liquido_mes"])
    return {"execucoes": len(execucoes), "assinaturas": len(agg), "dias": dias, "catalogo_tokens": round(catalogo_tokens),
            "medidas": sum(1 for ex in execucoes if ex.get("serie")), "propostas": props[:40],
            "barradas_pelo_teto": barradas[:20]}


# ------------------------------------------------------------------ o registro

def execucoes(repo: str | None, dias: int, limite: int = EXECUCOES) -> list[dict[str, Any]]:
    rows = db.q("""
        SELECT r.job_id, r.step, r.turns, r.cache_read_tokens, r.data->'events' AS events, t.result->'medida'->'serie' AS serie
        FROM agent_runs r JOIN jobs j ON j.id = r.job_id
        LEFT JOIN tasks t ON t.job_id = r.job_id AND t.key = r.step
        WHERE r.created_at > now() - make_interval(days => %s) AND (%s::text IS NULL OR j.repo = %s)
          AND jsonb_typeof(r.data->'events') = 'array'
        ORDER BY r.id DESC LIMIT %s""", dias, repo, repo, limite)
    out = []
    for r in rows:
        serie = r["serie"] if isinstance(r["serie"], list) else []
        cs = chamadas(r["events"], serie)
        if cs:
            out.append({"job": r["job_id"], "passo": str(r["step"]).split("-")[0], "chamadas": cs, "serie": bool(serie),
                        "turnos": r.get("turns"), "cache_lido": r.get("cache_read_tokens")})
    return out


@router.get("/api/esteira/forja")
def api_forja(repo: str | None = None, dias: int = 30) -> dict[str, Any]:
    dias = max(1, min(dias, 180))
    from statistics import median
    from . import estimadores, registro
    toks = list(estimadores.tokens_catalogo().values())
    tetos = {}
    for passo in ("plan", "code", "fix", "critique"):
        t, atual = estimadores.catalogo_passo(passo), registro.quantil("catalogo_passo", [passo], 0.5)
        if t and atual:
            tetos[passo] = {"atual": atual[0], "teto": t["valor"]}
    return {"repo": repo, **propor(execucoes(repo, dias), dias, median(toks) if toks else CATALOGO_TOKENS, tetos)}
