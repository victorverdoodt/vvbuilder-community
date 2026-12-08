"""Várias réplicas do orquestrador sobre o mesmo Postgres: quem conduz cada job, quem roda as tarefas de fundo e os
avisos entre elas.

Cada réplica tem um nome (VVBUILDER_REPLICA, senão o hostname) e se anuncia na tabela replicas a cada poucos segundos.

  - **Dono do job**: a réplica que conduz um job (o grafo, a análise de log, o deploy) grava o nome em jobs.driver e
    renova jobs.driver_seen enquanto conduz. Outra réplica só toma o job quando esse sinal passa de LEASE_S (a dona
    caiu): o líder adota os jobs órfãos e retoma do último checkpoint. A dona que volta depois de perder o job para de
    conduzi-lo no próximo passo (graph.dispatch pergunta lost()).
  - **Líder**: uma réplica só (pg_try_advisory_lock numa conexão própria) roda o que não pode rodar em dobro: a consulta
    das fontes de tickets e das branches, o reaper dos leases, o exportador do Langfuse e a adoção dos jobs órfãos.
    Caiu a conexão do líder, o Postgres solta o lock e outra réplica assume em até ELECTION_S.
  - **Avisos** (LISTEN/NOTIFY): o passo que muda de status acorda quem espera por ele (graph.dispatch) na hora, sem a
    consulta de 1 s; o webhook de push que chega numa réplica qualquer acorda a consulta das branches no líder; o passo
    ou o job que muda acorda o painel ao vivo (ao_vivo.py) de todas as réplicas.

Webhooks e painel atendem em qualquer réplica: o que eles criam (job, ticket) é único no banco.
"""

from __future__ import annotations

import os
import socket
import threading
import time
from contextlib import contextmanager
from typing import Callable

import psycopg

from . import db

NAME = (os.environ.get("VVBUILDER_REPLICA") or socket.gethostname()).strip()[:100]
LEASE_S = 30
ELECTION_S = 5
LOCK_KEY = 0x5656_4255  # "VVBU": o lock do líder

SCHEMA = """
CREATE TABLE IF NOT EXISTS replicas (
  name text PRIMARY KEY,
  started_at timestamptz NOT NULL DEFAULT now(),
  seen_at timestamptz NOT NULL DEFAULT now(),
  leader boolean NOT NULL DEFAULT false,
  leader_pid int
);
ALTER TABLE replicas ADD COLUMN IF NOT EXISTS leader_pid int;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS driver text;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS driver_seen timestamptz;
CREATE INDEX IF NOT EXISTS jobs_driver ON jobs (driver) WHERE driver IS NOT NULL;
-- O passo mudou de status: quem espera por ele (graph.dispatch, em qualquer réplica) acorda na hora.
CREATE OR REPLACE FUNCTION tasks_notify() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' OR NEW.status IS DISTINCT FROM OLD.status THEN
    PERFORM pg_notify('vvb_task', NEW.job_id || ':' || NEW.key);
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS tasks_notify ON tasks;
CREATE TRIGGER tasks_notify AFTER INSERT OR UPDATE OF status ON tasks FOR EACH ROW EXECUTE FUNCTION tasks_notify();
"""

_driving: set[int] = set()
_lost: set[int] = set()
_lock = threading.Lock()
_leader = threading.Event()
_waiters: dict[str, list[threading.Event]] = {}
_handlers: dict[str, list[Callable[[str], None]]] = {}


def init() -> None:
    db.script(SCHEMA)
    db.q("""INSERT INTO replicas (name) VALUES (%s) ON CONFLICT (name) DO UPDATE SET started_at = now(), seen_at = now(), leader = false""", NAME)
    threading.Thread(target=_heartbeat, daemon=True, name="replica").start()
    threading.Thread(target=_elect, daemon=True, name="leader").start()
    threading.Thread(target=_listen, daemon=True, name="notify").start()


# ------------------------------------------------------------------ dono do job

