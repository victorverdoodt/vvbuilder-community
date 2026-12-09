"""Autoajuste da esteira: a esteira propõe mudanças na própria configuração a partir das falhas dela, e uma mudança só
fica se não piorar nada no benchmark. Desligado por padrão (VVBUILDER_AUTOAJUSTE=0).

A ideia é a do Self-Harness (Zhang et al., arXiv 2606.09498): o modelo e o avaliador ficam fixos e só o "arreio" muda
(prompt, ferramentas, controles de execução). Cada rodada tem três etapas:

    fraquezas   as falhas dos jobs agrupadas por assinatura exata (causa terminal, estado, passo), determinístico. É a
                evidência: descreve a falha e não diz o que mudar (GET /api/autoajuste/fraquezas)
    propostas   até K mudanças diferentes, cada uma numa superfície só, com o registro de auditoria (o padrão de falha
                que ataca, o efeito esperado e o risco de regressão). Quem propõe é uma pessoa, um agente ou um regulador
                (a condutância do roteador, o ajuste de CPUs do worker): o autoajuste não inventa a mudança, valida
    validação   o benchmark roda a configuração de hoje e cada proposta nos mesmos casos, com repetições. Os casos se
                dividem em dois grupos fixos, o de treino (held-in) e o de prova (held-out). A proposta é aceita quando
                não perde acerto em nenhum dos dois grupos, ganha em pelo menos um e não aumenta a entrega errada (o PR
                errado que passaria) em nenhum. Trocar um grupo pelo outro é recusado, mesmo com o total maior

Com o Physarum (condutancia.py, o ajuste de CPUs) a relação é de camadas: o regulador contínuo diz para onde ir, aos
poucos e com exploração; o autoajuste é a porta pela qual uma recomendação vira configuração de verdade, com a prova de
que não regride.

As superfícies desta versão são as que a rodada do benchmark já aceita por rodada: "mecanismos" (mecanismos.NOMES),
"plano" (sempre ou nunca) e "max_fixes"; "roteador" (a ordem dos candidatos de um nível) e "regras" (regras.py: uma
lista de regras com nome, que entram antes das de hoje; a mesma regra pelo nome é trocada). Modos (VVBUILDER_AUTOAJUSTE):

    0         (padrão) nada roda; só a leitura das fraquezas e da divisão
    observar  POST /api/autoajuste/ciclos cria as rodadas e decide; nada muda nas regras
    aplicar   como observar, e as propostas aceitas entram nas regras do painel (as compatíveis juntas; duas na mesma
              chave, fica a de maior ganho)

Um ciclo nunca começa sozinho: o benchmark gasta, então quem cria é sempre um POST, com teto em dólar.
"""

from __future__ import annotations

import hashlib
import os
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import benchmark, db, mecanismos, regras, roteador

router = APIRouter()

MODOS = ("0", "observar", "aplicar")
SUPERFICIES = ("mecanismos", "plano", "max_fixes", "roteador", "regras")
K_MAX = 4
JANELA_DIAS = 30
TICK_S = 30.0
# Um caso em cada três de cada nível vai para a prova: com o conjunto de hoje, 6 de treino e 3 de prova.
PROVA_A_CADA = 3
# Repetições: o paper roda duas tentativas por candidato e decide pela soma.
REPETICOES = 2

FALHOU = ("rejected", "gates_failed", "budget_exceeded", "failed", "release_failed", "release_rejected")

SCHEMA = """
CREATE TABLE IF NOT EXISTS autoajuste_ciclos (
  id serial PRIMARY KEY,
  status text NOT NULL DEFAULT 'running',
  modo text NOT NULL,
  config jsonb NOT NULL,
  base_run int,
  decisao jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz
);
CREATE TABLE IF NOT EXISTS autoajuste_propostas (
  id serial PRIMARY KEY,
  ciclo_id int NOT NULL REFERENCES autoajuste_ciclos(id) ON DELETE CASCADE,
  superficie text NOT NULL,
  delta jsonb NOT NULL,
  auditoria jsonb NOT NULL,
  run_id int,
  status text NOT NULL DEFAULT 'running',
  resultado jsonb
);
CREATE INDEX IF NOT EXISTS autoajuste_propostas_ciclo ON autoajuste_propostas (ciclo_id);
"""


