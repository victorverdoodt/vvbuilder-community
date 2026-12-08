"""A condutância dos trajetos, em sombra: por projeto e nível, que trajeto da esteira (sintetico_trajetos.py) a rede do
Physarum engrossaria. Não muda nenhum job; diz qual escolheria e qual receberia o fio de exploração.

O fluxo de cada tubo é a moeda única da esteira, a mesma do sintético e do replay:

    V = entrega − (US$ · LAMBDA_USD + horas · LAMBDA_H) / PESO − ERRADA_FATOR · entrega errada    (entrega.normalizado:
        a entrega vale tudo, e o custo só desempata)

Três fontes, do mais fraco ao mais forte:

    sintético   o V médio do trajeto nos tipos do nível (Z1–Z2 simples, Z3–Z6 média, Z7–Z9 complexa, Z10–Z12 máxima),
                com PESO_SINTETICO pseudo-observações: é o prior, a pesquisa documentada medida de graça
    benchmark   as rodadas da campanha (contexto/bracos.py) com braço "trajeto:<nome>" ou "base" (o hoje): V pelo
                resultado do caso, o US$ e o tempo da combinação
    produção    os jobs do projeto, cada um no trajeto que seguiu de fato (o plano e os mecanismos do passo code); hoje
                quase todos seguem "hoje", e é o piso de exploração que traz os outros quando a guarda ligar

Cada observação pesa 0,5^(idade/MEIA_VIDA_DIAS): o tubo que parou de provar afina. A nota é a média ponderada de V; o
escolhido é o de maior nota; o fio de exploração vai para o de menos peso fora o escolhido. Homeostase: os tetos de
custo e tempo do painel continuam valendo por cima de qualquer escolha.

    GET /api/esteira/trajetos/condutancia?repo=dono/r[&mistura=uniforme]
"""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter

from . import condutancia as cd
from . import db, decisoes_replay as dr
from . import sintetico_trajetos as st

router = APIRouter()

PESO_SINTETICO = 3.0
MEIA_VIDA_DIAS = cd.MEIA_VIDA_DIAS
JANELA_DIAS = cd.JANELA_DIAS
NIVEL_DOS_TIPOS = {"simples": ("Z1", "Z2"), "media": ("Z3", "Z4", "Z5", "Z6"), "complexa": ("Z7", "Z8", "Z9"),
                   "maxima": ("Z10", "Z11", "Z12")}
BENCH_ACERTO = {"acertou": (1.0, False), "barrada": (0.5, False), "nao_corrigiu": (0.0, False), "entrega_errada": (0.0, True)}


def valor(entrega: float, usd: float | None, horas: float | None, errada: bool = False, repo: str | None = None,
          nivel: str | None = None) -> float:
    """A moeda única com a entrega pesada pelo repositório e nível, em entregas equivalentes (entrega.normalizado): a
    frota soma repositórios de pesos diferentes sem que o de peso maior infle o prior dos outros."""
    from . import entrega as en
    return en.normalizado(entrega, usd, horas, errada, repo, nivel)


def priores(mistura: str = "uniforme", tarefas: int = 120, sementes: int = 2) -> dict[str, dict[str, float]]:
    """nível → trajeto → V médio no sintético (com tokens), dos tipos do nível que a mistura tem."""
    r = st.rodar(mistura, "regra", tarefas, sementes)
    out: dict[str, dict[str, float]] = {}
    for nivel, tipos in NIVEL_DOS_TIPOS.items():
        for nome, a in r["receitas"].items():
            vs = [a["por_tipo"][z] for z in tipos if z in a["por_tipo"]]
            if vs:
                out.setdefault(nivel, {})[nome] = round(sum(vs) / len(vs), 4)
    return out


def trajeto_do_job(plano: bool, mec: dict | None) -> str:
    """O trajeto que o job seguiu: o do catálogo com o mesmo plano e os mesmos mecanismos ligáveis; senão, "hoje"."""
    ligados = {k for k, v in (mec or {}).items() if v and k in set(filter(None, st.CHAVE.values()))}
    for t in st.TRAJETOS:
        chaves = {st.CHAVE[m] for m in t.mecanismos if st.CHAVE.get(m)}
        if t.nome != "hoje" and chaves and chaves == ligados and (t.forma.get("plan", True) == plano):
            return t.nome
    return "hoje"


