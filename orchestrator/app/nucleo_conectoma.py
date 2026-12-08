"""O conectoma da esteira: o grafo real dos passos, medido nos jobs, e o que uma mudança do núcleo fez com ele.

Nada aqui é desenho de intenção. Cada nó é um passo que rodou de verdade (tasks.step: plan, code, gates, fix, critique...)
mais o fim do job (entregue, falhou, recusado, aberto); cada aresta é a passagem de um passo ao seguinte no mesmo job, na
ordem em que os passos foram criados. A espessura é quantas vezes, por job, o caminho foi percorrido; o nó traz o tempo e o
custo médios por job. As voltas (gates → fix → gates) aparecem como o ciclo que são.

O impacto de uma mudança (uma linha do histórico do núcleo, nucleo_fluxo.py) compara dois conectomas do mesmo escopo:

    intercalado   a mudança da esteira nova em guarda: os itens com e sem ela, no mesmo período (o par mais limpo)
    antes/depois  o resto: os jobs da janela antes da mudança contra os da janela depois

e diz, aresta a aresta e nó a nó, o que engrossou, o que afinou e o que sumiu, com o número de jobs de cada lado.

A distância entre os nós é funcional, como num conectoma: o caminho mais usado é o mais curto (comprimento 1/uso por job),
e a disposição (disposicao) aproxima os nós pelo uso, com os mais importantes no meio. Daí saem as medidas da organização
(organico), que a mudança boa deve melhorar:

    eficiencia_global   a média de 1/distância entre todos os pares (Latora e Marchiori), só pelas arestas que avançam:
                        sobe quando a esteira chega de um passo a outro por caminhos mais usados, sem contar as voltas
    caminho_entrega     o caminho mais curto do início à entrega, e o comprimento dele
    custo_fiacao        a soma de uso × distância na disposição: o quanto o tráfego anda longe; menor é mais organizado
    voltas              o uso por job das arestas de volta (gates → fix → gates): o tráfego que não avança
    centrais            os nós com mais tráfego, os que a disposição põe no centro

    GET /api/esteira/nucleo/conectoma?projeto=&repo=&dias=30
    GET /api/esteira/nucleo/historico/{id}/impacto?dias=14
"""

from __future__ import annotations

import heapq
import math
from typing import Any

from fastapi import APIRouter, HTTPException

from . import db

router = APIRouter()

INICIO = "início"
FINS = {"entregue", "falhou", "recusado", "aberto"}


def fim(job: dict) -> str:
    if job.get("delivered"):
        return "entregue"
    if job.get("status") == "rejected":
        return "recusado"
    if job.get("status") in ("gates_failed", "failed", "cancelled"):
        return "falhou"
    return "aberto"


def passo(t: dict, job: dict | None = None) -> str:
    """O nó de uma task. O merge ganha nós próprios, porque organizar o merge foi dos maiores ganhos do DW3 (grafo_entrega):
    o ensaio na espera da vez (deliver-ensaio-N), a atualização com a principal (deliver-atualizar-N), os gates sobre a
    principal juntada (gates-ensaio-N, gates-atualizar-N) e o job que resolve um conflito (projetos_conducao)."""
    chave = str(t.get("key") or "")
    if chave.startswith("deliver-ensaio"):
        return "ensaio_merge"
    if chave.startswith("deliver-atualizar"):
        return "atualizar_principal"
    if chave.startswith(("gates-ensaio", "gates-atualizar")):
        return "gates_juntado"
    if (job or {}).get("conflito") and t["step"] in ("plan", "code"):
        return "conflito"
    return t["step"]