def claim(job_id: int) -> bool:
    """Esta réplica passa a conduzir o job, se ninguém conduz (ou quem conduzia sumiu)."""
    row = db.one(f"""UPDATE jobs SET driver = %s, driver_seen = now() WHERE id = %s
                     AND (driver IS NULL OR driver = %s OR driver_seen < now() - make_interval(secs => {LEASE_S}))
                     RETURNING id""", NAME, job_id, NAME)
    if row is None:
        return False
    with _lock:
        _driving.add(job_id)
        _lost.discard(job_id)
    return True


def release(job_id: int) -> None:
    with _lock:
        _driving.discard(job_id)
        lost = job_id in _lost
        _lost.discard(job_id)
    if not lost:
        db.q("UPDATE jobs SET driver = NULL, driver_seen = NULL WHERE id = %s AND driver = %s", job_id, NAME)


def lost(job_id: int) -> bool:
    """O job passou para outra réplica (esta ficou sem sinal mais que o lease): quem o conduz aqui deve parar. Confere no
    banco, porque a réplica que volta de um congelamento pode olhar o passo antes do heartbeat perceber a perda."""
    with _lock:
        if job_id in _lost:
            return True
        if job_id not in _driving:
            return False  # quem chama não conduz o job por aqui (a documentação de um job já em produção, por exemplo)
    row = db.one("SELECT driver FROM jobs WHERE id = %s", job_id)
    if row is not None and row["driver"] != NAME:
        with _lock:
            _lost.add(job_id)
        return True
    return False


def driver_of(job_id: int) -> str | None:
    return (db.one(f"""SELECT driver FROM jobs WHERE id = %s AND driver_seen > now() - make_interval(secs => {LEASE_S})""", job_id) or {}).get("driver")


def spawn(job_id: int, target: Callable, *args, name: str = "job") -> bool:
    """Conduz o job numa thread desta réplica, se ela o pegar; solta o job no fim."""
    if not claim(job_id):
        return False

    def run() -> None:
        try:
            target(*args)
        finally:
            release(job_id)

    threading.Thread(target=run, daemon=True, name=name).start()
    return True


def _heartbeat() -> None:
    while True:
        try:
            with _lock:
                mine = list(_driving)
            db.q("UPDATE replicas SET seen_at = now(), leader = %s WHERE name = %s", _leader.is_set(), NAME)
            if mine:
                kept = {r["id"] for r in db.q("UPDATE jobs SET driver_seen = now() WHERE id = ANY(%s) AND driver = %s RETURNING id", mine, NAME)}
                gone = set(mine) - kept
                if gone:
                    with _lock:
                        _lost.update(gone)
                    db.log("replicas", f"{NAME} perdeu os jobs {sorted(gone)} (ficou sem sinal mais de {LEASE_S} s; outra réplica conduz)", "warn")
        except Exception as e:
            print(f"[replicas] heartbeat falhou: {e}", flush=True)
        time.sleep(max(1, LEASE_S // 3))


# ------------------------------------------------------------------ líder

def is_leader() -> bool:
    return _leader.is_set()


def wait_leader(timeout: float) -> bool:
    return _leader.wait(timeout)


def _elect() -> None:
    conn = None
    while True:
        try:
            if conn is None or conn.closed:
                conn = psycopg.connect(db.DATABASE_URL, autocommit=True)
            if not _leader.is_set():
                if conn.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,)).fetchone()[0]:
                    _leader.set()
                    db.q("UPDATE replicas SET leader = (name = %s), leader_pid = CASE WHEN name = %s THEN %s::int END", NAME, NAME, conn.info.backend_pid)
                    db.log("replicas", f"{NAME} é o líder (consultas, reaper, Langfuse e adoção de jobs)")
                else:
                    _depose_hung()
            else:
                conn.execute("SELECT 1")  # a conexão do lock segue viva: continua líder
        except Exception as e:
            if _leader.is_set():
                print(f"[replicas] {NAME} perdeu a liderança: {e}", flush=True)
            _leader.clear()
            try:
                if conn is not None:
                    conn.close()
            except Exception:
                pass
            conn = None
        time.sleep(ELECTION_S)