def modo() -> str:
    m = (os.environ.get("VVBUILDER_AUTOAJUSTE") or "0").strip().lower()
    return m if m in MODOS else "0"


def init() -> None:
    db.script(SCHEMA)
    from . import replicas

    replicas.leader_loop("autoajuste", tick, TICK_S)


# ------------------------------------------------------------------ fraquezas

def assinatura(job: dict) -> tuple[str, str, str] | None:
    """(causa, estado, passo) da falha de um job, ou None se ele não falhou.

    causa   o que encerrou o job: gates:<nomes> (os que falharam na última rodada), revisor, humano, orcamento, passo
    estado  primeira (uma rodada de gates só), persistente (a correção não tirou a falha), regrediu (um gate que passava
            quebrou depois) ou "-"
    passo   onde parou (current_step ou o último passo que falhou)
    """
    status = job.get("status")
    if status not in FALHOU:
        return None
    result = job.get("result") or {}
    hist = [h for h in result.get("gate_history") or [] if isinstance(h, dict)]
    ultimo = hist[-1] if hist else {}
    falhos = sorted(k for k, ok in (ultimo.get("gates") or {}).items() if not ok)
    critique = result.get("critique") or {}
    bloqueantes = sum(1 for f in critique.get("findings") or [] if isinstance(f, dict) and f.get("gravidade") == "bloqueante")
    if status == "gates_failed" and falhos:
        causa = "gates:" + ",".join(falhos)
    elif status == "rejected":
        causa = "revisor" if bloqueantes or critique.get("verdict") == "mudar" else "humano"
    elif status == "budget_exceeded":
        causa = "orcamento"
    else:
        causa = "passo"
    estado = "-"
    if len(hist) == 1 and falhos:
        estado = "primeira"
    elif len(hist) > 1:
        antes = {k for h in hist[:-1] for k, ok in (h.get("gates") or {}).items() if ok}
        if set(falhos) & antes:
            estado = "regrediu"
        elif falhos and all(not (h.get("gates") or {}).get(g, True) for h in hist for g in falhos):
            estado = "persistente"
    passo = str(job.get("passo") or job.get("current_step") or "-").partition("-")[0]
    return causa, estado, passo


def agrupar(jobs: list[dict], exemplos: int = 3) -> list[dict]:
    """Os grupos de falha por assinatura exata, do maior para o menor: tamanho, repositórios e jobs de exemplo."""
    grupos: dict[tuple, list[dict]] = {}
    for j in jobs:
        a = assinatura(j)
        if a is not None:
            grupos.setdefault(a, []).append(j)
    out = []
    for (causa, estado, passo), js in grupos.items():
        js = sorted(js, key=lambda x: -int(x.get("id") or 0))
        out.append({"causa": causa, "estado": estado, "passo": passo, "jobs": len(js),
                    "repos": sorted({str(x.get("repo")) for x in js if x.get("repo")}),
                    "exemplos": [{"id": x.get("id"), "titulo": x.get("title")} for x in js[:exemplos]]})
    return sorted(out, key=lambda g: (-g["jobs"], g["causa"], g["estado"], g["passo"]))


def fraquezas(dias: int = JANELA_DIAS) -> list[dict]:
    jobs = db.q("""SELECT j.id, j.title, j.repo, j.status, j.current_step, j.result,
                          (SELECT t.key FROM tasks t WHERE t.job_id = j.id AND t.status = 'failed' ORDER BY t.id DESC LIMIT 1) AS passo
                   FROM jobs j WHERE j.status = ANY(%s) AND j.updated_at > now() - make_interval(days => %s)
                   AND coalesce(j.ticket->>'kind', '') <> ALL(%s)""", list(FALHOU), dias, ["benchmark", "bench", "log_analysis", "externo", "autoajuste"])
    return agrupar(jobs)


# ------------------------------------------------------------------ divisão e decisão

