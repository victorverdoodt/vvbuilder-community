"""Condutância das rotas do roteador, em modo sombra: quanto cada candidato de um nível entrega, quanto custa e qual o
roteador adaptativo escolheria. Não muda nenhuma escolha; o roteador (roteador.py) segue a ordem da lista.

A ideia é a do Physarum: o caminho que entrega bem engrossa, todo peso afina com o tempo e uma parte pequena do tráfego
sempre vai para o caminho fraco. Em engenharia, um bandit (Thompson Sampling com decaimento). Aqui só se mede:

    braço       um candidato "cli:modelo" de um nível
    contexto    o passo e o nível: code/simples, plan/media, fix/complexa, critique/media, critique/revisor (os
                candidatos próprios do Revisor); o passo que uma regra com nome escolheu (regras.py) fica no contexto
                da regra, fix/regra:<nome>, com os candidatos do "usar" dela. O Coder responde pelo job
                inteiro; o Planner e o Revisor também levam o resultado do job (um sinal fraco, mas é o que se tem); a
                correção (fix-N) leva só se o job foi entregue, sem descontar as correções
    origem      roteado (job "auto": a rota gravada em result.rotas, peso 1), fixo (job com a CLI escolhida à mão: o
                modelo de cada passo vem do agent_runs e o nível é o que o roteador teria dado, roteador.classificar e
                nivel_do_fix, peso PESO_FIXO; o modelo que não é candidato daquele nível vai para o mais perto em que é,
                ajustar_niveis) e benchmark
    resultado   r = 1 entregue com os gates de primeira, sem correção nem retomada; 0,5 entregue depois de correção ou de
                retomada; 0 recusado ou parado nos gates. Falha de passo, cancelamento e job em andamento não contam
                (a falha costuma ser do ambiente, não do modelo)
    benchmark   acertou 1, barrada 0,5, não corrigiu 0, entrega errada 0 com peso 2 (é o PR errado que passaria). O caso
                com modelo fixo entra em todo nível em que o modelo é candidato; o de "auto", no nível que o roteador deu
    custo       no code, o do job inteiro (agent_runs), com as correções que o Coder provocou; nos outros, o do passo
    decaimento  cada resultado pesa 0,5 ** (idade em dias / MEIA_VIDA_DIAS)
    prior       o primeiro candidato da lista Beta(3, 1), os outros Beta(1, 1): sem dado, a escolha é a de hoje
    nota        a média da Beta menos LAMBDA * custo médio / C_REF_USD; o custo só entra com pelo menos uma medida

GET /api/roteador/condutancia devolve, por contexto, os braços com amostras por origem, nota e custo, o que o roteador escolhe hoje
(o primeiro da lista), o que o adaptativo escolheria e qual braço receberia o piso de exploração (o com menos peso fora o escolhido).
"""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter

from . import db, roteador

router = APIRouter()

MEIA_VIDA_DIAS = 30
JANELA_DIAS = 180
LAMBDA = 0.2
C_REF_USD = 0.5
PISO = 0.10
PRIOR_PRIMEIRO = (3.0, 1.0)
PRIOR_OUTROS = (1.0, 1.0)

PESO_FIXO = 0.5
PASSOS = ("plan", "code", "fix", "critique")
ORIGENS = ("roteado", "fixo", "benchmark")
# Ticket que não é trabalho de produção: o benchmark entra por bench_results; o resto não escreve código.
FORA = ("benchmark", "bench", "log_analysis", "externo", "autoajuste")

BENCH = {"acertou": (1.0, 1.0), "barrada": (0.5, 1.0), "nao_corrigiu": (0.0, 1.0), "entrega_errada": (0.0, 2.0)}


def braco(agent: str | None, model: str | None) -> str:
    return f"{agent}:{model}" if model else str(agent)


def resultado(delivered: bool, status: str | None, fixes: int, retries: int, errada: bool = False) -> float | None:
    """r do job de produção, ou None quando ele não diz nada do modelo. A entrega errada (errada.py: revert, issue
    reaberta, o gerente) vale 0, como o job que não entregou."""
    if delivered and errada:
        return 0.0
    if delivered:
        return 1.0 if not fixes and not retries else 0.5
    if status in ("rejected", "gates_failed"):
        return 0.0
    return None


def peso(idade_s: float) -> float:
    return 0.5 ** (max(idade_s, 0) / 86400 / MEIA_VIDA_DIAS)


