"""Recuperação só com prova: o orquestrador não dá um agente por parado sem prova, e não reinicia sem fim o passo que
não consegue começar.

Victor, 09/12, item 4 dos aprendizados do Orca. Três regras:

1. Silêncio ou tempo esgotado não provam que o agente parou. O passo sem sinal há mais de um lease (leases.LEASE_S)
   não volta para a fila: a máquina pode só ter perdido a rede, e o agente segue mexendo na pasta e pode empurrar a
   branch. Antes, o lease e o "devolver para a fila" do job parado davam o passo por morto, e a outra máquina rodava o
   mesmo passo junto com a primeira.
2. Parada sem confirmação vira "desconhecido" (tasks.desconhecido_em). Entra aí o passo sem sinal, o que o grafo
   desistiu de esperar (tempo esgotado: o passo é cancelado, mas a parada ainda não foi vista) e todo cancelamento de
   um passo que rodava (o gatilho tasks_parada_pedida). Enquanto houver passo desconhecido no job, nada mais do job é
   pego por uma máquina (claim) e o Retomar recusa (exigir_parados). Sai do desconhecido só com prova:

       o sinal volta          o ping do mesmo worker chega: o passo seguia rodando e continua (leases.heartbeat)
       o worker reiniciou     o boot do worker (api_worker.requeue_worker): o processo e os sandboxes de antes acabaram
       a máquina diz          o heartbeat da máquina viva lista os passos que ela roda (passos) e este não está
       o worker confirma      o passo cancelado termina pelo complete do worker que o rodava
       uma pessoa confirma    POST /api/tasks/{id}/parou, no painel

   O passo que rodava e foi provado parado volta para a fila (até leases.MAX_ATTEMPTS vezes, depois falha); o
   cancelado só fica confirmado.
3. Três falhas de início na mesma cadeia abrem um disjuntor que só a pessoa reabre. Falha de início é a tentativa que
   acaba sem ter começado o trabalho: o worker morreu (com prova) até INICIO_S depois de pegar o passo, a credencial do
   repositório falhou no claim, ou o passo falhou com erro de infraestrutura (o worker marca "infraestrutura:") até
   INICIO_S depois. A recusa do provedor (cota, roteador) e o erro do código do job não contam. A cadeia é o item do
   projeto (as tentativas do item, de job em job), a agenda (os disparos dela, agenda.py) ou o job fora de projeto; o
   passo é a chave sem os sufixos de repetição (-c2 da cota, -t1 do teto de turnos). Aberto, o passo da fila falha, o grafo não despacha nada da cadeia
   (exigir_fechado), o item do projeto para e o job parado escala para o dono. Reabre: o Retomar do job no painel, o
   Retomar do projeto ou POST /api/disjuntores/{id}/reabrir. O Retomar automático do job parado não reabre.

    GET  /api/disjuntores                 os disjuntores abertos (?todos=true: os últimos 100)
    POST /api/disjuntores/{id}/reabrir    a pessoa reabre ({"por"})
    GET  /api/tasks/desconhecidos         os passos em estado desconhecido
    POST /api/tasks/{id}/parou            a pessoa confirma que o agente parou ({"por"})
"""

from __future__ import annotations

import re

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import db

router = APIRouter()

INICIO_S = 300          # até quanto tempo depois do claim a tentativa que acaba mal é uma falha de início
FALHAS_DISJUNTOR = 3    # falhas de início no mesmo passo da mesma cadeia que abrem o disjuntor
INFRA = "infraestrutura:"
PREFIXO = "Recuperação só com prova: "

# O esquema vai junto do leases.SCHEMA (os testes que montam o banco só com ele também têm as colunas).
SCHEMA = """
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS desconhecido_em timestamptz;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS parada_confirmada_em timestamptz;
CREATE OR REPLACE FUNCTION tasks_parada_pedida() RETURNS trigger AS $$
BEGIN
  -- Cancelar um passo que rodava é pedir a parada: até o worker (ou uma prova) confirmar, ela é desconhecida.
  IF OLD.status = 'running' AND NEW.status = 'cancelled' AND NEW.worker IS NOT NULL THEN
    NEW.desconhecido_em := coalesce(NEW.desconhecido_em, now());
  END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql;
CREATE OR REPLACE TRIGGER tasks_parada_pedida BEFORE UPDATE OF status ON tasks FOR EACH ROW EXECUTE FUNCTION tasks_parada_pedida();
CREATE TABLE IF NOT EXISTS falhas_inicio (
  id bigserial PRIMARY KEY,
  job_id int NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  cadeia text NOT NULL,
  key text NOT NULL,
  worker text,
  motivo text NOT NULL,
  em timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS falhas_inicio_cadeia ON falhas_inicio (cadeia, key, em);
CREATE TABLE IF NOT EXISTS disjuntores (
  id bigserial PRIMARY KEY,
  cadeia text NOT NULL,
  job_id int REFERENCES jobs(id) ON DELETE SET NULL,
  key text NOT NULL,
  falhas int NOT NULL,
  motivo text NOT NULL,
  aberto_em timestamptz NOT NULL DEFAULT now(),
  reaberto_em timestamptz,
  reaberto_por text
);
CREATE UNIQUE INDEX IF NOT EXISTS disjuntores_aberto ON disjuntores (cadeia) WHERE reaberto_em IS NULL;
"""


