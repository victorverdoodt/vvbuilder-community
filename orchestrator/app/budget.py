"""Tetos de gasto dos agentes: por job, por cliente no mês, por projeto (projetos.py), turnos por execução, e o botão
de parar tudo.

Os tetos vêm das regras do painel (job_budget_usd, agent_max_turns, agents_paused) e dos limites de cada cliente
(clients.limits: job_usd, month_usd, paused). O custo é o de agent_runs (observability.py): o que o Claude Code e o
OpenCode informam e a estimativa da tabela de preços para o Codex e o Gemini. Execução sem preço não conta.

Onde o teto age:
  - antes de cada passo de agente (graph.dispatch): job, cliente ou projeto no teto, o job para como "budget_exceeded"; com o
    botão de parar ligado, como "paused". Nenhum passo de agente sai para a fila.
  - dentro do passo: o worker recebe os limites (max_turns e o que resta do orçamento, budget_usd) e para a CLI que
    passa deles (--max-turns e --max-budget-usd no Claude Code; nas outras, pelos turnos e custo lidos do stream).
    O passo falha com "limite: ..." e o job para como "budget_exceeded".
  - o botão de parar (POST /api/agents/pause) também tira da fila e para os passos de agente que já estão rodando.

Job parado pelo teto volta pelo "Retomar" (POST /api/jobs/{id}/retry) depois de subir o teto; os parados pelo botão
voltam sozinhos quando ele é desligado.
"""

from __future__ import annotations

from typing import Callable

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import db

router = APIRouter()

SCHEMA = """
ALTER TABLE clients ADD COLUMN IF NOT EXISTS limits jsonb NOT NULL DEFAULT '{}';
"""

# Passos em que um agente roda: os únicos que gastam com modelo (external: o comando da rodada externa, externo.py).
AGENT_STEPS = ("plan", "code", "fix", "analyze", "critique", "external", "conversa")
STOPPED = ("budget_exceeded", "paused")

_resume: Callable[[int], None] | None = None


class Stopped(Exception):
    """O job parou por teto ou pelo botão: o status já foi gravado, quem espera o passo só sai (como no cancelamento)."""


def init(resume: Callable[[int], None]) -> None:
    global _resume
    _resume = resume
    db.q(SCHEMA)


def _client(job_id: int) -> dict | None:
    return db.one("SELECT c.id, c.name, c.limits FROM clients c JOIN jobs j ON j.client_id = c.id WHERE j.id = %s", job_id)