def montar(jobs: list[dict], tasks: list[dict]) -> dict:
    """O conectoma de um conjunto de jobs: nós com visitas, minutos e US$ por job; arestas com passagens por job."""
    por_job: dict[int, list[dict]] = {}
    for t in sorted(tasks, key=lambda t: (t["job_id"], t["id"])):
        por_job.setdefault(t["job_id"], []).append(t)
    n = max(1, len(jobs))
    nos: dict[str, dict] = {}
    arestas: dict[tuple[str, str], int] = {}

    def no(nome: str) -> dict:
        return nos.setdefault(nome, {"id": nome, "visitas": 0, "minutos": 0.0, "usd": 0.0, "fim": nome in FINS or nome == INICIO})

    for j in jobs:
        anterior = INICIO
        no(INICIO)["visitas"] += 1
        for t in por_job.get(j["id"], []):
            nome = passo(t, j)
            x = no(nome)
            x["visitas"] += 1
            x["minutos"] += float(t.get("minutos") or 0)
            x["usd"] += float(t.get("usd") or 0)
            arestas[(anterior, nome)] = arestas.get((anterior, nome), 0) + 1
            anterior = nome
        f = fim(j)
        no(f)["visitas"] += 1
        arestas[(anterior, f)] = arestas.get((anterior, f), 0) + 1
    for x in nos.values():
        x["por_job"] = round(x["visitas"] / n, 3)
        x["minutos_por_job"] = round(x.pop("minutos") / n, 2)
        x["usd_por_job"] = round(x.pop("usd") / n, 4)
    g = {"jobs": len(jobs), "nos": sorted(nos.values(), key=lambda x: x["id"]),
         "arestas": [{"de": a, "para": b, "passagens": c, "por_job": round(c / n, 3), "volta": _volta(a, b)}
                     for (a, b), c in sorted(arestas.items())]}
    g["disposicao"] = disposicao(g)
    g["organico"] = organico(g, g["disposicao"])
    return g


def _pesos(g: dict, so_avanco: bool = False) -> dict[tuple[str, str], float]:
    """O uso por job de cada par de nós, sem direção (a ida e a volta somam). so_avanco deixa as voltas de fora: o
    tráfego que não avança não encurta o caminho de ninguém."""
    w: dict[tuple[str, str], float] = {}
    for a in g["arestas"]:
        if a["de"] == a["para"] or (so_avanco and a["volta"]):
            continue
        k = tuple(sorted((a["de"], a["para"])))
        w[k] = w.get(k, 0.0) + float(a["por_job"] or 0)
    return w


def _menores(nos: list[str], w: dict[tuple[str, str], float], origem: str) -> tuple[dict[str, float], dict[str, str]]:
    viz: dict[str, list[tuple[str, float]]] = {n: [] for n in nos}
    for (a, b), x in w.items():
        if x > 0:
            viz[a].append((b, 1 / x))
            viz[b].append((a, 1 / x))
    dist, pai, fila = {origem: 0.0}, {}, [(0.0, origem)]
    while fila:
        d, n = heapq.heappop(fila)
        if d > dist.get(n, math.inf):
            continue
        for m, c in viz.get(n, []):
            if d + c < dist.get(m, math.inf):
                dist[m], pai[m] = d + c, n
                heapq.heappush(fila, (d + c, m))
    return dist, pai


def disposicao(g: dict, iteracoes: int = 300) -> dict[str, tuple[float, float]]:
    """Onde cada nó fica, em [0, 1]²: força (Fruchterman-Reingold) com a atração pelo uso, determinística (começa num
    círculo na ordem dos nomes). Os nós mais usados puxam os vizinhos e ficam no meio."""
    nos = [n["id"] for n in g["nos"]]
    if not nos:
        return {}
    w = _pesos(g)
    k = 1 / math.sqrt(len(nos))
    pos = {n: [0.5 + 0.45 * math.cos(2 * math.pi * i / len(nos)), 0.5 + 0.45 * math.sin(2 * math.pi * i / len(nos))]
           for i, n in enumerate(sorted(nos))}
    t = 0.1
    for _ in range(iteracoes):
        d = {n: [0.0, 0.0] for n in nos}
        for i, a in enumerate(nos):
            for b in nos[i + 1:]:
                dx, dy = pos[a][0] - pos[b][0], pos[a][1] - pos[b][1]
                r = max(math.hypot(dx, dy), 1e-4)
                f = k * k / r - w.get(tuple(sorted((a, b))), 0.0) * r * r / k
                d[a][0] += dx / r * f
                d[a][1] += dy / r * f
                d[b][0] -= dx / r * f
                d[b][1] -= dy / r * f
        for n in nos:
            r = max(math.hypot(*d[n]), 1e-9)
            pos[n][0] += d[n][0] / r * min(r, t)
            pos[n][1] += d[n][1] / r * min(r, t)
        t *= 0.985
    xs, ys = [p[0] for p in pos.values()], [p[1] for p in pos.values()]
    ex, ey = (max(xs) - min(xs)) or 1, (max(ys) - min(ys)) or 1
    return {n: (round((p[0] - min(xs)) / ex, 4), round((p[1] - min(ys)) / ey, 4)) for n, p in pos.items()}


