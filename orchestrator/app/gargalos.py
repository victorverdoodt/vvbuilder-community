"""Gargalos da esteira: onde o job espera, onde a máquina trabalha e onde se refaz trabalho, por repositório e por passo.

Como numa linha de produção (ou no Factorio): a esteira entrega no ritmo do passo mais carregado, e mexer em qualquer
outro não adianta. Aqui só se mede e se recomenda; quem muda alguma coisa são os reguladores de cada recurso (o ajuste de
CPUs do worker, a condutância do roteador, o autoajuste das regras), cada um com a sua prova.

Por passo (plan, code, fix, gates, critique, ...), na janela, a partir da tabela tasks:

    passos       quantos terminaram (ok ou falha); os em fila ou rodando contam à parte
    fila         do pedido ao claim (o passo esperou uma vaga): p50, p90 e a soma em horas
    servico      do claim ao fim (a máquina trabalhou): p50, p90 e a soma em horas
    paralelo     o pico de passos daquele tipo rodando ao mesmo tempo: a capacidade que se viu
    ocupacao     a soma do serviço sobre (janela × paralelo): perto de 1, o passo não tem folga
    retrabalho   a fração do serviço que foi correção (fix-N) ou gates de novo depois de uma correção

O gargalo é o passo com mais horas de fila: é onde o trabalho se acumula na entrada. Sem fila em lugar nenhum, a esteira
não tem gargalo de capacidade, e o que pesa é o serviço (o passo mais lento) ou o retrabalho.

Por repositório, os três eixos do resultado: qualidade (entregues sobre decididos), custo por entrega (agent_runs) e o
tempo até o fim (p50 do lead time do job: da criação ao último passo). É o que um regulador quer melhorar ao mesmo tempo.

As recomendações cruzam o gargalo com a carga das máquinas (heartbeat do worker): fila com a máquina folgada pede mais
vagas na faixa; fila com a máquina cheia pede mais máquina; serviço longo nos gates pede o ajuste de CPUs; retrabalho
alto pede o autoajuste. GET /api/esteira/gargalos?dias=7&repo=<nome>.
"""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter

from . import db

router = APIRouter()

JANELA_DIAS = 7
# Fila que conta como gargalo: o passo esperou, somando, pelo menos isto na janela.
FILA_MIN_H = 0.5
OCUPACAO_ALTA = 0.8
RETRABALHO_ALTO = 0.3
CARGA_ALTA = 0.85
# Ticket que não é trabalho da esteira para quem desenvolve.
FORA = ("benchmark", "bench", "externo", "autoajuste")


def _p(valores: list[float], q: float) -> float | None:
    v = sorted(x for x in valores if x is not None)
    if not v:
        return None
    i = min(len(v) - 1, max(0, round(q * (len(v) - 1))))
    return v[i]


def _passo(key: str, step: str) -> tuple[str, int]:
    """("fix", 2) para fix-2; os gates numerados pela rodada (gates-1, gates-2); o resto pelo step."""
    base, _, n = str(key).partition("-")
    return (step or base), int(n) if n.isdigit() else 0


def pico(intervalos: list[tuple[float, float]]) -> int:
    """O maior número de intervalos [início, fim) abertos ao mesmo tempo."""
    eventos = sorted([(a, 1) for a, _ in intervalos] + [(b, -1) for _, b in intervalos])
    atual = maior = 0
    for _, d in eventos:
        atual += d
        maior = max(maior, atual)
    return maior