# ------------------------------------------------------------------ a cadeia

def sql_cadeia(j: str) -> str:
    """A cadeia do job em SQL: o item do projeto (ticket.external_id), a agenda (agenda-<id>) ou o próprio job."""
    return (f"(CASE WHEN {j}.ticket->>'kind' = 'projeto' AND coalesce({j}.ticket->>'external_id', '') <> '' "
            f"THEN {j}.ticket->>'external_id' "
            # Os jobs de uma agenda (agenda.py) são uma cadeia só: o disjuntor aberto para os disparos seguintes.
            f"WHEN {j}.ticket->>'kind' = 'agenda' AND coalesce({j}.ticket->>'source_id', '') <> '' "
            f"THEN 'agenda-' || ({j}.ticket->>'source_id') ELSE 'job-' || {j}.id END)")


def cadeia(job_id: int) -> str:
    r = db.one(f"SELECT {sql_cadeia('j')} AS c FROM jobs j WHERE j.id = %s", job_id)
    return r["c"] if r else f"job-{job_id}"


def passo(key: str) -> str:
    """O passo da cadeia: a chave sem os sufixos de repetição do despacho (-c2 da cota, -t1 do teto de turnos)."""
    return re.sub(r"(-c\d+)?(-t\d+)?$", "", key) or key


# ------------------------------------------------------------------ o estado desconhecido

def marcar_desconhecidos(lease_s: int) -> list[dict]:
    """Os passos sem sinal há mais de um lease ficam em estado desconhecido (uma vez), sem voltar para a fila."""
    out = db.q(f"""UPDATE tasks SET desconhecido_em = now()
                   WHERE status = 'running' AND desconhecido_em IS NULL
                     AND COALESCE(heartbeat_at, claimed_at) < now() - make_interval(secs => {int(lease_s)})
                   RETURNING id, job_id, key, worker, attempts""")
    for t in out:
        db.event(t["job_id"], "error",
                 f"{t['key']}: {t['worker'] or '?'} sem sinal há mais de {lease_s} s. {PREFIXO}sem prova de que o agente parou, "
                 "o passo fica em estado desconhecido e não volta para a fila. Sai quando o sinal volta, quando o worker "
                 f"reinicia, quando a máquina diz que não o roda ou quando uma pessoa confirma (POST /api/tasks/{t['id']}/parou).",
                 t["key"])
    return out


def sinal_voltou(t: dict) -> None:
    """O ping do worker chegou ao passo desconhecido: ele seguia rodando (leases.heartbeat já tirou a marca)."""
    db.event(t["job_id"], "info", f"{t['key']}: o sinal de {t['worker']} voltou; o passo seguia rodando e continua.", t["key"])


def provar(onde: str, *params, prova: str) -> list[dict]:
    """Os passos que constavam rodando (`onde`, sobre tasks t) e que a prova diz parados voltam para a fila, até
    leases.MAX_ATTEMPTS vezes; os cancelados com a parada pendente ficam confirmados. Devolve os que voltaram ou
    falharam. A tentativa que durou menos de INICIO_S conta como falha de início."""
    from . import leases

    confirmados = db.q(f"""UPDATE tasks t SET desconhecido_em = NULL, parada_confirmada_em = now()
                           WHERE {onde} AND t.status <> 'running' AND t.desconhecido_em IS NOT NULL
                           RETURNING t.job_id, t.key""", *params)
    for c in confirmados:
        db.event(c["job_id"], "info", f"{c['key']}: parada confirmada ({prova}).", c["key"])
    voltaram = db.q(f"""WITH v AS (SELECT t.id, t.claimed_at FROM tasks t WHERE {onde} AND t.status = 'running' FOR UPDATE)
                        UPDATE tasks t SET status = 'queued', claimed_at = NULL, heartbeat_at = NULL, attempts = t.attempts + 1,
                                           desconhecido_em = NULL, parada_confirmada_em = now()
                        FROM v WHERE t.id = v.id
                        RETURNING t.id, t.job_id, t.key, t.worker, t.attempts,
                                  extract(epoch FROM now() - v.claimed_at)::float AS durou_s""", *params)
    out = []
    for t in voltaram:
        if t["attempts"] >= leases.MAX_ATTEMPTS:
            db.q("UPDATE tasks SET status = 'failed', finished_at = now(), error = %s WHERE id = %s AND status = 'queued'",
                 f"o worker parou {t['attempts']} vezes neste passo ({t['worker'] or '?'}); última prova: {prova}", t["id"])
            db.event(t["job_id"], "error", f"{t['key']}: {prova}; {t['attempts']} tentativas, o passo falhou", t["key"])
            out.append({**t, "failed": True})
        else:
            db.event(t["job_id"], "info", f"{t['key']}: {prova}; o passo volta para a fila "
                                          f"(tentativa {t['attempts'] + 1} de {leases.MAX_ATTEMPTS})", t["key"])
            out.append(t)
        if t["durou_s"] is not None and t["durou_s"] < INICIO_S:
            falha_de_inicio(t["job_id"], t["key"], t["worker"], f"{prova} {t['durou_s']:.0f} s depois de pegar o passo")
    return out