def organico(g: dict, pos: dict[str, tuple[float, float]] | None = None) -> dict:
    """As medidas da organização do conectoma (ver o topo do módulo)."""
    nos = [n["id"] for n in g["nos"]]
    w, avanco = _pesos(g), _pesos(g, so_avanco=True)
    pos = pos if pos is not None else disposicao(g)
    soma, pares = 0.0, 0
    for a in nos:
        dist, _ = _menores(nos, avanco, a)
        for b in nos:
            if b != a:
                pares += 1
                soma += 1 / dist[b] if b in dist and dist[b] > 0 else 0.0
    dist, pai = _menores(nos, avanco, INICIO) if INICIO in nos else ({}, {})
    caminho = []
    if "entregue" in dist:
        n = "entregue"
        while n != INICIO:
            caminho.append(n)
            n = pai[n]
        caminho = [INICIO] + caminho[::-1]
    fiacao = sum(x * math.dist(pos[a], pos[b]) for (a, b), x in w.items() if a in pos and b in pos)
    grau: dict[str, float] = {}
    for (a, b), x in w.items():
        grau[a] = grau.get(a, 0.0) + x
        grau[b] = grau.get(b, 0.0) + x
    return {"eficiencia_global": round(soma / pares, 4) if pares else 0.0,
            "caminho_entrega": {"nos": caminho, "comprimento": round(dist["entregue"], 4) if "entregue" in dist else None},
            "custo_fiacao": round(fiacao, 4), "voltas": round(sum(a["por_job"] for a in g["arestas"] if a["volta"]), 3),
            "centrais": [n for n, _ in sorted(grau.items(), key=lambda x: -x[1])[:4]]}


def _volta(a: str, b: str) -> bool:
    return (a, b) in {("gates", "fix"), ("critique", "fix"), ("fix", "gates"), ("auditoria", "fix"), ("fix", "plan"),
                      ("gates_juntado", "fix"), ("atualizar_principal", "atualizar_principal"),
                      ("gates_juntado", "atualizar_principal")} or a == b


def diferenca(antes: dict, depois: dict) -> dict:
    """Aresta a aresta e nó a nó: o que engrossou, afinou, apareceu ou sumiu (por job, para os lados serem comparáveis)."""
    def mapa(g: dict, chave) -> dict:
        return {chave(x): x for x in g["arestas"]} if chave else {}
    ea, ed = mapa(antes, lambda x: (x["de"], x["para"])), mapa(depois, lambda x: (x["de"], x["para"]))
    arestas = []
    for k in sorted(set(ea) | set(ed)):
        a, d = (ea.get(k) or {}).get("por_job", 0.0), (ed.get(k) or {}).get("por_job", 0.0)
        arestas.append({"de": k[0], "para": k[1], "antes": a, "depois": d, "diferenca": round(d - a, 3),
                        "estado": "apareceu" if not a and d else "sumiu" if a and not d else
                        "engrossou" if d > a * 1.1 + 0.01 else "afinou" if d < a * 0.9 - 0.01 else "igual",
                        "volta": _volta(*k)})
    na, nd = {x["id"]: x for x in antes["nos"]}, {x["id"]: x for x in depois["nos"]}
    nos = []
    for k in sorted(set(na) | set(nd)):
        a, d = na.get(k) or {}, nd.get(k) or {}
        nos.append({"id": k, "fim": k in FINS or k == INICIO, **{f"{m}_{lado}": (x.get(m) or 0) for m in ("por_job", "minutos_por_job", "usd_por_job")
                                                                 for lado, x in (("antes", a), ("depois", d))}})
    voltas = (round(sum(x["antes"] for x in arestas if x["volta"]), 3), round(sum(x["depois"] for x in arestas if x["volta"]), 3))
    tot = {m: (round(sum(x[f"{m}_antes"] for x in nos), 3), round(sum(x[f"{m}_depois"] for x in nos), 3))
           for m in ("minutos_por_job", "usd_por_job")}
    ent = lambda g: next((x["por_job"] for x in g["nos"] if x["id"] == "entregue"), 0.0)  # noqa: E731
    # Uma disposição só para os dois lados (pelo maior uso de cada aresta), para a mudança aparecer no mesmo mapa; as
    # medidas de cada lado são na disposição dele.
    junto = {"nos": [{"id": x["id"]} for x in nos],
             "arestas": [{"de": x["de"], "para": x["para"], "por_job": max(x["antes"], x["depois"]), "volta": x["volta"]} for x in arestas]}
    oa, od = antes.get("organico") or organico(antes), depois.get("organico") or organico(depois)
    org = {m: (oa[m], od[m]) for m in ("eficiencia_global", "custo_fiacao", "voltas")}
    org["caminho_entrega"] = (oa["caminho_entrega"], od["caminho_entrega"])
    org["centrais"] = (oa["centrais"], od["centrais"])
    return {"jobs": {"antes": antes["jobs"], "depois": depois["jobs"]}, "arestas": arestas, "nos": nos,
            "disposicao": disposicao(junto), "organico": org,
            "resumo": {"voltas_por_job": voltas, "minutos_por_job": tot["minutos_por_job"], "usd_por_job": tot["usd_por_job"],
                       "entregue_por_job": (ent(antes), ent(depois))}}