def divisao(casos: dict[str, dict]) -> dict[str, list[str]]:
    """Treino e prova fixos, por nível: dentro de cada nível os casos vão na ordem do hash do id, e um a cada
    PROVA_A_CADA vai para a prova. Caso novo no conjunto não muda o grupo dos outros do mesmo nível com hash menor."""
    treino, prova = [], []
    niveis: dict[str, list[str]] = {}
    for cid, c in casos.items():
        niveis.setdefault(str(c.get("nivel") or "-"), []).append(cid)
    for ids in niveis.values():
        for i, cid in enumerate(sorted(ids, key=lambda x: hashlib.sha256(x.encode()).hexdigest())):
            (prova if i % PROVA_A_CADA == 1 else treino).append(cid)
    return {"treino": sorted(treino), "prova": sorted(prova)}


def _casos() -> dict[str, dict]:
    return {c["id"]: c for c in benchmark.conjunto()["casos"]}


def contagem(resultados: list[dict], grupos: dict[str, list[str]]) -> dict[str, dict[str, int]]:
    """Acertos e entregas erradas por grupo, somando as repetições. Cancelado e erro não contam."""
    out = {}
    for nome, casos in grupos.items():
        rs = [r for r in resultados if r.get("caso") in casos and r.get("outcome") in ("acertou", "entrega_errada", "barrada", "nao_corrigiu")]
        out[nome] = {"acertos": sum(1 for r in rs if r["outcome"] == "acertou"),
                     "entregas_erradas": sum(1 for r in rs if r["outcome"] == "entrega_errada"), "validas": len(rs)}
    return out


def aceitar(base: dict[str, dict[str, int]], cand: dict[str, dict[str, int]]) -> dict:
    """A regra do Self-Harness, com a entrega errada como guarda: nenhum grupo perde acerto, algum ganha, e nenhum ganha
    entrega errada. Um grupo com menos combinações válidas que a base (caso que deu erro) não decide: recusa."""
    delta = {g: cand[g]["acertos"] - base[g]["acertos"] for g in base}
    erradas = {g: cand[g]["entregas_erradas"] - base[g]["entregas_erradas"] for g in base}
    incompleta = [g for g in base if cand[g]["validas"] < base[g]["validas"]]
    if incompleta:
        motivo, ok = f"combinações faltando em {', '.join(incompleta)}", False
    elif any(d < 0 for d in delta.values()):
        motivo, ok = "perdeu acerto em " + ", ".join(g for g, d in delta.items() if d < 0), False
    elif any(e > 0 for e in erradas.values()):
        motivo, ok = "mais entrega errada em " + ", ".join(g for g, e in erradas.items() if e > 0), False
    elif max(delta.values(), default=0) <= 0:
        motivo, ok = "não ganhou em nenhum grupo", False
    else:
        motivo, ok = "ganhou sem perder em nenhum grupo", True
    return {"aceita": ok, "motivo": motivo, "delta": delta, "delta_entregas_erradas": erradas}


def mesclar(aceitas: list[dict]) -> dict[str, Any]:
    """As propostas aceitas numa mudança só: chaves diferentes juntas; na mesma chave fica a de maior ganho (soma dos
    grupos), e no empate a primeira."""
    escolha: dict[tuple, tuple[int, int, Any]] = {}
    for i, p in enumerate(aceitas):
        ganho = sum((p.get("resultado") or {}).get("delta", {}).values())
        for chave, valor in _chaves(p["superficie"], p["delta"]):
            atual = escolha.get(chave)
            if atual is None or ganho > atual[0]:
                escolha[chave] = (ganho, i, valor)
    out: dict[str, Any] = {}
    for (sup, sub), (_, _, valor) in sorted(escolha.items(), key=lambda kv: kv[1][1]):
        if sub is None:
            out[sup] = valor
        else:
            out.setdefault(sup, {})[sub] = valor
    return out


def _chaves(superficie: str, delta: Any) -> list[tuple[tuple[str, str | None], Any]]:
    if superficie == "regras":
        return [((superficie, r["nome"]), r) for r in delta]
    if superficie in ("mecanismos", "roteador"):
        return [((superficie, k), v) for k, v in delta.items()]
    return [((superficie, None), delta)]


# ------------------------------------------------------------------ ciclo