def da_maquina(worker: str, passos: list[int] | None) -> list[dict]:
    """O heartbeat da máquina viva com a lista dos passos que ela roda: os desconhecidos dela fora da lista pararam.
    Sem a lista (worker antigo), nada se prova."""
    if passos is None:
        return []
    return provar("t.worker = %s AND t.desconhecido_em IS NOT NULL AND NOT (t.id = ANY(%s))", worker, list(passos),
                  prova=f"{worker} está no ar e não roda mais o passo")


def exigir_parados(job_id: int) -> None:
    """O Retomar não refaz passo do job que pode ter um agente vivo (409 com o que falta)."""
    t = db.one("SELECT id, key, worker FROM tasks WHERE job_id = %s AND desconhecido_em IS NOT NULL ORDER BY id LIMIT 1", job_id)
    if isinstance(t, dict) and "key" in t:
        raise HTTPException(409, f"O passo {t['key']} está em estado desconhecido em {t['worker'] or '?'}: não há prova de que o "
                                 f"agente parou. Ligue a máquina (o passo volta sozinho) ou confirme a parada em "
                                 f"POST /api/tasks/{t['id']}/parou.")


def concluido(task_id: int, worker: str | None, status_antes: str) -> None:
    """O complete do worker: o passo cancelado que ele rodava parou (confirma a parada pedida)."""
    if status_antes == "cancelled":
        provar("t.id = %s AND (%s::text IS NULL OR t.worker = %s)", task_id, worker, worker,
               prova=f"{worker or 'o worker'} terminou o passo cancelado")


# ------------------------------------------------------------------ o disjuntor

def falha_de_inicio(job_id: int, key: str, worker: str | None, motivo: str) -> dict | None:
    """Registra a falha de início e abre o disjuntor na FALHAS_DISJUNTOR-ésima. Devolve o disjuntor aberto agora."""
    c, p = cadeia(job_id), passo(key)
    db.q("INSERT INTO falhas_inicio (job_id, cadeia, key, worker, motivo) VALUES (%s, %s, %s, %s, %s)",
         job_id, c, p, worker, motivo[:500])
    n = db.one("""SELECT count(*) AS n FROM falhas_inicio WHERE cadeia = %s AND key = %s
                    AND em > coalesce((SELECT max(reaberto_em) FROM disjuntores WHERE cadeia = %s), '-infinity')""",
               c, p, c)["n"]
    db.event(job_id, "error", f"{key}: falha de início {n} de {FALHAS_DISJUNTOR} na cadeia {c} ({motivo[:200]}).", key)
    if n < FALHAS_DISJUNTOR:
        return None
    return abrir(job_id, c, p, n, motivo)


def abrir(job_id: int, c: str, p: str, n: int, motivo: str) -> dict | None:
    d = db.one("""INSERT INTO disjuntores (cadeia, job_id, key, falhas, motivo) VALUES (%s, %s, %s, %s, %s)
                  ON CONFLICT (cadeia) WHERE reaberto_em IS NULL DO NOTHING RETURNING id, cadeia, key, falhas""",
               c, job_id, p, n, motivo[:500])
    if d is None:
        return None
    erro = (f"disjuntor aberto: {n} falhas de início em {p} na cadeia {c} (a última: {motivo[:200]}); só uma pessoa reabre "
            "(o Retomar do job no painel, o do projeto ou POST /api/disjuntores/{id}/reabrir)").replace("{id}", str(d["id"]))
    db.q("""UPDATE tasks SET status = 'failed', finished_at = now(), error = %s
            WHERE job_id = %s AND status = 'queued' AND regexp_replace(key, '(-c[0-9]+)?(-t[0-9]+)?$', '') = %s""", erro, job_id, p)
    db.merge_result(job_id, {"disjuntor": {"id": d["id"], "cadeia": c, "passo": p, "falhas": n}})
    db.event(job_id, "error", f"{PREFIXO}{erro}.", p)
    db.log("disjuntor", f"job #{job_id}: {erro}", "warn")
    return dict(d)


