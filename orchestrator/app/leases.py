"""Lease dos passos e retomada em outra máquina.

O worker que roda um passo dá sinal a cada poucos segundos (o ping do log, POST /tasks/<id>/events). Passo sem sinal
há mais de LEASE_S (padrão 90 s) volta para a fila: o worker morreu, perdeu a rede ou a máquina sumiu. Depois
de MAX_ATTEMPTS (padrão 3) tentativas o passo falha, para um passo que derruba o worker não rodar para
sempre. O worker antigo, se voltar, fica sabendo pelo ping ("lost") e o resultado dele é recusado.

O job fica na máquina que o pegou (jobs.worker), porque o checkout está no disco dela. Se essa máquina some (sem
heartbeat há mais de um lease), outra pode pegar o próximo passo: ela refaz a pasta a partir do checkpoint que o worker
grava depois de cada passo que muda o código (job_checkpoints: o commit de base e o patch do que o agente fez, ou o
commit entregue depois da entrega).
"""

from __future__ import annotations

import os
import threading
import time

from . import db, replicas

LEASE_S = 90
MAX_ATTEMPTS = 3
CHECKPOINT_MAX = 20 * 1024 * 1024

SCHEMA = """
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS heartbeat_at timestamptz;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS attempts int NOT NULL DEFAULT 0;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS worker text;
CREATE TABLE IF NOT EXISTS job_checkpoints (
  job_id int PRIMARY KEY REFERENCES jobs(id),
  base text NOT NULL,
  ref text,
  patch text NOT NULL DEFAULT '',
  merge_head text,
  task_key text,
  worker text,
  updated_at timestamptz NOT NULL DEFAULT now()
);
-- Voltar a uma rodada (rodadas.py): o estado de cada Coder e Fixer, e o checkpoint que a próxima máquina refaz mesmo tendo a pasta.
CREATE TABLE IF NOT EXISTS job_rodadas (
  job_id int NOT NULL REFERENCES jobs(id),
  task_key text NOT NULL,
  base text NOT NULL,
  ref text,
  patch text NOT NULL DEFAULT '',
  merge_head text,
  em timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (job_id, task_key)
);
ALTER TABLE job_checkpoints ADD COLUMN IF NOT EXISTS forcar boolean NOT NULL DEFAULT false;
-- Jobs de antes do lease: a máquina deles é a do último passo que rodou.
UPDATE jobs j SET worker = t.worker
  FROM (SELECT DISTINCT ON (job_id) job_id, worker FROM tasks WHERE worker IS NOT NULL ORDER BY job_id, id DESC) t
 WHERE j.id = t.job_id AND j.worker IS NULL;
"""


def init() -> None:
    db.script(SCHEMA)
    threading.Thread(target=reaper, daemon=True, name="leases").start()


def alive_sql(column: str) -> str:
    """Condição SQL: a máquina em <column> está viva (heartbeat dentro do lease)."""
    return f"EXISTS (SELECT 1 FROM workers wl WHERE wl.name = {column} AND wl.last_seen > now() - make_interval(secs => {LEASE_S}))"


def heartbeat(task_id: int, worker: str | None) -> dict | None:
    """O ping do passo: renova o lease se o passo ainda é desse worker. Devolve status e dono atual."""
    return db.one("""UPDATE tasks SET heartbeat_at = CASE WHEN status = 'running' AND (%s::text IS NULL OR worker = %s) THEN now() ELSE heartbeat_at END
                     WHERE id = %s RETURNING job_id, key, status, worker""", worker, worker, task_id)


def expire() -> list[dict]:
    """Passos sem sinal há mais de um lease: voltam para a fila (ou falham depois do limite de tentativas)."""
    out = []
    stale = f"status = 'running' AND COALESCE(heartbeat_at, claimed_at) < now() - make_interval(secs => {LEASE_S})"
    for t in db.q(f"""UPDATE tasks SET status = 'failed', finished_at = now(),
                        error = 'o worker parou de responder ' || (attempts + 1) || ' vezes neste passo (' || COALESCE(worker, '?') || ')'
                      WHERE {stale} AND attempts + 1 >= %s RETURNING id, job_id, key, worker, attempts""", MAX_ATTEMPTS):
        db.event(t["job_id"], "error", f"{t['key']}: {t['worker']} parou de responder; {t['attempts'] + 1} tentativas, o passo falhou", t["key"])
        out.append({**t, "failed": True})
    for t in db.q(f"""UPDATE tasks SET status = 'queued', claimed_at = NULL, heartbeat_at = NULL, attempts = attempts + 1
                      WHERE {stale} RETURNING id, job_id, key, worker, attempts"""):
        db.event(t["job_id"], "info", f"{t['key']}: {t['worker']} parou de responder há mais de {LEASE_S} s; o passo volta para a fila "
                                      f"(tentativa {t['attempts'] + 1} de {MAX_ATTEMPTS})", t["key"])
        out.append(t)
    return out


def em_carencia(lider_desde: float | None, agora: float) -> bool:
    """Logo depois de o orquestrador subir (ou de esta réplica virar líder), os passos ficam sem sinal só porque ninguém
    recebia os pings: os workers voltam a mandar em segundos. Durante um lease inteiro, nada é dado como perdido
    (DW3, 03/11: o reboot do operador derrubou cinco jobs que seguiam rodando nas máquinas)."""
    return lider_desde is None or agora - lider_desde < LEASE_S


def reaper() -> None:
    lider_desde: float | None = None
    while True:
        if not replicas.wait_leader(replicas.ELECTION_S):
            lider_desde = None
            continue  # só o líder devolve passos à fila
        if lider_desde is None:
            lider_desde = time.monotonic()
        if em_carencia(lider_desde, time.monotonic()):
            time.sleep(5)
            continue
        try:
            for t in expire():
                db.log("orchestrator", f"job #{t['job_id']}: passo {t['key']} sem sinal de {t['worker']}" + (" falhou" if t.get("failed") else " voltou para a fila"),
                       "warn")
        except Exception as e:
            db.log("orchestrator", f"lease: {e}", "error")
        time.sleep(15)


def take(job_id: int, worker: str) -> str | None:
    """O job passa a ser desse worker. Devolve a máquina anterior quando ela mudou (o job migrou)."""
    row = db.one("""UPDATE jobs j SET worker = %s FROM (SELECT worker AS before FROM jobs WHERE id = %s FOR UPDATE) b
                    WHERE j.id = %s RETURNING b.before""", worker, job_id, job_id)
    before = (row or {}).get("before")
    return before if before and before != worker else None


def checkpoint_info(job_id: int) -> dict | None:
    return db.one("SELECT base, ref, task_key, worker, updated_at, length(patch) AS size, forcar FROM job_checkpoints WHERE job_id = %s", job_id)
