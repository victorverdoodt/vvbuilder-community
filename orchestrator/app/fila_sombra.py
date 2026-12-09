"""A sombra da camada global na fila: em cada claim, qual task a fórmula (alocacao.alocar) daria contra a que a ordem
de hoje (api_worker.ORDEM: fila justa entre clientes, passo e chegada) deu. Fase 2 da esteira que decide sozinha;
a fila não muda.

Os candidatos são as tasks na fila que a faixa do worker aceita (os passos dele), mais a escolhida; a máquina, a
arquitetura e a memória que o claim também filtra ficam de fora (a aproximação desta sombra). Para cada um:

    cliente     o client_id do job (sem cliente, o repositório): é entre eles que o piso e o enchimento dividem
    CoD         a primeira aproximação: o passo mais perto da entrega vale mais (CUSTO_DO_PASSO), como a ordem de hoje
    desbloqueio os itens do projeto que dependem do item do job, pelo DAG de depende_de (alocacao.desbloqueio)
    esforço     a mediana do tempo do passo nos últimos 30 dias, em horas (sem histórico, 0,25 h)
    espera      desde que a task entrou na fila

O uso de cada cliente é o que ele tem rodando agora; a capacidade, o que roda mais a vaga deste claim. A decisão "fila"
fecha na hora, com se a fórmula concordou e quanto a escolhida e a da fórmula esperavam: o resultado que mede o ganho
(o tempo até a entrega) vem depois, quando o ponto sair da sombra. Nunca segura o claim.
"""

from __future__ import annotations

import time
from typing import Any

from . import alocacao, db, decisoes

CUSTO_DO_PASSO = {"deploy": 4.0, "release": 4.0, "app_tag": 4.0, "docs": 3.0, "analyze": 2.5, "critique": 2.0, "fix": 1.5}
ESFORCO_PADRAO_H = 0.25
MAX_CANDIDATOS = 200
_esforco_cache: tuple[float, dict[str, float]] = (0.0, {})


def custo(step: str) -> float:
    return CUSTO_DO_PASSO.get(step, 1.0)


def escolher(candidatos: list[dict], rodando: dict[str, int], p: alocacao.Params = alocacao.Params()) -> dict[str, Any]:
    """Pura: a task que a camada global poria na vaga, e o rho de cada uma. candidatos: id, cliente, step, espera_h,
    esforco_h, desb; rodando: as tasks rodando por cliente."""
    rhos, pedidos = {}, []
    for c in candidatos:
        vencido, rho = alocacao.prioridade(custo(c["step"]), c.get("desb", 0.0), c.get("esforco_h") or ESFORCO_PADRAO_H,
                                           c.get("espera_h", 0.0), p.espera_max_h, p)
        rhos[c["id"]] = round(rho, 3)
        pedidos.append(alocacao.Pedido(str(c["id"]), str(c["cliente"]), 1, rho=rho, vencido=vencido))
    ids = {str(c["cliente"]) for c in candidatos} | set(map(str, rodando))
    clientes = [alocacao.Cliente(k, uso={"cpu": float(rodando.get(k, 0))}) for k in sorted(ids)]
    cap = {"cpu": float(sum(rodando.values()) + 1)}
    entrou = alocacao.alocar(clientes, pedidos, cap, {"cpu": 1.0}, p)
    return {"id": int(entrou[0].id) if entrou else None, "rho": rhos}


def desbloqueios(itens: list[dict]) -> dict[str, float]:
    """Por item do projeto, o que ele destrava no DAG (cada dependente com CoD 1)."""
    dependentes: dict[str, list[str]] = {}
    for i in itens:
        for d in i.get("depende_de") or []:
            dependentes.setdefault(str(d), []).append(str(i.get("id")))
    cod = {str(i.get("id")): 1.0 for i in itens}
    return {k: alocacao.desbloqueio(k, dependentes, cod) for k in cod}


def _esforcos() -> dict[str, float]:
    global _esforco_cache
    if time.monotonic() - _esforco_cache[0] < 600:
        return _esforco_cache[1]
    rows = db.q("""SELECT step, percentile_cont(0.5) WITHIN GROUP (ORDER BY EXTRACT(EPOCH FROM finished_at - claimed_at)) AS s
                   FROM tasks WHERE status = 'done' AND claimed_at IS NOT NULL AND finished_at > now() - interval '30 days'
                   GROUP BY step""")
    _esforco_cache = (time.monotonic(), {r["step"]: float(r["s"]) / 3600 for r in rows if r["s"]})
    return _esforco_cache[1]