def aberto(job_id: int) -> dict | None:
    """O disjuntor aberto da cadeia do job, ou None."""
    r = db.one(f"""SELECT d.id, d.cadeia, d.key, d.falhas, d.motivo, d.aberto_em FROM disjuntores d
                      WHERE d.reaberto_em IS NULL AND d.cadeia = (SELECT {sql_cadeia('j')} FROM jobs j WHERE j.id = %s)""", job_id)
    return r if isinstance(r, dict) and r.get("cadeia") else None


def exigir_fechado(job_id: int, key: str) -> None:
    """O despacho de um passo da cadeia com o disjuntor aberto falha sem ir à fila (graph.StepFailed)."""
    if d := aberto(job_id):
        from . import graph
        raise graph.StepFailed(f"{key}: disjuntor aberto na cadeia {d['cadeia']} ({d['falhas']} falhas de início em {d['key']}); "
                               "só uma pessoa reabre")


def _fechar(onde: str, *params, por: str) -> list[dict]:
    rows = db.q(f"""UPDATE disjuntores SET reaberto_em = now(), reaberto_por = %s WHERE reaberto_em IS NULL AND {onde}
                    RETURNING id, cadeia, job_id, key""", por[:120], *params)
    for d in rows:
        db.log("disjuntor", f"{d['cadeia']}: disjuntor reaberto por {por}")
        if d["job_id"]:
            db.event(d["job_id"], "info", f"{PREFIXO}disjuntor da cadeia {d['cadeia']} reaberto por {por}; as falhas de início "
                                          "voltam a contar do zero.", d["key"])
    return rows


def reabrir(job_id: int, por: str) -> list[dict]:
    """A pessoa reabre o disjuntor da cadeia do job (o Retomar do job no painel)."""
    return _fechar(f"cadeia = (SELECT {sql_cadeia('j')} FROM jobs j WHERE j.id = %s)", job_id, por=por)


def reabrir_projeto(projeto_id: int, por: str) -> list[dict]:
    """O Retomar do projeto reabre os disjuntores dos itens dele."""
    return _fechar("cadeia LIKE %s", f"projeto-{int(projeto_id)}-%", por=por)


# ------------------------------------------------------------------ a API

class QuemConfirma(BaseModel):
    por: str = Field(default="painel", max_length=120)


@router.get("/api/disjuntores")
def listar_disjuntores(todos: bool = False):
    """Os disjuntores abertos (três falhas de início na mesma cadeia); com todos=true, os últimos 100."""
    return db.q(f"""SELECT id, cadeia, job_id, key, falhas, motivo, aberto_em, reaberto_em, reaberto_por FROM disjuntores
                    {'' if todos else 'WHERE reaberto_em IS NULL'} ORDER BY id DESC LIMIT 100""")


@router.post("/api/disjuntores/{disjuntor_id}/reabrir")
def reabrir_disjuntor(disjuntor_id: int, body: QuemConfirma | None = None):
    """A pessoa reabre o disjuntor: a cadeia volta a ser despachada e as falhas de início contam do zero."""
    rows = _fechar("id = %s", disjuntor_id, por=(body or QuemConfirma()).por)
    if not rows:
        raise HTTPException(404, "Não há disjuntor aberto com esse id.")
    return {"ok": True, **rows[0]}


@router.get("/api/tasks/desconhecidos")
def listar_desconhecidos():
    """Os passos em estado desconhecido: sem sinal (ou com a parada pedida) e sem prova de que o agente parou."""
    return db.q("""SELECT t.id, t.job_id, t.key, t.status, t.worker, t.desconhecido_em, j.title FROM tasks t
                   JOIN jobs j ON j.id = t.job_id WHERE t.desconhecido_em IS NOT NULL ORDER BY t.id""")


@router.post("/api/tasks/{task_id}/parou")
def confirmar_parada(task_id: int, body: QuemConfirma | None = None):
    """A pessoa confirma que o agente do passo desconhecido parou (a máquina foi desligada, o contêiner foi removido)."""
    t = db.one("SELECT job_id, key, desconhecido_em FROM tasks WHERE id = %s", task_id)
    if t is None:
        raise HTTPException(404)
    if t["desconhecido_em"] is None:
        raise HTTPException(409, "O passo não está em estado desconhecido: o sinal dele prova que roda, ou ele já parou.")
    out = provar("t.id = %s", task_id, prova=f"{(body or QuemConfirma()).por} confirmou que o agente parou")
    return {"ok": True, "voltou_para_a_fila": bool(out) and not out[0].get("failed")}
