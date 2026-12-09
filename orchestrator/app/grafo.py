"""O grafo que o job executa, para o painel desenhar (GET /api/jobs/{id}/grafo e o retrato ao vivo, ao_vivo.py).

Sai do StateGraph compilado (graph.build): os nós e as arestas, com as condicionais rotuladas. Depois é resolvido para o
job, com a esteira do repositório (esteira.yaml), a esteira nova do projeto e o ticket:

- as arestas que a configuração do job não deixa acontecer saem (sem VVCloud, não há staging nem produção; sem a esteira
  nova fix_exige_diff, o Fixer não volta ao Planner), e com elas os nós que ficaram sem caminho;
- os subpassos que rodam dentro de um passo e o painel mostra à parte (o smoke antes dos testes, o discover depois do
  plano, a ficha do item, o Revisor junto com os gates) entram no desenho.

O painel desenha só o que sai daqui: um nó novo no graph.build, uma aresta nova ou um subpasso novo aparece sem mexer no
desenho. Uma aresta condicional sem rótulo em ROTULOS falha o teste (tests/test_grafo.py), para o desenho não divergir.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any, Callable

from fastapi import APIRouter, HTTPException

from . import db, esteira_nova

router = APIRouter()

INICIO, FIM = "__start__", "__end__"
NOMES = {"plan": "Planner", "code": "Coder", "gates": "Gates", "fix": "Fixer", "evidence": "Evidências", "critique": "Revisor",
         "score": "Score", "review": "Revisão", "deliver": "Entrega", "release": "Staging", "production": "Produção",
         "replan": "Replanejar", "auditoria": "Auditoria da prova", "dividir": "Dividir o item", "question": "Pergunta", "nothing": "Nada a fazer", "rejected": "Recusado",
         "gates_failed": "Gates falharam", "superseded": "Outro PR", "external": "Externo", "puro": "Braço puro"}
# Os nós que encerram o job (a aresta deles vai só ao fim).
FINS = ("nothing", "rejected", "gates_failed", "superseded", "puro")
# O rótulo de cada aresta condicional do graph.build (a condição da função after_* que leva a ela).
ROTULOS = {
    ("plan", "code"): "plano pronto", ("code", "gates"): "esteira", ("code", "puro"): "braço puro do SWE-bench", ("plan", "question"): "pergunta", ("plan", "nothing"): "nada a fazer",
    ("gates", "evidence"): "passou", ("gates", "fix"): "gate falhou", ("gates", "gates_failed"): "sem correções",
    ("fix", "gates"): "corrigiu", ("fix", "replan"): "fix sem diff", ("gates", "replan"): "mesma falha",
    ("critique", "score"): "aprovou", ("critique", "fix"): "bloqueante", ("critique", "auditoria"): "aprovou",
    ("auditoria", "score"): "prova confere", ("auditoria", "fix"): "prova não mede",
    ("gates", "dividir"): "patinando", ("critique", "dividir"): "patinando", ("auditoria", "dividir"): "patinando",
    ("dividir", "fix"): "1ª parte", ("dividir", "critique"): "1ª parte", ("dividir", "score"): "não dividiu",
    ("dividir", "gates_failed"): "não dividiu",
    ("review", "deliver"): "aprovada", ("review", "fix"): "pediu mudança", ("review", "rejected"): "recusada",
    ("review", "gates_failed"): "gate falhando", ("review", "superseded"): "outro PR resolve",
    ("deliver", "release"): "VVCloud", ("deliver", FIM): "sem VVCloud",
    ("release", "production"): "pediu produção", ("release", FIM): "só staging",
}


def _flag(nome: str) -> Callable[[dict], bool]:
    return lambda c: nome in c["flags"]


# As arestas que só existem com uma configuração do job.
CONDICOES: dict[tuple[str, str], Callable[[dict], bool]] = {
    # O braço puro do SWE-bench (grafo_puro.py): o job do benchmark que só roda o Coder.
    ("code", "puro"): lambda c: c["ticket"].get("kind") == "benchmark" and bool(c["ticket"].get("puro")),
    ("fix", "replan"): _flag("fix_exige_diff"),
    # A triagem que age (o núcleo pôs decisao:triagem em guarda): a mesma falha três rodadas vai ao Planner.
    ("gates", "replan"): lambda c: bool(c.get("triagem")),
    # O Auditor da prova só no item com critério, com a esteira nova criterio_auditado (grafo_auditoria.auditar).
    ("critique", "auditoria"): lambda c: "criterio_auditado" in c["flags"] and c["ticket"].get("kind") == "projeto"
    and bool(c["ticket"].get("item")) and not c["ticket"].get("resolver_conflito"),
    ("deliver", "release"): lambda c: bool(c.get("vvcloud")),
    # O item que patina se divide só com a esteira nova dividir, num item de projeto (grafo_dividir.desviar).
    **{par: (lambda c: "dividir" in c["flags"] and c["ticket"].get("kind") == "projeto" and bool(c["ticket"].get("item"))
             and not c["ticket"].get("resolver_conflito"))
       for par in (("gates", "dividir"), ("critique", "dividir"), ("auditoria", "dividir"))},
}

# Os subpassos: "antes" fica antes do passo (o que chegava nele chega no subpasso), "depois" fica depois (o que saía dele
# sai do subpasso), "ramo" sai do passo sem voltar, "dentro" é um selo no nó. "falhas" são as arestas que saem do
# subpasso quando ele reprova (o mesmo destino do passo quando reprova). Os do worker (smoke, testes, revisor) ele
# declara ao rodar ("[subpasso] smoke ok" no log do passo); os outros o orquestrador sabe pelo passo e pelo resultado.
SUBPASSOS: list[dict[str, Any]] = [
    {"id": "fluxo", "nome": "Mapa do fluxo", "passo": "plan", "lugar": "antes",
     "quando": lambda c: "mapa_fluxo" in c["flags"] and c["ticket"].get("kind") == "projeto" and not c["ticket"].get("resolver_conflito")},
    {"id": "discover", "nome": "Descobrir", "passo": "plan", "lugar": "depois",
     "quando": lambda c: "descobrir" in c["flags"] and bool(c["ticket"].get("descobrir"))},
    {"id": "spec", "nome": "Especificar", "passo": "code", "lugar": "antes",
     "quando": lambda c: "especificar" in c["flags"] and not c["ticket"].get("resolver_conflito")},
    {"id": "smoke", "nome": "Smoke", "passo": "gates", "lugar": "antes", "quando": _flag("smoke_antes"),
     "falhas": [("fix", "nao_alcancado"), ("gates_failed", "sem correções")]},
    {"id": "uma_passada", "nome": "uma passada", "passo": "gates", "lugar": "dentro",
     "quando": lambda c: "gate_uma_passada" in c["flags"] and bool(c["ticket"].get("gates_completos"))},
    {"id": "revisor", "nome": "Revisor junto", "passo": "gates", "lugar": "dentro", "quando": lambda c: bool(c.get("revisor_paralelo"))},
    {"id": "visual", "nome": "visual", "passo": "critique", "lugar": "dentro", "quando": _flag("visual_fechada")},
    {"id": "verificado", "nome": "bloqueante verificado", "passo": "critique", "lugar": "dentro", "quando": _flag("verificar_bloqueantes")},
    {"id": "memoria", "nome": "provas parecidas", "passo": "plan", "lugar": "dentro",
     "quando": lambda c: "memoria_itens" in c["flags"] and c["ticket"].get("kind") == "projeto" and bool(c["ticket"].get("item"))},
    {"id": "criterio", "nome": "critério como teste", "passo": "plan", "lugar": "dentro",
     "quando": lambda c: "criterio_no_plano" in c["flags"] and c["ticket"].get("kind") == "projeto" and not c["ticket"].get("resolver_conflito")},
    {"id": "explorador", "nome": "explorador", "passo": "fix", "lugar": "dentro", "quando": _flag("explorador")},
    {"id": "escalar", "nome": "sobe de modelo", "passo": "fix", "lugar": "dentro", "quando": _flag("escalar_modelo")},
    {"id": "documentar", "nome": "Documentar", "passo": "deliver", "lugar": "ramo",
     "quando": lambda c: "documentar" in c["flags"] and c["ticket"].get("kind") == "projeto"},
]
NOMES.update({s["id"]: s["nome"] for s in SUBPASSOS})


@lru_cache(maxsize=1)
def compilado() -> tuple[tuple[str, ...], tuple[tuple[str, str, bool], ...]]:
    """Os nós e as arestas (de, para, condicional) do StateGraph do job, como o LangGraph compilou."""
    from . import graph

    g = graph.build(None).get_graph()
    return tuple(g.nodes), tuple((e.source, e.target, bool(e.conditional)) for e in g.edges)


def contexto(job: dict) -> dict:
    """O que decide o grafo deste job: o ticket, a esteira nova do projeto, o VVCloud do repositório e o Revisor junto."""
    t = job.get("ticket") or {}
    projeto = t.get("projeto") if t.get("kind") == "projeto" else None
    vv = db.one("SELECT vvcloud_app FROM repos WHERE name = %s", job.get("repo")) if job.get("repo") else None
    rp = db.one("SELECT revisor_paralelo FROM projetos WHERE id = %s", projeto) if projeto else None
    from . import nucleo_decisoes
    return {"ticket": t, "flags": esteira_nova.ligadas(projeto, t.get("item") if projeto else None), "vvcloud": bool((vv or {}).get("vvcloud_app")),
            "triagem": nucleo_decisoes.age("triagem"),
            "revisor_paralelo": bool((rp or {}).get("revisor_paralelo")) and not t.get("resolver_conflito")}


def resolver(ctx: dict, base: tuple | None = None) -> dict:
    """O grafo do job: {nos, arestas, linha, dentro, esteira_nova}. linha é o caminho mais longo do início ao fim (a linha
    de cima do desenho); os outros nós ficam embaixo, perto de quem leva a eles."""
    nos_g, arestas_g = base or compilado()
    arestas = [{"de": a, "para": b, "condicional": c, "rotulo": ROTULOS.get((a, b))}
               for a, b, c in arestas_g if (a, b) not in CONDICOES or CONDICOES[(a, b)](ctx)]
    nos = [{"id": n, "nome": NOMES.get(n, n), "tipo": "fim" if n in FINS else "passo"} for n in nos_g if n not in (INICIO, FIM)]
    dentro: dict[str, list[dict]] = {}
    for s in SUBPASSOS:
        if s["passo"] not in nos_g or not s["quando"](ctx):
            continue
        sid, p = s["id"], s["passo"]
        if s["lugar"] == "dentro":
            dentro.setdefault(p, []).append({"id": sid, "nome": s["nome"]})
            continue
        nos.append({"id": sid, "nome": s["nome"], "tipo": "subpasso", "passo": p, "lugar": s["lugar"]})
        if s["lugar"] == "antes":
            for e in arestas:
                if e["para"] == p:
                    e["para"] = sid
            arestas.append({"de": sid, "para": p, "condicional": True, "rotulo": "passou"})
        elif s["lugar"] == "depois":
            for e in arestas:
                if e["de"] == p:
                    e["de"] = sid
            arestas.append({"de": p, "para": sid, "condicional": False, "rotulo": None})
        else:
            arestas.append({"de": p, "para": sid, "condicional": False, "rotulo": "entrou"})
        arestas += [{"de": sid, "para": d, "condicional": True, "rotulo": r} for d, r in s.get("falhas") or []]
    # Só o que tem caminho a partir do início.
    vivos, fila = {INICIO}, [INICIO]
    while fila:
        n = fila.pop()
        for e in arestas:
            if e["de"] == n and e["para"] not in vivos:
                vivos.add(e["para"])
                fila.append(e["para"])
    arestas = [e for e in arestas if e["de"] in vivos]
    nos = [n for n in nos if n["id"] in vivos]
    return {"nos": nos, "arestas": [e for e in arestas if INICIO not in (e["de"], e["para"])],
            "linha": _linha(arestas), "dentro": dentro, "esteira_nova": sorted(ctx.get("flags") or [])}


def _linha(arestas: list[dict]) -> list[str]:
    """O caminho simples mais longo do início ao fim, sem os nós de fim (o caminho feliz do job)."""
    saem: dict[str, list[str]] = {}
    for e in arestas:
        if e["para"] not in FINS:
            saem.setdefault(e["de"], []).append(e["para"])
    melhor: list[str] = []

    def andar(n: str, caminho: list[str]) -> None:
        nonlocal melhor
        if n == FIM:
            if len(caminho) > len(melhor):
                melhor = list(caminho)
            return
        for p in saem.get(n, []):
            if p not in caminho:
                caminho.append(p)
                andar(p, caminho)
                caminho.pop()

    andar(INICIO, [])
    return [n for n in melhor if n != FIM]


def do_job(job: dict) -> dict:
    return resolver(contexto(job))


@router.get("/api/jobs/{job_id}/grafo")
def grafo_do_job(job_id: int):
    job = db.one("SELECT id, repo, ticket FROM jobs WHERE id = %s", job_id)
    if job is None:
        raise HTTPException(404)
    return do_job(job)