# ------------------------------------------------------------------ do banco

def _jobs(where: str, *args: Any) -> list[dict]:
    from . import condutancia as cd
    return db.q(f"""SELECT j.id, j.status, j.result ? 'delivery' AS delivered, j.ticket->>'item' AS item, j.created_at,
                           j.ticket ? 'resolver_conflito' AS conflito
                    FROM jobs j WHERE coalesce(j.ticket->>'kind', '') <> ALL(%s) AND {where}
                    ORDER BY j.id DESC LIMIT 600""", list(cd.FORA), *args)


def _tasks(ids: list[int]) -> list[dict]:
    if not ids:
        return []
    return db.q("""SELECT t.id, t.job_id, t.key, t.step, extract(epoch FROM (t.finished_at - coalesce(t.claimed_at, t.created_at))) / 60 AS minutos,
                          (SELECT sum(r.cost_usd) FROM agent_runs r WHERE r.task_id = t.id)::float AS usd
                   FROM tasks t WHERE t.job_id = ANY(%s)""", ids)


def _escopo(projeto: str | None, repo: str | None) -> tuple[str, list]:
    if projeto:
        return "j.ticket->>'kind' = 'projeto' AND j.ticket->>'projeto' = %s", [str(projeto)]
    if repo:
        return "j.repo = %s", [repo]
    return "TRUE", []


def conectoma(projeto: str | None = None, repo: str | None = None, dias: int = 30) -> dict:
    w, a = _escopo(projeto, repo)
    jobs = _jobs(f"{w} AND j.created_at > now() - make_interval(days => %s)", *a, dias)
    return {"projeto": projeto, "repo": repo, "dias": dias, **montar(jobs, _tasks([j["id"] for j in jobs]))}


@router.get("/api/esteira/nucleo/conectoma")
def api_conectoma(projeto: str | None = None, repo: str | None = None, dias: int = 30) -> dict:
    return conectoma(projeto, repo, max(1, min(dias, 365)))


@router.get("/api/esteira/nucleo/historico/{hid}/impacto")
def api_impacto(hid: int, dias: int = 14) -> dict:
    """O conectoma com e sem a mudança da linha: intercalado quando é a esteira nova em guarda, senão antes e depois."""
    from . import nucleo_esteira
    linha = db.one("SELECT id, alvo, de, para, em FROM nucleo_historico WHERE id = %s", hid)
    if not linha:
        raise HTTPException(404, "linha do histórico não encontrada")
    dias = max(1, min(dias, 90))
    alvo = linha["alvo"]
    projeto = alvo.rsplit("@", 1)[1] if alvo.startswith("esteira:") and "@" in alvo else None
    repo = alvo.rsplit("@", 1)[1] if alvo.startswith(("trajeto:", "forja:")) and "@" in alvo else None
    w, a = _escopo(projeto, repo)
    nome = alvo[len("esteira:"):].rsplit("@", 1)[0] if projeto else None
    if projeto and linha["para"] == "guarda" and nome not in nucleo_esteira.DE_PROJETO:
        jobs = _jobs(f"{w} AND j.created_at >= %s AND j.created_at < %s + make_interval(days => %s)", *a, linha["em"], linha["em"], dias)
        com = [j for j in jobs if nucleo_esteira.intercalado(j["item"])]
        sem = [j for j in jobs if not nucleo_esteira.intercalado(j["item"])]
        modo, lado_a, lado_b = "intercalado", sem, com
    else:
        lado_a = _jobs(f"{w} AND j.created_at < %s AND j.created_at >= %s - make_interval(days => %s)", *a, linha["em"], linha["em"], dias)
        lado_b = _jobs(f"{w} AND j.created_at >= %s AND j.created_at < %s + make_interval(days => %s)", *a, linha["em"], linha["em"], dias)
        modo = "antes_depois"
    tasks = _tasks([j["id"] for j in lado_a + lado_b])
    return {"linha": hid, "alvo": alvo, "modo": modo, "dias": dias,
            **diferenca(montar(lado_a, tasks), montar(lado_b, tasks))}