def _depose_hung() -> None:
    """O líder parou de dar sinal mas a conexão dele segue aberta (processo congelado, máquina sem rede com o TCP de pé):
    o Postgres não solta o lock sozinho. Encerrar a conexão dele solta, e outra réplica assume na rodada seguinte."""
    row = db.one(f"""SELECT name, leader_pid FROM replicas WHERE leader AND name <> %s AND leader_pid IS NOT NULL
                     AND seen_at < now() - make_interval(secs => {LEASE_S})""", NAME)
    if row is None:
        return
    db.q("""SELECT pg_terminate_backend(l.pid) FROM pg_locks l WHERE l.locktype = 'advisory' AND l.granted
            AND l.objid = %s AND l.pid = %s""", LOCK_KEY & 0xFFFFFFFF, row["leader_pid"])
    db.q("UPDATE replicas SET leader = false WHERE name = %s", row["name"])
    db.log("replicas", f"{row['name']} era o líder e está sem sinal há mais de {LEASE_S} s: a conexão dele foi encerrada", "warn")


def leader_loop(name: str, fn: Callable[[], None], every_s: float) -> None:
    """Uma tarefa de fundo que só o líder roda: as réplicas seguidoras esperam a vez. Todas no mesmo escalonador
    (tique.py), com a cadência de cada uma."""
    from . import tique
    tique.registrar(name, fn, every_s)


def orphans() -> list[dict]:
    """Jobs em andamento que ninguém conduz: a réplica dona caiu (sem sinal há mais que o lease) ou o job é de antes das réplicas."""
    return db.q(f"""SELECT id, agent, ticket FROM jobs WHERE status IN ('queued', 'running')
                    AND (driver IS NULL OR driver_seen < now() - make_interval(secs => {LEASE_S}))
                    AND updated_at < now() - make_interval(secs => {LEASE_S}) ORDER BY id""")


# ------------------------------------------------------------------ avisos (LISTEN/NOTIFY)

def notify(channel: str, payload: str) -> None:
    db.q("SELECT pg_notify(%s, %s)", channel, payload)


def on(channel: str, fn: Callable[[str], None]) -> None:
    _handlers.setdefault(channel, []).append(fn)


@contextmanager
def task_waiter(job_id: int, key: str):
    """Um aviso para quando o passo mudar de status. Registrado antes de olhar o banco, para nenhum aviso cair no meio."""
    k = f"{job_id}:{key}"
    ev = threading.Event()
    with _lock:
        _waiters.setdefault(k, []).append(ev)
    try:
        yield ev
    finally:
        with _lock:
            lst = _waiters.get(k) or []
            if ev in lst:
                lst.remove(ev)
            if not lst:
                _waiters.pop(k, None)


def _task_changed(payload: str) -> None:
    with _lock:
        for ev in _waiters.get(payload, []):
            ev.set()


def _listen() -> None:
    on("vvb_task", _task_changed)
    while True:
        try:
            with psycopg.connect(db.DATABASE_URL, autocommit=True) as conn:
                for ch in ("vvb_task", "vvb_wake", "vvb_job", "vvb_decisao"):
                    conn.execute(f"LISTEN {ch}")
                # Reconectou: quem esperava pode ter perdido um aviso, confere o banco.
                with _lock:
                    for evs in _waiters.values():
                        for ev in evs:
                            ev.set()
                for n in conn.notifies():
                    for fn in _handlers.get(n.channel, []):
                        try:
                            fn(n.payload)
                        except Exception as e:
                            print(f"[replicas] aviso {n.channel} falhou: {e}", flush=True)
        except Exception as e:
            print(f"[replicas] LISTEN caiu: {e}; reconectando", flush=True)
            time.sleep(2)


def status() -> list[dict]:
    return db.q(f"""SELECT name, started_at, seen_at, leader, seen_at > now() - make_interval(secs => {LEASE_S}) AS online,
                           (SELECT count(*) FROM jobs j WHERE j.driver = r.name) AS jobs
                    FROM replicas r WHERE seen_at > now() - interval '1 hour' ORDER BY name""")