def por_passo(tasks: list[dict], janela_s: float, agora: float | None = None) -> list[dict]:
    """tasks: {step, key, status, criado, inicio, fim} com os instantes em segundos (None quando não houve). agora: o
    passo que ainda espera conta a fila até este instante."""
    grupos: dict[str, list[dict]] = {}
    for t in tasks:
        nome, _ = _passo(t["key"], t["step"])
        grupos.setdefault(nome, []).append(t)
    out = []
    for nome, ts in grupos.items():
        feitos = [t for t in ts if t.get("fim") is not None and t.get("inicio") is not None]
        fila = [t["inicio"] - t["criado"] for t in ts if t.get("inicio") is not None and t.get("criado") is not None]
        # O que ainda espera conta a fila até agora (fim da janela).
        esperando = [t for t in ts if t.get("inicio") is None and t.get("status") == "queued"]
        if agora is not None:
            fila += [agora - t["criado"] for t in esperando if t.get("criado") is not None]
        servico = [t["fim"] - t["inicio"] for t in feitos]
        paralelo = pico([(t["inicio"], t["fim"]) for t in feitos]) or (1 if feitos else 0)
        soma_servico = sum(servico)
        re = sum(t["fim"] - t["inicio"] for t in feitos if t["step"] == "fix" or (t["step"] == "gates" and _passo(t["key"], t["step"])[1] > 1))
        out.append({"passo": nome, "passos": len(feitos), "falhas": sum(1 for t in feitos if t.get("status") == "failed"),
                    "na_fila": len(esperando), "rodando": sum(1 for t in ts if t.get("inicio") is not None and t.get("fim") is None),
                    "fila_p50_s": _p(fila, 0.5), "fila_p90_s": _p(fila, 0.9), "fila_h": round(sum(fila) / 3600, 2),
                    "servico_p50_s": _p(servico, 0.5), "servico_p90_s": _p(servico, 0.9), "servico_h": round(soma_servico / 3600, 2),
                    "paralelo": paralelo, "ocupacao": round(soma_servico / (janela_s * paralelo), 3) if paralelo and janela_s else None,
                    "retrabalho": round(re / soma_servico, 3) if soma_servico else None})
    return sorted(out, key=lambda x: (-x["fila_h"], -x["servico_h"]))


def gargalo(passos: list[dict]) -> dict:
    """O passo onde o trabalho se acumula; sem fila relevante, o que mais pesa no serviço, e o retrabalho."""
    com_fila = [p for p in passos if p["fila_h"] >= FILA_MIN_H]
    if com_fila:
        p = max(com_fila, key=lambda x: x["fila_h"])
        return {"tipo": "fila", "passo": p["passo"], "horas": p["fila_h"],
                "porque": f"{p['passo']} esperou {p['fila_h']} h por uma vaga na janela (p90 {_fmt(p['fila_p90_s'])})"}
    if not passos:
        return {"tipo": "nenhum", "passo": None, "horas": 0, "porque": "nenhum passo na janela"}
    p = max(passos, key=lambda x: x["servico_h"])
    return {"tipo": "servico", "passo": p["passo"], "horas": p["servico_h"],
            "porque": f"sem fila relevante; {p['passo']} é o que mais ocupa a máquina ({p['servico_h']} h, p50 {_fmt(p['servico_p50_s'])})"}


def _fmt(s: float | None) -> str:
    if s is None:
        return "-"
    return f"{s / 60:.0f} min" if s >= 60 else f"{s:.0f} s"


def carga_das_maquinas(workers: list[dict]) -> float | None:
    """A carga média das máquinas no ar (load1 / CPUs), do heartbeat; None sem dado."""
    fracoes = []
    for w in workers:
        c = (w.get("info") or {}).get("carga") or {}
        if c.get("load1") is not None and c.get("cpus"):
            fracoes.append(float(c["load1"]) / float(c["cpus"]))
    return round(sum(fracoes) / len(fracoes), 3) if fracoes else None


def recomendacoes(passos: list[dict], g: dict, carga: float | None) -> list[dict]:
    out = []
    p = next((x for x in passos if x["passo"] == g.get("passo")), None)
    if g["tipo"] == "fila" and p:
        if carga is not None and carga >= CARGA_ALTA:
            out.append({"alvo": p["passo"], "regulador": "maquinas", "texto": f"{p['passo']} espera vaga e as máquinas estão cheias "
                        f"(carga {carga:.0%}): falta máquina, ou um passo mais leve na frente"})
        else:
            out.append({"alvo": p["passo"], "regulador": "vagas", "texto": f"{p['passo']} espera vaga com a máquina "
                        + (f"a {carga:.0%}" if carga is not None else "sem carga medida") + ": mais vagas na faixa dele (WORKER_LANES)"})
    for x in passos:
        if x["passo"] == "gates" and x["ocupacao"] is not None and x["ocupacao"] >= OCUPACAO_ALTA:
            out.append({"alvo": "gates", "regulador": "cpus", "texto": f"os gates ocupam {x['ocupacao']:.0%} da capacidade: "
                        "o ajuste de CPUs do sandbox no worker é quem resolve"})
        if x["retrabalho"] is not None and x["retrabalho"] >= RETRABALHO_ALTO:
            out.append({"alvo": x["passo"], "regulador": "autoajuste", "texto": f"{x['retrabalho']:.0%} do serviço de {x['passo']} é "
                        "retrabalho (correção e gates de novo): as fraquezas do autoajuste dizem por quê"})
    return out