def candidatos(task_id: int, steps: list[str] | None) -> list[dict]:
    rows = db.q("""SELECT t.id, t.step, t.job_id, EXTRACT(EPOCH FROM now() - t.created_at) / 3600 AS espera_h,
                          coalesce(j.client_id::text, j.repo) AS cliente, j.ticket->>'projeto' AS projeto, j.ticket->>'item' AS item
                   FROM tasks t JOIN jobs j ON j.id = t.job_id
                   WHERE (t.status = 'queued' AND (%s::text[] IS NULL OR t.step = ANY(%s::text[]))) OR t.id = %s
                   ORDER BY t.id LIMIT %s""", steps, steps, task_id, MAX_CANDIDATOS)
    esf = _esforcos()
    projs = {r["projeto"] for r in rows if r["projeto"] and str(r["projeto"]).isdigit()}
    desb: dict[str, dict[str, float]] = {}
    if projs:
        for p in db.q("SELECT id, itens FROM projetos WHERE id = ANY(%s)", [int(x) for x in projs]):
            desb[str(p["id"])] = desbloqueios(p["itens"] or [])
    return [{"id": r["id"], "step": r["step"], "job_id": r["job_id"], "cliente": r["cliente"], "espera_h": float(r["espera_h"] or 0),
             "esforco_h": esf.get(r["step"]), "desb": desb.get(str(r["projeto"]), {}).get(str(r["item"]), 0.0)} for r in rows]


def rodando_por_cliente() -> dict[str, int]:
    return {r["cliente"]: int(r["n"]) for r in db.q("""SELECT coalesce(j.client_id::text, j.repo) AS cliente, count(*) AS n
                                                       FROM tasks t JOIN jobs j ON j.id = t.job_id WHERE t.status = 'running'
                                                       GROUP BY 1""")}


def registrar(task: dict, steps: list[str] | None) -> int | None:
    """Depois do claim: grava a decisão "fila" (a escolha de hoje contra a da fórmula) só quando havia o que escolher."""
    try:
        cs = candidatos(task["id"], steps)
        if len(cs) < 2:
            return None
        rodando = rodando_por_cliente()
        rodando_sem = {**rodando}  # a escolhida já está como running: a vaga é antes dela
        meu = next((c for c in cs if c["id"] == task["id"]), None)
        if meu and rodando_sem.get(meu["cliente"]):
            rodando_sem[meu["cliente"]] -= 1
        r = escolher(cs, rodando_sem)
        por_id = {c["id"]: c for c in cs}
        modelo = por_id.get(r["id"])
        job = db.one("SELECT id, repo, ticket FROM jobs WHERE id = %s", task["job_id"]) or {}
        from . import triagem

        did = decisoes.registrar("fila", str(task["id"]), regra=str(task["id"]), modelo=str(r["id"]) if r["id"] else None,
                                 opcoes=[str(c["id"]) for c in cs[:50]], job_id=task["job_id"], task_key=task.get("key"),
                                 repo=job.get("repo"), projeto=triagem.projeto_do(job),
                                 contexto={"candidatos": len(cs), "clientes": len({c["cliente"] for c in cs}),
                                           "rodando": sum(rodando_sem.values()), "passo_regra": task.get("step"),
                                           "passo_modelo": modelo["step"] if modelo else None,
                                           "rho_regra": r["rho"].get(task["id"]), "rho_modelo": r["rho"].get(r["id"])})
        if did:
            decisoes.fechar(did, {"concorda": r["id"] == task["id"],
                                  "espera_regra_min": round(por_id[task["id"]]["espera_h"] * 60, 1) if task["id"] in por_id else None,
                                  "espera_modelo_min": round(modelo["espera_h"] * 60, 1) if modelo else None,
                                  "mesmo_cliente": bool(modelo and meu and modelo["cliente"] == meu["cliente"])}, None)
        return did
    except Exception as e:
        db.log("decisoes", f"task #{task.get('id')}: sombra da fila não gravada: {e}", "warn")
        return None
