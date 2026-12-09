"""A condução dos jobs pelo grafo nesta réplica: quem roda, o grafo compilado, começar, retomar e adotar."""

from __future__ import annotations

import threading
import traceback

from fastapi import HTTPException
from langgraph.types import Command

from . import autoajuste_proponente, conversa_painel, db, extensoes, externo, graph, replicas, tickets, trem


compiled = None
running: set[int] = set()
running_lock = threading.Lock()
def adopt(jobs: list[dict]) -> None:
    """Jobs em andamento sem réplica que os conduza continuam aqui, do último checkpoint. Os de deploy por branch
    (agente "deploy", da extensão de entrega) não têm grafo: o que parou no meio fica como falha. Os jobs sem grafo de
    uma extensão (extensoes.retomar, como a análise de erro do ar) voltam a esperar o mesmo passo na fila. Os de deploy
    pelo GitHub Actions e no Kubernetes ficam com o líder, que acompanha o deploy (deploy_actions.py, deploy_kubernetes.py)."""
    for job in jobs:
        if job["agent"] == "deploy":
            if replicas.claim(job["id"]):
                db.set_job(job["id"], status="release_failed", current_step=None)
                db.event(job["id"], "error", "O orquestrador que conduzia este deploy parou no meio: refaça pelo Retomar.")
                replicas.release(job["id"])
            continue
        if (job.get("ticket") or {}).get("kind") in ("deploy_actions", "deploy_kubernetes"):
            continue  # o líder acompanha o deploy (deploy_actions.py, deploy_kubernetes.py), sem grafo
        try:
            if retomar := extensoes.pronto().retomar.get((job.get("ticket") or {}).get("kind")):  # ex.: a análise de log
                retomar(job["id"])
            elif (job.get("ticket") or {}).get("kind") == "externo":
                externo.resume(job["id"])
            elif (job.get("ticket") or {}).get("kind") == conversa_painel.KIND:
                conversa_painel.retomar(job["id"])
            elif (job.get("ticket") or {}).get("kind") == "trem":
                trem.resume(job["id"])
            elif (job.get("ticket") or {}).get("kind") == "autoajuste":
                autoajuste_proponente.resume(job["id"])
            else:
                start(job["id"], None)
            db.log("replicas", f"job #{job['id']} retomado em {replicas.NAME}")
        except HTTPException:
            pass  # outra réplica pegou antes


def resume_job(job_id: int) -> None:
    """Job parado pelo botão de parar os agentes (budget.py) volta de onde parou: a análise de log pela fila dela, o resto pelo grafo."""
    kind = ((db.one("SELECT ticket FROM jobs WHERE id = %s", job_id) or {}).get("ticket") or {}).get("kind")
    if retomar := extensoes.pronto().retomar.get(kind):
        retomar(job_id)
    elif kind == "externo":
        externo.resume(job_id)
    elif kind == conversa_painel.KIND:
        conversa_painel.retomar(job_id)
    elif kind == "trem":
        trem.resume(job_id)
    elif kind == "autoajuste":
        autoajuste_proponente.resume(job_id)
    else:
        start(job_id, None)


def start(job_id: int, resume: dict | None) -> None:
    with running_lock:
        if job_id in running:
            raise HTTPException(409, "O job já está rodando.")
        # Várias réplicas: o job é conduzido por uma só (replicas.py).
        if not replicas.claim(job_id):
            raise HTTPException(409, f"O job já está rodando na réplica {replicas.driver_of(job_id) or '?'}.")
        running.add(job_id)
    threading.Thread(target=drive, args=(job_id, resume), daemon=True).start()


def drive(job_id: int, resume: dict | None) -> None:
    config = {"configurable": {"thread_id": f"job-{job_id}"}}
    try:
        snapshot = compiled.get_state(config)
        if resume is not None:
            arg = Command(resume=resume)
        elif snapshot.values:
            arg = None  # retoma do checkpoint
        else:
            arg = {"job_id": job_id}
        if not db.job_rodando(job_id):
            return  # cancelado antes de a condução começar
        db.q("UPDATE jobs SET result = result - 'falha' WHERE id = %s AND result ? 'falha'", job_id)
        compiled.invoke(arg, config)
        snapshot = compiled.get_state(config)
        if snapshot.next:
            db.set_job(job_id, status="awaiting_production" if "production" in snapshot.next
                       else "awaiting_answer" if "question" in snapshot.next else "awaiting_approval")
    except graph.Cancelled:
        pass
    except Exception as e:
        traceback.print_exc()
        db.event(job_id, "error", f"Job falhou: {e}")
        # O projeto (projetos.falha_por_tempo) separa o passo que falhou da exceção da esteira (o orquestrador reiniciando,
        # o banco fora): esta não gasta tentativa do item.
        try:
            db.q("""UPDATE jobs SET result = jsonb_set(coalesce(result, '{}'), '{falha}', %s) WHERE id = %s""",
                 db.j({"erro": str(e)[:1000], "esteira": not isinstance(e, graph.StepFailed)}), job_id)
        except Exception:  # noqa: BLE001 - o banco fora: o job cai do mesmo jeito
            pass
        db.set_job(job_id, status="failed", current_step=None)
        db.log("orchestrator", f"job #{job_id} falhou: {e}", "error")
        tickets.notify(job_id, f"Parei por um erro da esteira, não do pedido. Use Retomar em {tickets.link(job_id)}")
    finally:
        with running_lock:
            running.discard(job_id)
        replicas.release(job_id)