# ------------------------------------------------------------------ observações

def _passo(key: str) -> tuple[str, int]:
    """"fix-2" → ("fix", 2); "plan-1" (a rodada depois da resposta) → ("plan", 1)."""
    base, _, n = str(key).partition("-")
    return base, int(n) if n.isdigit() else 0


def nivel_da_rota(rota: dict) -> str | None:
    """O nível gravado na rota; a escolhida por uma regra com nome vira "regra:<nome>"."""
    if rota.get("nivel") == "regra" and rota.get("regra"):
        return f"regra:{rota['regra']}"
    return rota.get("nivel")


def sem_peso(alvo: str) -> str:
    """"codex:gpt-5 3" (com o peso do como: peso) → "codex:gpt-5"."""
    return alvo.strip().split()[0] if alvo.strip() else alvo


def regras_medidas(lista: list[dict]) -> dict[str, list[str]]:
    """As regras com nome cujo "usar" é só cli:modelo (sem grupo nem dificuldade): nome → candidatos. São as que a
    condutância sabe reordenar."""
    out = {}
    for r in lista or []:
        usar = [sem_peso(u) for u in r.get("usar") or [] if isinstance(u, str)]
        if r.get("nome") and not r.get("_etapa") and usar and all(roteador.CANDIDATO.match(u) for u in usar):
            out[r["nome"]] = usar
    return out


def _producao(dias: int) -> list[dict]:
    rows = db.q("""
        SELECT j.id, j.status, j.retries, j.agent, j.title, j.issue, j.ticket, j.result->>'plan' AS plano,
               j.result ? 'delivery' AS delivered, j.result ? 'errada' AS errada, j.result->'rotas' AS rotas,
               greatest(jsonb_array_length(coalesce(j.result->'gate_history', '[]')) - 1, 0) AS fixes,
               extract(epoch FROM j.updated_at) AS em, extract(epoch FROM j.created_at) AS decidido_em,
               (SELECT sum(r.cost_usd) FROM agent_runs r WHERE r.job_id = j.id)::float AS custo,
               (SELECT coalesce(jsonb_agg(jsonb_build_object('step', r.step, 'agent', r.agent, 'model', r.model,
                                                             'custo', r.cost_usd) ORDER BY r.id), '[]')
                FROM agent_runs r WHERE r.job_id = j.id) AS runs
        FROM jobs j
        WHERE j.created_at > now() - make_interval(days => %s)
          AND (j.result ? 'delivery' OR j.status IN ('rejected', 'gates_failed'))
          AND (j.agent <> %s OR j.result->'rotas' ? 'code')
          AND coalesce(j.ticket->>'kind', '') <> ALL(%s)""", dias, roteador.AUTO, list(FORA))
    out = []
    for r in rows:
        v = resultado(bool(r["delivered"]), r["status"], int(r["fixes"] or 0), int(r["retries"] or 0), bool(r.get("errada")))
        if v is None:
            continue
        v_fix = resultado(bool(r["delivered"]), r["status"], 0, int(r["retries"] or 0), bool(r.get("errada")))
        custo_passo: dict[str, float] = {}
        ultimo: dict[str, dict] = {}
        for run in r.get("runs") or []:
            k = str(run.get("step") or "")
            if run.get("custo") is not None:
                custo_passo[k] = custo_passo.get(k, 0.0) + float(run["custo"])
            ultimo[k] = run  # a última execução da chave (a retomada repete a chave)
        if r.get("agent") == roteador.AUTO:
            origem, w = "roteado", 1.0
            passos = {k: (rota.get("agent"), rota.get("model"), nivel_da_rota(rota)) for k, rota in (r.get("rotas") or {}).items()
                      if isinstance(rota, dict)}
        else:
            origem, w = "fixo", PESO_FIXO
            job = {"title": r.get("title"), "issue": r.get("issue")}
            base = roteador.classificar(job, r.get("plano"), r.get("ticket") or {})[0]
            passos = {}
            for k, run in ultimo.items():
                passo, n = _passo(k)
                nivel = base if passo == "code" else roteador.nivel_do_fix(base, max(n, 1))[0] if passo == "fix" \
                    else roteador.NIVEL_DO_PASSO.get(passo)
                passos[k] = (run.get("agent"), run.get("model"), nivel)
        for k, (agent, model, nivel) in passos.items():
            passo, _ = _passo(k)
            if passo not in PASSOS or not agent or agent == "?" or not nivel:
                continue
            custo = r["custo"] if passo == "code" else custo_passo.get(k)
            out.append({"job": r["id"], "origem": origem, "passo": passo, "braco": braco(agent, model), "nivel": nivel,
                        "r": v_fix if passo == "fix" else v, "peso": w, "custo": custo, "em": float(r["em"] or 0),
                        "decidido_em": float(r.get("decidido_em") or r["em"] or 0)})
    return out