class PropostaInput(BaseModel):
    superficie: str = Field(pattern="^(mecanismos|plano|max_fixes|roteador|regras)$")
    delta: Any
    # Auditoria: o grupo de falha que ataca (a assinatura de /fraquezas), o efeito esperado e o risco de regressão.
    alvo: str = Field(min_length=1, max_length=300)
    efeito: str = Field(min_length=1, max_length=500)
    risco: str = Field(default="", max_length=500)
    autor: str = Field(default="painel", max_length=80)


class CicloInput(BaseModel):
    agente: benchmark.AgenteInput
    propostas: list[PropostaInput] = Field(min_length=1, max_length=K_MAX)
    repeticoes: int = Field(default=REPETICOES, ge=1, le=5)
    teto_usd: float = Field(gt=0, le=1000)
    note: str | None = Field(default=None, max_length=200)


def config_atual() -> dict:
    s = db.settings()
    return {"mecanismos": {**mecanismos.padrao(), **mecanismos.limpar(s.get("mecanismos"))},
            "plano": s.get("plan_step") or "sempre", "max_fixes": s.get("max_fixes"),
            "roteador": roteador.config(None)["niveis"], "regras": regras_de_hoje()}


def regras_de_hoje() -> list[dict]:
    """As regras do painel (as do formato antigo, convertidas, ficam de fora: elas mudam pela superfície roteador)."""
    return list(((db.settings().get("roteador") or {}).get("regras")) or [])


def _regras(delta: Any) -> list[dict]:
    """As regras da proposta, validadas, cada uma com nome (é pelo nome que uma troca a outra); ValueError."""
    if not isinstance(delta, list) or not delta:
        raise ValueError("regras: delta tem de ser uma lista de regras [{nome, quando, usar, como...}]")
    lista = regras.validar(delta, (db.settings().get("roteador") or {}).get("grupos") or {})
    if any(not r.get("nome") for r in lista):
        raise ValueError("regras: toda regra da proposta tem nome")
    if len({r["nome"] for r in lista}) != len(lista):
        raise ValueError("regras: dois nomes iguais na proposta")
    return lista


def com_regras(atuais: list[dict], novas: list[dict]) -> list[dict]:
    """As novas antes das de hoje; a de hoje com o mesmo nome sai."""
    nomes = {r["nome"] for r in novas}
    return [*novas, *[r for r in atuais if r.get("nome") not in nomes]]


def validar_proposta(p: PropostaInput, atual: dict, agente: str | None = None) -> str | None:
    """None se a proposta muda alguma coisa e é válida; senão, o motivo da recusa. agente: a CLI do ciclo (a superfície
    roteador só muda alguma coisa no "auto")."""
    if p.superficie == "roteador":
        if not isinstance(p.delta, dict) or not p.delta:
            return "roteador: delta tem de ser {nivel: [\"cli:modelo\", ...]}"
        try:
            roteador.validar({"niveis": p.delta})
        except ValueError as e:
            return str(e)
        if agente is not None and agente != roteador.AUTO:
            return "roteador: só muda alguma coisa com o agente auto"
        if all([c.strip() for c in v] == list((atual.get("roteador") or {}).get(k) or []) for k, v in p.delta.items()):
            return "não muda nenhuma superfície"
        return None
    if p.superficie == "regras":
        try:
            lista = _regras(p.delta)
        except ValueError as e:
            return str(e)
        if agente is not None and agente != roteador.AUTO:
            return "regras: só muda alguma coisa com o agente auto"
        if com_regras(atual.get("regras") or [], lista) == list(atual.get("regras") or []):
            return "não muda nenhuma superfície"
        return None
    if p.superficie == "mecanismos":
        if not isinstance(p.delta, dict) or not p.delta:
            return "mecanismos: delta tem de ser {nome: bool}"
        if unknown := [k for k in p.delta if k not in mecanismos.NOMES]:
            return f"mecanismo(s) desconhecido(s): {', '.join(unknown)}"
        if all(atual["mecanismos"].get(k) == bool(v) for k, v in p.delta.items()):
            return "não muda nenhuma superfície"
    elif p.superficie == "plano":
        if p.delta not in ("sempre", "nunca"):
            return "plano: sempre ou nunca"
        if p.delta == atual["plano"]:
            return "não muda nenhuma superfície"
    elif p.superficie == "max_fixes":
        if not isinstance(p.delta, int) or isinstance(p.delta, bool) or not 0 <= p.delta <= 5:
            return "max_fixes: inteiro de 0 a 5"
        if p.delta == atual["max_fixes"]:
            return "não muda nenhuma superfície"
    return None