def _producao(repo: str | None, dias: int) -> list[dict]:
    rows = db.q("""
        SELECT j.id, j.status, j.retries, j.repo, j.result ? 'delivery' AS delivered, j.result ? 'errada' AS errada, j.result->'rotas'->'code'->>'nivel' AS nivel,
               j.result ? 'plan' AS plano, extract(epoch FROM j.updated_at) AS em,
               extract(epoch FROM j.created_at) AS decidido_em,
               greatest(jsonb_array_length(coalesce(j.result->'gate_history', '[]')) - 1, 0) AS fixes,
               (SELECT sum(r.cost_usd) FROM agent_runs r WHERE r.job_id = j.id)::float AS custo,
               (SELECT sum(extract(epoch FROM t.finished_at - t.claimed_at)) FROM tasks t WHERE t.job_id = j.id
                  AND t.finished_at IS NOT NULL AND t.claimed_at IS NOT NULL)::float / 3600 AS horas,
               (SELECT t.payload->'mecanismos' FROM tasks t WHERE t.job_id = j.id AND t.key = 'code') AS mec
        FROM jobs j
        WHERE j.created_at > now() - make_interval(days => %s) AND (%s::text IS NULL OR j.repo = %s)
          AND (j.result ? 'delivery' OR j.status IN ('rejected', 'gates_failed'))
          AND coalesce(j.ticket->>'kind', '') <> ALL(%s)""", dias, repo, repo, list(cd.FORA))
    out = []
    for r in rows:
        e = cd.resultado(bool(r["delivered"]), r["status"], int(r["fixes"] or 0), int(r["retries"] or 0), bool(r.get("errada")))
        if e is None:
            continue
        out.append({"origem": "producao", "trajeto": trajeto_do_job(bool(r["plano"]), r["mec"]), "nivel": r["nivel"] or "media",
                    "v": valor(e, r["custo"], r["horas"], repo=r["repo"], nivel=r["nivel"]), "em": float(r["em"] or 0), "job": r["id"], "repo": r["repo"],
                    "decidido_em": float(r.get("decidido_em") or r["em"] or 0)})
    return out


def _benchmark(dias: int) -> list[dict]:
    rows = db.q("""
        SELECT b.job_id, b.outcome, (b.metrics->>'cost_usd')::float AS custo, (b.metrics->>'wall_s')::float / 3600 AS horas,
               extract(epoch FROM b.finished_at) AS em, extract(epoch FROM coalesce(b.started_at, b.finished_at)) AS decidido_em,
               r.config->>'braco' AS braco, j.result->'rotas'->'code'->>'nivel' AS nivel
        FROM bench_results b JOIN bench_runs r ON r.id = b.run_id LEFT JOIN jobs j ON j.id = b.job_id
        WHERE b.status = 'done' AND b.outcome = ANY(%s) AND r.config ? 'campanha' AND b.finished_at > now() - make_interval(days => %s)""",
                list(BENCH_ACERTO), dias)
    out = []
    for r in rows:
        braco = r["braco"] or ""
        nome = "hoje" if braco == "base" else braco.removeprefix("trajeto:") if braco.startswith("trajeto:") else None
        if nome is None:
            continue
        e, errada = BENCH_ACERTO[r["outcome"]]
        out.append({"origem": "benchmark", "trajeto": nome, "nivel": r["nivel"], "v": valor(e, r["custo"], r["horas"], errada, nivel=r["nivel"]),
                    "em": float(r["em"] or 0), "job": r["job_id"],
                    "decidido_em": float(r.get("decidido_em") or r["em"] or 0)})
    return out


def conta(prior: dict[str, float], obs: list[dict], nivel: str, agora: float) -> dict[str, Any]:
    """Por trajeto: o peso de cada fonte, a nota (média ponderada de V com o prior) e a escolha. Pura."""
    linhas = []
    for nome in [t.nome for t in st.TRAJETOS if t.nome in prior]:
        soma, w_total = PESO_SINTETICO * prior[nome], PESO_SINTETICO
        n = {"benchmark": 0, "producao": 0}
        for o in obs:
            if o["trajeto"] != nome or (o["nivel"] is not None and o["nivel"] != nivel):
                continue
            w = 0.5 ** (max(agora - o["em"], 0) / 86400 / MEIA_VIDA_DIAS)
            soma += w * o["v"]
            w_total += w
            n[o["origem"]] += 1
        linhas.append({"trajeto": nome, "prior": prior[nome], **n, "peso": round(w_total - PESO_SINTETICO, 2),
                       "nota": round(soma / w_total, 4)})
    if not linhas:
        return {"nivel": nivel, "trajetos": []}
    escolhido = max(linhas, key=lambda x: (x["nota"], x["trajeto"] == "hoje"))
    outros = [x for x in linhas if x["trajeto"] != escolhido["trajeto"]]
    return {"nivel": nivel, "hoje": "hoje", "escolheria": escolhido["trajeto"], "pelo_prior": escolhido["peso"] == 0,
            "explora": min(outros, key=lambda x: (x["peso"], -x["nota"]))["trajeto"] if outros else None,
            "trajetos": sorted(linhas, key=lambda x: -x["nota"])}


@router.get("/api/esteira/trajetos/condutancia")
def api_condutancia(repo: str | None = None, mistura: str = "uniforme", dias: int = JANELA_DIAS) -> dict[str, Any]:
    pri = priores(mistura)
    obs = _producao(repo, dias) + _benchmark(dias)
    agora = time.time()
    return {"repo": repo, "mistura": mistura, "observacoes": len(obs),
            "niveis": [conta(pri[n], obs, n, agora) for n in NIVEL_DOS_TIPOS if n in pri]}