def _benchmark(dias: int) -> list[dict]:
    rows = db.q("""
        SELECT b.job_id, b.agent, b.model, b.outcome, b.metrics->>'cost_usd' AS custo, extract(epoch FROM b.finished_at) AS em,
               extract(epoch FROM coalesce(b.started_at, b.finished_at)) AS decidido_em, j.result->'rotas'->'code' AS rota
        FROM bench_results b LEFT JOIN jobs j ON j.id = b.job_id
        WHERE b.status = 'done' AND b.outcome = ANY(%s) AND b.job_id IS NOT NULL AND b.agent <> 'puro:opencode'
              AND b.finished_at > now() - make_interval(days => %s)""",
                list(BENCH), dias)
    out = []
    for r in rows:
        v, w = BENCH[r["outcome"]]
        rota = r.get("rota") or {}
        if r["agent"] == roteador.AUTO:
            if not rota.get("agent"):
                continue
            arm, nivel = braco(rota["agent"], rota.get("model")), rota.get("nivel")
        else:
            arm, nivel = braco(r["agent"], r["model"] or None), None
        out.append({"job": r["job_id"], "origem": "benchmark", "passo": "code", "braco": arm, "nivel": nivel, "r": v, "peso": w,
                    "custo": float(r["custo"]) if r["custo"] is not None else None, "em": float(r["em"] or 0),
                    "decidido_em": float(r.get("decidido_em") or r["em"] or 0)})
    return out


def observacoes(dias: int = JANELA_DIAS) -> list[dict]:
    return _producao(dias) + _benchmark(dias)


# ------------------------------------------------------------------ a conta

def _contexto(passo: str, nivel: str, candidatos: list[str], obs: list[dict], agora: float,
              sem: set[str] | frozenset = frozenset()) -> dict:
    bracos = []
    for i, c in enumerate(candidatos):
        a, b = PRIOR_PRIMEIRO if i == 0 else PRIOR_OUTROS
        n = dict.fromkeys(ORIGENS, 0)
        efetivo = custo_peso = custo_soma = 0.0
        ultima = None
        for o in obs:
            if o["braco"] != c or (o["nivel"] is not None and o["nivel"] != nivel):
                continue
            w = o["peso"] * peso(agora - o["em"])
            a += w * o["r"]
            b += w * (1 - o["r"])
            efetivo += w
            n[o["origem"]] = n.get(o["origem"], 0) + 1
            if o["custo"] is not None:
                custo_peso += w
                custo_soma += w * o["custo"]
            ultima = max(ultima or 0, o["em"])
        media = a / (a + b)
        custo = custo_soma / custo_peso if custo_peso else None
        nota = media - (LAMBDA * custo / C_REF_USD if custo is not None else 0)
        bracos.append({"braco": c, **n, "producao": n["roteado"] + n["fixo"], "peso": round(efetivo, 2),
                       "alfa": round(a, 2), "beta": round(b, 2), "entrega": round(media, 3),
                       "custo_usd": round(custo, 4) if custo is not None else None, "nota": round(nota, 3), "ultima": ultima})
    escolhido = max(bracos, key=lambda x: x["nota"])
    escolheria = escolhido["braco"]
    # Sem amostra do escolhido, a troca é só o prior (o primeiro da lista perdeu nota com o que entregou): exploração,
    # não troca.
    pelo_prior = escolheria != candidatos[0] and escolhido["peso"] == 0
    # O piso vai para o candidato com menos peso que não é o escolhido.
    outros = [x for x in bracos if x["braco"] != escolheria]
    explora = min(outros, key=lambda x: x["peso"])["braco"] if outros else None
    # Hoje: o primeiro da lista cujo provedor tem cota (roteador.escolher pula o esgotado).
    hoje = next((c for c in candidatos if not roteador.esgotado(*roteador.candidato(c), sem)), candidatos[0])
    return {"contexto": f"{passo}/{nivel}", "passo": passo, "nivel": nivel, "hoje": hoje, "escolheria": escolheria,
            "diverge": escolheria != candidatos[0] and not pelo_prior, "pelo_prior": pelo_prior, "explora": explora, "bracos": bracos,
            **({"sem_cota": [c for c in candidatos if roteador.esgotado(*roteador.candidato(c), sem)]} if sem else {})}