def _rodada(body: CicloInput, cfg: dict, note: str, teto: float) -> int:
    run = benchmark.create(benchmark.RodadaInput(agentes=[body.agente], repeticoes=body.repeticoes, teto_usd=teto,
                                                 plano=cfg["plano"], max_fixes=cfg["max_fixes"], mecanismos=cfg["mecanismos"],
                                                 roteador=cfg.get("roteador_rodada"), note=note))
    return int(run["id"])


def criar(body: CicloInput) -> dict:
    m = modo()
    if m == "0":
        raise HTTPException(409, "O autoajuste está desligado (VVBUILDER_AUTOAJUSTE=0).")
    atual = config_atual()
    motivos = [validar_proposta(p, atual, body.agente.agent) for p in body.propostas]
    vistos = set()
    for i, p in enumerate(body.propostas):
        chave = (p.superficie, repr(p.delta))
        if motivos[i] is None and chave in vistos:
            motivos[i] = "igual a outra proposta do ciclo"
        vistos.add(chave)
    validas = [p for p, mot in zip(body.propostas, motivos) if mot is None]
    if not validas:
        raise HTTPException(400, "Nenhuma proposta muda alguma coisa: " + "; ".join(str(x) for x in motivos))
    casos = _casos()
    config = {"agente": body.agente.model_dump(), "repeticoes": body.repeticoes, "teto_usd": body.teto_usd, "atual": atual,
              "divisao": divisao(casos), "note": body.note}
    ciclo = db.one("INSERT INTO autoajuste_ciclos (modo, config) VALUES (%s, %s) RETURNING id", m, db.j(config))
    assert ciclo is not None
    # O teto se divide entre a base e as propostas, para uma rodada não comer o dinheiro das outras.
    teto = body.teto_usd / (len(validas) + 1)
    base = _rodada(body, atual, f"autoajuste #{ciclo['id']}: base", teto)
    db.q("UPDATE autoajuste_ciclos SET base_run = %s WHERE id = %s", base, ciclo["id"])
    for p, mot in zip(body.propostas, motivos):
        audit = {"alvo": p.alvo, "efeito": p.efeito, "risco": p.risco, "autor": p.autor}
        if mot is not None:
            db.q("""INSERT INTO autoajuste_propostas (ciclo_id, superficie, delta, auditoria, status, resultado)
                    VALUES (%s, %s, %s, %s, 'recusada', %s)""", ciclo["id"], p.superficie, db.j(p.delta), db.j(audit), db.j({"aceita": False, "motivo": mot}))
            continue
        cfg = {**atual, "mecanismos": {**atual["mecanismos"], **({k: bool(v) for k, v in p.delta.items()} if p.superficie == "mecanismos" else {})}}
        if p.superficie == "roteador":
            cfg["roteador_rodada"] = {"niveis": roteador.validar({"niveis": p.delta})["niveis"]}
        elif p.superficie == "regras":
            # A rodada leva as regras novas por cima (a camada do benchmark vem antes das do painel, roteador.config).
            cfg["roteador_rodada"] = {"regras": _regras(p.delta)}
        elif p.superficie != "mecanismos":
            cfg[p.superficie] = p.delta
        run = _rodada(body, cfg, f"autoajuste #{ciclo['id']}: {p.superficie} {p.delta}", teto)
        db.q("INSERT INTO autoajuste_propostas (ciclo_id, superficie, delta, auditoria, run_id) VALUES (%s, %s, %s, %s, %s)",
             ciclo["id"], p.superficie, db.j(p.delta), db.j(audit), run)
    db.log("autoajuste", f"ciclo #{ciclo['id']} ({m}): base na rodada #{base}, {len(validas)} proposta(s) em validação")
    return {"id": ciclo["id"], "base_run": base, "propostas": len(validas), "recusadas": len(body.propostas) - len(validas)}