def por_repo(jobs: list[dict]) -> list[dict]:
    """jobs: {repo, status, entregue, custo, lead_s}. Qualidade, custo por entrega e tempo."""
    grupos: dict[str, list[dict]] = {}
    for j in jobs:
        grupos.setdefault(j["repo"], []).append(j)
    out = []
    for repo, js in grupos.items():
        decididos = [j for j in js if j["entregue"] or j["status"] in ("rejected", "gates_failed", "failed", "budget_exceeded")]
        entregues = sum(1 for j in decididos if j["entregue"])
        custo = sum(float(j.get("custo") or 0) for j in js)
        out.append({"repo": repo, "jobs": len(js), "decididos": len(decididos), "entregues": entregues,
                    "qualidade": round(entregues / len(decididos), 3) if decididos else None,
                    "custo_usd": round(custo, 4), "custo_por_entrega": round(custo / entregues, 4) if entregues else None,
                    "lead_p50_s": _p([j.get("lead_s") for j in js if j["entregue"]], 0.5)})
    return sorted(out, key=lambda x: -x["jobs"])


# ------------------------------------------------------------------ banco

def _tasks(segundos: float, repo: str | None) -> list[dict]:
    return db.q("""SELECT t.step, t.key, t.status, extract(epoch FROM t.created_at) AS criado, extract(epoch FROM t.claimed_at) AS inicio,
                          extract(epoch FROM t.finished_at) AS fim
                   FROM tasks t JOIN jobs j ON j.id = t.job_id
                   WHERE t.created_at > now() - make_interval(secs => %s) AND (%s::text IS NULL OR j.repo = %s)
                   AND coalesce(j.ticket->>'kind', '') <> ALL(%s) AND t.step <> 'oracle'""", float(segundos), repo, repo, list(FORA))


def _jobs(segundos: float, repo: str | None) -> list[dict]:
    return db.q("""SELECT j.repo, j.status, j.result ? 'delivery' AS entregue,
                          (SELECT coalesce(sum(a.cost_usd), 0) FROM agent_runs a WHERE a.job_id = j.id) AS custo,
                          (SELECT extract(epoch FROM max(t.finished_at) - j.created_at) FROM tasks t WHERE t.job_id = j.id) AS lead_s
                   FROM jobs j WHERE j.created_at > now() - make_interval(secs => %s) AND (%s::text IS NULL OR j.repo = %s)
                   AND j.agent <> 'deploy' AND coalesce(j.ticket->>'kind', '') <> ALL(%s)""", float(segundos), repo, repo, [*FORA, "log_analysis"])


def _num(rows: list[dict]) -> list[dict]:
    return [{k: (float(v) if k in ("criado", "inicio", "fim", "lead_s", "custo") and v is not None else v) for k, v in r.items()} for r in rows]


def medir(segundos: float, repo: str | None = None) -> dict[str, Any]:
    """Os gargalos dos últimos segundos: o que o endpoint mostra e o que o condutor (condutor.py) compara antes e depois."""
    passos = por_passo(_num(_tasks(segundos, repo)), segundos, time.time())
    g = gargalo(passos)
    carga = carga_das_maquinas(db.q("SELECT name, info FROM workers WHERE last_seen > now() - interval '2 minutes'"))
    return {"repo": repo, "gargalo": g, "carga_maquinas": carga, "recomendacoes": recomendacoes(passos, g, carga),
            "passos": passos, "repos": por_repo(_num(_jobs(segundos, repo)))}


@router.get("/api/esteira/gargalos")
def get_gargalos(dias: int = JANELA_DIAS, repo: str | None = None) -> dict[str, Any]:
    dias = max(1, min(dias, 90))
    return {"dias": dias, **medir(dias * 86400, repo)}