def _num(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None


def job_spent(job_id: int) -> float:
    """O gasto do job com agentes, com o das tarefas que ele delegou no canal (canal_espera.py, canal_delegar): o custo da
    etapa chamada conta no teto do job que chamou (escolha do Victor, 09/12)."""
    return float((db.one("""SELECT coalesce(sum(cost_usd), 0)::float AS s FROM agent_runs WHERE job_id = %s OR job_id IN (
                              SELECT id FROM jobs WHERE ticket->'canal_resposta'->>'job' = %s::text
                                AND (ticket->'canal_resposta'->>'delegacao')::boolean)""", job_id, job_id) or {}).get("s") or 0)


def conta_de(job_id: int) -> int:
    """O job em cujo teto o passo gasta: a tarefa delegada gasta no do job que a delegou; os outros, no próprio."""
    t = (db.one("SELECT ticket FROM jobs WHERE id = %s", job_id) or {}).get("ticket") or {}
    cr = t.get("canal_resposta") or {}
    return int(cr["job"]) if cr.get("delegacao") and str(cr.get("job") or "").isdigit() else job_id


def month_spent(client_id: int) -> float:
    row = db.one("""SELECT coalesce(sum(r.cost_usd), 0)::float AS s FROM agent_runs r JOIN jobs j ON j.id = r.job_id
                    WHERE j.client_id = %s AND r.created_at >= date_trunc('month', now())""", client_id)
    return float((row or {}).get("s") or 0)


def effective(job_id: int) -> dict:
    """Os tetos que valem para o job: o menor entre o do painel e o do cliente."""
    s = db.settings()
    c = _client(job_id)
    lim = (c or {}).get("limits") or {}
    jobs = [x for x in (_num(s.get("job_budget_usd")), _num(lim.get("job_usd"))) if x is not None]
    from . import espera_nota

    return {"job_usd": min(jobs) if jobs else None, "month_usd": _num(lim.get("month_usd")),
            "max_turns": int(s.get("agent_max_turns") or 80), "client": c,
            "paused": "todos os agentes" if s.get("agents_paused") else (f"o cliente {c['name']}" if c and lim.get("paused")
                                                                       else espera_nota.motivo(job_id))}


def _stop(job_id: int, status: str, text: str, step: str | None = None) -> None:
    db.set_job(job_id, status=status, current_step=None)
    db.event(job_id, "error" if status == "budget_exceeded" else "info", text, step)
    db.log("budget", f"job #{job_id}: {text}")


def check(job: dict, key: str, step: str) -> dict:
    """Antes de pôr um passo de agente na fila: para o job se ele não pode gastar mais; senão, os limites do passo."""
    if step not in AGENT_STEPS:
        return {}
    e = effective(job["id"])
    if e["paused"]:
        texto = (f"{key}: {e['paused']}. O job volta quando a nota entrar (ou pelo DELETE /api/jobs/{job['id']}/esperar-nota)."
                 if e["paused"].startswith("o job, aguardando") else
                 f"{key}: agentes parados para {e['paused']} (botão de parar no painel). O job continua quando ele for desligado.")
        _stop(job["id"], "paused", texto, key)
        raise Stopped(key)
    conta = conta_de(job["id"])
    spent = job_spent(conta)
    if e["job_usd"] is not None and spent >= e["job_usd"]:
        dono = "o job" if conta == job["id"] else f"o job #{conta}, que delegou esta tarefa,"
        _stop(job["id"], "budget_exceeded", f"{key}: {dono} já gastou US$ {spent:.2f} com agentes, no teto de US$ {e['job_usd']:.2f} por job. "
                                            "Suba o teto e retome o job.", key)
        raise Stopped(key)
    remaining = [e["job_usd"] - spent] if e["job_usd"] is not None else []
    from . import projetos

    proj = projetos.teto((db.one("SELECT ticket FROM jobs WHERE id = %s", job["id"]) or {}).get("ticket"))
    if proj is not None:
        if proj["gasto"] >= proj["teto_usd"]:
            _stop(job["id"], "budget_exceeded", f"{key}: o projeto #{proj['id']} já gastou US$ {proj['gasto']:.2f} com agentes, no teto de "
                                                f"US$ {proj['teto_usd']:.2f}. Suba o teto do projeto, retome-o e retome o job.", key)
            raise Stopped(key)
        remaining.append(proj["teto_usd"] - proj["gasto"])
    if e["month_usd"] is not None:
        month = month_spent(e["client"]["id"])
        if month >= e["month_usd"]:
            _stop(job["id"], "budget_exceeded", f"{key}: o cliente {e['client']['name']} já gastou US$ {month:.2f} com agentes neste mês, "
                                                f"no teto de US$ {e['month_usd']:.2f}. Suba o teto e retome o job.", key)
            raise Stopped(key)
        remaining.append(e["month_usd"] - month)
    return {"limits": {"max_turns": e["max_turns"], "budget_usd": round(min(remaining), 4) if remaining else None}}


def step_failed(job_id: int, key: str, error: str | None) -> bool:
    """O worker parou o agente no limite do passo ("limite: ..."): o job para pelo teto, não como falha."""
    if not (error or "").startswith("limite:"):
        return False
    _stop(job_id, "budget_exceeded", f"{key}: {error}. Suba o teto e retome o job.", key)
    return True


# ------------------------------------------------------------------ botão de parar

class PauseInput(BaseModel):
    paused: bool
    client: str | None = Field(default=None, max_length=60)
    by: str = Field(default="painel", max_length=80)


@router.post("/api/agents/pause")
def pause(body: PauseInput):
    """Liga ou desliga o botão de parar os agentes, de todos ou de um cliente. Ligado, tira da fila e para os passos de
    agente que estão rodando; desligado, os jobs parados por ele continuam."""
    client = None
    if body.client:
        client = db.one("SELECT id, name, limits FROM clients WHERE name = %s", body.client)
        if client is None:
            raise HTTPException(404, f"Cliente {body.client} não está cadastrado.")
        db.q("UPDATE clients SET limits = limits || %s WHERE id = %s", db.j({"paused": body.paused}), client["id"])
    else:
        db.q("INSERT INTO settings (key, value) VALUES ('agents_paused', %s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", db.j(body.paused))
    scope = f"cliente {client['name']}" if client else "todos os clientes"
    db.log("budget", f"agentes {'parados' if body.paused else 'liberados'} ({scope}) por {body.by}")
    where, args = ("AND j.client_id = %s", [client["id"]]) if client else ("", [])
    if body.paused:
        stopped = db.q(f"""UPDATE tasks t SET status = 'cancelled', error = %s, finished_at = now() FROM jobs j
                           WHERE j.id = t.job_id AND t.status IN ('queued', 'running') AND t.step = ANY(%s) {where}
                           RETURNING t.job_id, t.key, t.worker""", f"agentes parados por {body.by}", list(AGENT_STEPS), *args)
        for t in stopped:
            _stop(t["job_id"], "paused", f"{t['key']}: agentes parados por {body.by} ({scope})." + (f" O worker {t['worker']} para o agente." if t["worker"] else ""), t["key"])
        return {"paused": True, "scope": scope, "stopped": [{"job": t["job_id"], "step": t["key"]} for t in stopped]}
    resumed = []
    for j in db.q(f"SELECT j.id FROM jobs j WHERE j.status = 'paused' {where} ORDER BY j.id", *args):
        if effective(j["id"])["paused"]:
            continue  # o outro botão (o geral ou o do cliente) ainda está ligado
        resume(j["id"])
        resumed.append(j["id"])
    return {"paused": False, "scope": scope, "resumed": resumed}


def resume(job_id: int) -> None:
    """Volta o job parado: o passo de agente que não terminou volta para a fila."""
    db.q("DELETE FROM tasks WHERE job_id = %s AND status IN ('failed', 'cancelled')", job_id)
    db.set_job(job_id, status="running")
    db.event(job_id, "info", "Job retomado depois da parada dos agentes.")
    assert _resume is not None
    _resume(job_id)


# ------------------------------------------------------------------ tetos do cliente

class LimitsInput(BaseModel):
    # null apaga o teto; ausente fica como está.
    job_usd: float | None = Field(default=None, ge=0)
    month_usd: float | None = Field(default=None, ge=0)
    # Os agentes do cliente só com a chave dele (ANTHROPIC_API_KEY@cliente:<nome>, agent_keys.py) ou a da conta da rota:
    # sem ela, o portão do worker recusa em vez de usar a chave sem escopo do operador. false volta ao padrão.
    so_chave_propria: bool | None = None


@router.put("/api/clients/{name}/limits")
def put_limits(name: str, body: LimitsInput):
    row = db.one("SELECT id, limits FROM clients WHERE name = %s", name)
    if row is None:
        raise HTTPException(404, f"Cliente {name} não está cadastrado.")
    limits = dict(row["limits"] or {})
    for k in body.model_fields_set:
        v = getattr(body, k)
        if v:
            limits[k] = v
        else:
            limits.pop(k, None)
    db.q("UPDATE clients SET limits = %s WHERE id = %s", db.j(limits), row["id"])
    if "so_chave_propria" in body.model_fields_set:
        # O roteador lê a lista em settings para saber se precisa olhar o cliente do job (roteador.cliente_do_job).
        nomes = [r["name"] for r in db.q("SELECT name FROM clients WHERE (limits->>'so_chave_propria')::boolean ORDER BY name")]
        db.q("INSERT INTO settings (key, value) VALUES ('clientes_so_chave_propria', %s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
             db.j(nomes))
    db.log("budget", f"tetos do cliente {name}: {limits}")
    return usage_of(row["id"], limits)


def usage_of(client_id: int, limits: dict) -> dict:
    return {**limits, "month_spent_usd": round(month_spent(client_id), 4)}


@router.get("/api/budget")
def overview():
    """Os tetos e o gasto do mês de cada cliente, para o painel."""
    s = db.settings()
    clients = [{"name": c["name"], **usage_of(c["id"], c["limits"] or {})} for c in db.q("SELECT id, name, limits FROM clients ORDER BY name")]
    return {"job_budget_usd": s.get("job_budget_usd"), "agent_max_turns": s.get("agent_max_turns"), "agents_paused": bool(s.get("agents_paused")),
            "clients": clients}