def tick() -> None:
    if modo() == "0":
        return
    for ciclo in db.q("SELECT * FROM autoajuste_ciclos WHERE status = 'running' ORDER BY id"):
        _tick_ciclo(ciclo)


def _run_status(run_id: int | None) -> str | None:
    r = db.one("SELECT status FROM bench_runs WHERE id = %s", run_id) if run_id else None
    return r["status"] if r else None


def _tick_ciclo(ciclo: dict) -> None:
    props = db.q("SELECT * FROM autoajuste_propostas WHERE ciclo_id = %s ORDER BY id", ciclo["id"])
    runs = [ciclo["base_run"], *[p["run_id"] for p in props if p["status"] == "running"]]
    estados = [_run_status(r) for r in runs]
    if any(s == "running" for s in estados):
        return
    grupos = ciclo["config"]["divisao"]
    if estados[0] != "done":
        db.q("UPDATE autoajuste_ciclos SET status = 'cancelled', finished_at = now(), decisao = %s WHERE id = %s",
             db.j({"motivo": f"a rodada base terminou como {estados[0]}"}), ciclo["id"])
        return
    base = contagem(db.q("SELECT caso, outcome FROM bench_results WHERE run_id = %s", ciclo["base_run"]), grupos)
    aceitas = []
    for p in props:
        if p["status"] != "running":
            continue
        if _run_status(p["run_id"]) != "done":
            res = {"aceita": False, "motivo": "a rodada da proposta não terminou"}
        else:
            cand = contagem(db.q("SELECT caso, outcome FROM bench_results WHERE run_id = %s", p["run_id"]), grupos)
            res = {**aceitar(base, cand), "base": base, "candidata": cand}
        db.q("UPDATE autoajuste_propostas SET status = %s, resultado = %s WHERE id = %s", "aceita" if res["aceita"] else "recusada", db.j(res), p["id"])
        if res["aceita"]:
            aceitas.append({**p, "resultado": res})
    mudanca = mesclar(aceitas) if aceitas else {}
    aplicada = False
    if mudanca and ciclo["modo"] == "aplicar" and modo() == "aplicar":
        _aplicar(mudanca)
        aplicada = True
    db.q("UPDATE autoajuste_ciclos SET status = 'done', finished_at = now(), decisao = %s WHERE id = %s",
         db.j({"base": base, "mudanca": mudanca, "aplicada": aplicada}), ciclo["id"])
    db.log("autoajuste", f"ciclo #{ciclo['id']}: {len(aceitas)} proposta(s) aceita(s)" + (f", aplicado {mudanca}" if aplicada else (f", recomendado {mudanca}" if mudanca else "")))


def _aplicar(mudanca: dict) -> None:
    s = db.settings()
    valores: dict[str, Any] = {}
    if "mecanismos" in mudanca:
        valores["mecanismos"] = {**mecanismos.limpar(s.get("mecanismos")), **mudanca["mecanismos"]}
    if "plano" in mudanca:
        valores["plan_step"] = mudanca["plano"]
    if "max_fixes" in mudanca:
        valores["max_fixes"] = mudanca["max_fixes"]
    if "roteador" in mudanca:
        r = s.get("roteador") or {}
        valores["roteador"] = {**r, "niveis": {**(r.get("niveis") or {}), **mudanca["roteador"]}}
    if "regras" in mudanca:
        r = valores.get("roteador") or s.get("roteador") or {}
        valores["roteador"] = {**r, "regras": com_regras(list(r.get("regras") or []), list(mudanca["regras"].values()))}
    for k, v in valores.items():
        db.q("INSERT INTO settings (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", k, db.j(v))


# ------------------------------------------------------------------ sugestões do regulador contínuo