def ajustar_niveis(obs: list[dict], niveis: dict[str, list[str]]) -> tuple[list[dict], dict[str, int]]:
    """O job de modelo fixo cujo modelo não é candidato do nível que o roteador daria (o DW3 fixa um modelo de media e
    o roteador classifica as issues longas como complexa) entra no nível mais perto em que ele é candidato. Devolve as
    observações e quantas, por braço, não cabem em nível nenhum."""
    fora: dict[str, int] = {}
    out = []
    for o in obs:
        nivel = o["nivel"]
        if o["origem"] != "fixo" or nivel is None or o["braco"] in (niveis.get(nivel) or []):
            out.append(o)
            continue
        i = roteador.NIVEIS.index(nivel) if nivel in roteador.NIVEIS else 1
        perto = sorted((n for n in roteador.NIVEIS if o["braco"] in (niveis.get(n) or [])),
                       key=lambda n: (abs(roteador.NIVEIS.index(n) - i), roteador.NIVEIS.index(n)))
        if perto:
            out.append({**o, "nivel": perto[0], "nivel_roteador": nivel})
        else:
            fora[o["braco"]] = fora.get(o["braco"], 0) + 1
    return out, fora


def condutancia(obs: list[dict], niveis: dict[str, list[str]], agora: float | None = None,
                sem: set[str] | frozenset = frozenset(), regras_: list[dict] | None = None) -> list[dict]:
    """Por contexto <passo>/<nível> com candidatos, a conta de cada braço. Pura: sem banco. O code aparece em todo
    nível com candidatos; plan, fix e critique só no nível em que há observação daquele passo."""
    agora = time.time() if agora is None else agora
    obs, _ = ajustar_niveis(obs, niveis)
    out = []
    for passo in PASSOS:
        do_passo = [o for o in obs if o.get("passo", "code") == passo]
        for nivel in roteador.NIVEIS:
            candidatos = list(niveis.get(nivel) or [])
            if not candidatos:
                continue
            if passo != "code" and not any(o["nivel"] == nivel and o["braco"] in candidatos for o in do_passo):
                continue
            out.append(_contexto(passo, nivel, candidatos, do_passo, agora, sem))
        # Os candidatos próprios do Revisor (roteador.REVISOR_PADRAO, a chave "revisor"): a rota grava o nível "revisor".
        if passo == "critique" and niveis.get("revisor"):
            out.append(_contexto(passo, "revisor", list(niveis["revisor"]), do_passo, agora, sem))
        # As regras com nome que escolheram este passo: o contexto é a regra, com os candidatos do "usar" dela.
        for nome, candidatos in regras_medidas(regras_ or []).items():
            if any(o["nivel"] == f"regra:{nome}" for o in do_passo):
                out.append({**_contexto(passo, f"regra:{nome}", candidatos, do_passo, agora, sem), "regra": nome})
    return out


@router.get("/api/roteador/condutancia")
def api_condutancia(repo: str | None = None, dias: int = JANELA_DIAS) -> dict[str, Any]:
    dias = max(1, min(dias, 365))
    obs = observacoes(dias)
    por_origem = {k: sum(1 for o in obs if o["origem"] == k) for k in ORIGENS}
    cfg = roteador.config(repo)
    niveis = {**cfg["niveis"], "revisor": cfg.get("revisor") or []}
    ajustadas, fora = ajustar_niveis(obs, niveis)
    return {"modo": "sombra", "dias": dias, "observacoes": len(obs), "por_origem": por_origem,
            "parametros": {"meia_vida_dias": MEIA_VIDA_DIAS, "lambda": LAMBDA, "custo_ref_usd": C_REF_USD, "piso": PISO,
                           "prior_primeiro": PRIOR_PRIMEIRO, "prior_outros": PRIOR_OUTROS,
                           "peso_fixo": PESO_FIXO},
            "realocadas": sum(1 for o in ajustadas if o.get("nivel_roteador")), "fora_dos_candidatos": fora,
            "sem_cota": sorted(sem := roteador.sem_cota()), "contextos": condutancia(obs, niveis, sem=sem, regras_=cfg.get("regras"))}