def sugestoes(contextos: list[dict], niveis: dict[str, list[str]], regras_: list[dict] | None = None) -> list[dict]:
    """A condutância (condutancia.py) que diverge da ordem de hoje vira proposta: o braço que o adaptativo escolheria
    sobe para o primeiro. No Coder (code/<nível>), que responde pelo job inteiro, a superfície roteador (a ordem do
    nível, que vale para todos os passos); no Planner, no Fixer e no Revisor, uma regra só daquele passo e nível
    ("condutancia <passo>/<nível>"), sem mexer nos outros. No passo que uma regra com nome escolheu (contexto
    <passo>/regra:<nome>), a mesma regra com o "usar" na nova ordem. A troca só pelo prior (sem amostra do escolhido)
    não entra."""
    from . import condutancia

    out = []
    por_nome = {r.get("nome"): r for r in regras_ or [] if r.get("nome")}
    for c in contextos:
        if not c.get("diverge") or c.get("pelo_prior"):
            continue
        if c.get("regra") in por_nome:
            r = {k: v for k, v in por_nome[c["regra"]].items() if not k.startswith("_")}
            usar = [u for u in r.get("usar") or []]
            # O escolhido sobe com o peso que tinha; os outros seguem na ordem de hoje.
            de = {condutancia.sem_peso(u): u for u in usar}
            nova = [de.get(c["escolheria"], c["escolheria"]), *[u for u in usar if condutancia.sem_peso(u) != c["escolheria"]]]
            b = next((x for x in c.get("bracos") or [] if x["braco"] == c["escolheria"]), {})
            out.append({"superficie": "regras", "delta": [{**r, "usar": nova}], "alvo": f"condutância {c['contexto']}",
                        "efeito": f"{c['escolheria']} tem nota {b.get('nota')} contra {c['hoje']} hoje (entrega {b.get('entrega')}, custo {b.get('custo_usd')})",
                        "risco": "a nota vem de poucas amostras ou de outro tipo de issue", "autor": "condutancia"})
            continue
        if c.get("nivel") not in roteador.NIVEIS:
            continue
        lista = list(niveis.get(c["nivel"]) or [])
        if c["escolheria"] not in lista:
            continue
        nova = [c["escolheria"], *[x for x in lista if x != c["escolheria"]]]
        b = next((x for x in c.get("bracos") or [] if x["braco"] == c["escolheria"]), {})
        if c.get("passo") == "code":
            sup, delta = "roteador", {c["nivel"]: nova}
        else:
            sup, delta = "regras", [{"nome": f"condutancia {c['contexto']}", "quando": {"etapa": [c["passo"]], "nivel": [c["nivel"]]},
                                     "usar": nova}]
        out.append({"superficie": sup, "delta": delta, "alvo": f"condutância {c['contexto']}",
                    "efeito": f"{c['escolheria']} tem nota {b.get('nota')} contra {c['hoje']} hoje (entrega {b.get('entrega')}, custo {b.get('custo_usd')})",
                    "risco": "a nota vem de poucas amostras ou de outro tipo de issue", "autor": "condutancia"})
    return out


# ------------------------------------------------------------------ rotas

@router.get("/api/autoajuste")
def get_estado(limit: int = 10):
    ciclos = db.q("SELECT * FROM autoajuste_ciclos ORDER BY id DESC LIMIT %s", min(limit, 50))
    for c in ciclos:
        c["propostas"] = db.q("SELECT * FROM autoajuste_propostas WHERE ciclo_id = %s ORDER BY id", c["id"])
    return {"modo": modo(), "superficies": SUPERFICIES, "k_max": K_MAX, "divisao": divisao(_casos()), "ciclos": ciclos}


@router.get("/api/autoajuste/fraquezas")
def get_fraquezas(dias: int = JANELA_DIAS):
    return {"dias": dias, "grupos": fraquezas(max(1, min(dias, 180)))}


@router.get("/api/autoajuste/sugestoes")
def get_sugestoes():
    from . import condutancia

    cfg = roteador.config(None)
    contextos = condutancia.condutancia(condutancia.observacoes(condutancia.JANELA_DIAS), cfg["niveis"], sem=roteador.sem_cota(),
                                        regras_=cfg.get("regras"))
    return {"propostas": sugestoes(contextos, cfg["niveis"], cfg.get("regras"))}


@router.post("/api/autoajuste/ciclos", status_code=201)
def post_ciclo(body: CicloInput):
    return criar(body)
