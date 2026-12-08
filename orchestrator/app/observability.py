"""Observabilidade da esteira no Langfuse: cada job é um trace, com os passos, as execuções dos agentes e os eventos.

O worker manda um registro por execução de agente (POST /api/worker/tasks/<id>/agent-runs, worker/observe.py): prompt,
resposta, duração, cada ferramenta com entrada e saída e os tokens por modelo, das quatro CLIs. O Claude Code e o OpenCode
informam o custo; o do Codex e o do Gemini sai da tabela de preços abaixo (PRICES, ou VVBUILDER_PRECOS no .env) e fica
marcado como estimado (data.cost_estimated). Modelo fora da tabela fica sem custo, nunca com um preço inventado. O registro fica
em agent_runs (o painel soma tokens e custo por job mesmo sem Langfuse) e um exportador manda ao Langfuse, pela API
OTLP dele (/api/public/otel/v1/traces), o que ainda não foi:

    trace "job #12 · título"         sessão = repositório, usuário = cliente, tags = repositório, agente e origem
      span   plan / code / gates-0 …  um por passo do worker, com a duração, o resultado e o erro
        agent  claude-code           uma por execução do agente
          generation  <modelo>       tokens e custo do modelo (um por modelo que a execução usou)
          tool  Bash / Edit / mcp…   entrada e saída de cada ferramenta (as do subagente dentro da ferramenta Task)
          event texto do agente
      event  aprovado, entregue …    os eventos do job (o que o painel mostra com ──)

O exportador marca o que mandou (observed_at, jobs.observed_event): Langfuse fora do ar só atrasa o envio. Só vai o
que terminou nos últimos 7 dias, para ligar o Langfuse numa instalação antiga não reenviar o histórico todo. Tudo passa
pela mesma limpeza das issues (redact.py) antes de sair: sem CPF, e-mail, telefone nem credencial.

Configuração (.env): LANGFUSE_HOST (endereço que o orquestrador alcança), LANGFUSE_PUBLIC_KEY e LANGFUSE_SECRET_KEY
(chaves do projeto) e LANGFUSE_PUBLIC_URL (endereço no navegador, para o link do painel). Sem elas, nada é enviado.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from typing import Any

from . import db, memory, protocolo, redact, replicas
from .contexto import blocos, compositor

HOST = os.environ.get("LANGFUSE_HOST", "").strip().rstrip("/")
PUBLIC_KEY = os.environ.get("LANGFUSE_PUBLIC_KEY", "").strip()
SECRET_KEY = os.environ.get("LANGFUSE_SECRET_KEY", "").strip()
PUBLIC_URL = (os.environ.get("LANGFUSE_PUBLIC_URL", "").strip() or HOST).rstrip("/")
ENVIRONMENT = os.environ.get("LANGFUSE_ENVIRONMENT", "").strip()
INTERVAL_S = float(os.environ.get("LANGFUSE_EXPORT_INTERVAL_S") or "15")
TEXT_MAX = 8000
RUN_DATA_MAX = 4_000_000  # bytes do registro de uma execução no banco (eventos além disso ficam de fora)

SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_runs (
  id serial PRIMARY KEY,
  job_id int NOT NULL REFERENCES jobs(id),
  task_id int REFERENCES tasks(id),
  step text,
  agent text NOT NULL,
  model text,
  outcome text,
  exit_code int,
  started_at timestamptz,
  ended_at timestamptz,
  turns int,
  input_tokens bigint,
  output_tokens bigint,
  cache_read_tokens bigint,
  cache_creation_tokens bigint,
  cost_usd numeric(12, 6),
  data jsonb NOT NULL DEFAULT '{}',
  observed_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS agent_runs_job ON agent_runs (job_id);
-- Retomar um job apaga o passo que falhou (api_jobs.retry): a execução do agente fica, sem o passo.
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'agent_runs_task_id_fkey' AND confdeltype <> 'n') THEN
    ALTER TABLE agent_runs DROP CONSTRAINT agent_runs_task_id_fkey;
    ALTER TABLE agent_runs ADD CONSTRAINT agent_runs_task_id_fkey FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE SET NULL;
  END IF;
END $$;
CREATE INDEX IF NOT EXISTS agent_runs_pending ON agent_runs (id) WHERE observed_at IS NULL;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS observed_at timestamptz;
CREATE INDEX IF NOT EXISTS tasks_pending_observation ON tasks (id) WHERE observed_at IS NULL;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS observed_event bigint NOT NULL DEFAULT 0;
"""

_state: dict[str, Any] = {"salt": None, "project": None, "failing": False}

# US$ por milhão de tokens: entrada, entrada lida do cache, entrada gravada no cache e saída (com o raciocínio). O nome
# do modelo vale sem o provedor, a data e o "-preview" ("openai/gpt-5-2025-08-07" é "gpt-5") e tem de ser igual ao da
# tabela: "gpt-5-pro" não pega o preço do "gpt-5". Preços de tabela pública, sem desconto de lote nem de contrato;
# VVBUILDER_PRECOS no .env ('{"gpt-5.5": [1.25, 0.125, 0, 10]}') acrescenta modelos ou troca os preços.
PRICES: dict[str, tuple[float, float, float, float]] = {
    "gpt-5": (1.25, 0.125, 0, 10), "gpt-5-codex": (1.25, 0.125, 0, 10), "gpt-5.1": (1.25, 0.125, 0, 10), "gpt-5.1-codex": (1.25, 0.125, 0, 10),
    "gpt-5-mini": (0.25, 0.025, 0, 2), "gpt-5-nano": (0.05, 0.005, 0, 0.4), "gpt-4.1": (2, 0.5, 0, 8),
    "gemini-2.5-pro": (1.25, 0.125, 0, 10), "gemini-2.5-flash": (0.30, 0.03, 0, 2.5), "gemini-2.5-flash-lite": (0.10, 0.01, 0, 0.4),
    "gemini-3-pro": (2, 0.2, 0, 12),
    # O Claude Code informa o custo; estes valem para o que o portão mede (a rodada externa, externo.py).
    "claude-sonnet-5": (2, 0.2, 2.5, 10), "claude-sonnet-5-5": (2, 0.2, 2.5, 10), "claude-opus-5-5": (4, 0.2, 5, 20),
    # A visão (worker/vvbuilder_worker/visao.py) chama o Haiku pelo portão: o custo sai desta tabela.
    "claude-haiku-5-5": (0.1, 0.01, 0.125, 0.5),
    # DeepSeek: o preço de pico (fora do pico é a metade), para o teto não ficar abaixo do gasto.
    "deepseek-flash": (0.3, 0.006, 0, 1.2), "deepseek-v4-flash": (0.3, 0.006, 0, 1.2), "deepseek-v4-pro": (1.32, 0.044, 0, 3.96),
}


def _prices() -> dict[str, tuple[float, ...]]:
    table: dict[str, tuple[float, ...]] = dict(PRICES)
    try:
        extra = json.loads(os.environ.get("VVBUILDER_PRECOS") or "{}")
        table.update({str(k).lower(): tuple(float(x) for x in v) for k, v in extra.items() if isinstance(v, list) and len(v) == 4})
    except (ValueError, TypeError):
        pass
    return table


def price(model: str | None) -> tuple[float, ...] | None:
    name = (model or "").lower().rsplit("/", 1)[-1]
    name = re.sub(r"-preview(-[0-9-]+)?$", "", re.sub(r"-(20[0-9]{2}-?[0-9]{2}-?[0-9]{2})$", "", name))
    return _prices().get(name)


def estimate(models: dict) -> float | None:
    """Custo dos modelos sem custo informado, pela tabela (grava o de cada modelo); None se algum não tem preço."""
    costs = {}
    for name, u in models.items():
        p = price(name)
        if p is None:
            return None
        costs[name] = round(sum((_int(u.get(k)) or 0) * rate for k, rate in zip(("input", "cache_read", "cache_creation", "output"), p)) / 1e6, 6)
    for name, cost in costs.items():
        models[name]["cost_usd"] = cost
    return round(sum(costs.values()), 6)


def configured() -> bool:
    return bool(HOST and PUBLIC_KEY and SECRET_KEY)


def init() -> None:
    db.script(SCHEMA)
    if configured():
        threading.Thread(target=_loop, daemon=True, name="langfuse").start()
        db.log("orchestrator", f"Langfuse ligado: traces dos jobs em {PUBLIC_URL}")


# ---------------------------------------------------------------- registro do worker

def _int(v: Any) -> int | None:
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _ts(v: Any) -> datetime | None:
    return datetime.fromtimestamp(v).astimezone() if isinstance(v, (int, float)) else None


def _protocolo(task: dict, run: dict) -> dict | None:
    """Planner: o plano que ele escreveu lido para o pacote Planner → Coder. Fixer dos gates: o pacote que o orquestrador
    montou (tasks.payload.pacote_falhas) contra as falhas em texto que foram no prompt."""
    key = str(task.get("key") or "")
    if key == "plan" or key.startswith("plan-"):
        texto = str(run.get("output") or "")
        return protocolo.medir("planner→coder", texto, protocolo.plano_de_texto(texto)) if texto.strip() else None
    if key.startswith("fix"):
        p = db.one("SELECT payload->'pacote_falhas' AS pacote, payload->>'failures' AS falhas FROM tasks WHERE id = %s", task["id"])
        if p and isinstance(p.get("pacote"), dict):
            return protocolo.medir("gates→fixer", p.get("falhas") or "", p["pacote"])
    return None


def record_run(task_id: int, run: dict) -> dict:
    task = db.one("SELECT id, job_id, key, payload->>'turnos_estimados' AS turnos_estimados FROM tasks WHERE id = %s", task_id)
    if task is None:
        return {}
    usage = run.get("usage") if isinstance(run.get("usage"), dict) else {}
    data = {k: run.get(k) for k in ("prompt", "output", "session", "contexto", "resumed", "models", "duration_api_ms", "tools", "fatos", "guarda", "passagem", "events")}
    # O prompt bloco a bloco, com o que o agente usou de cada bloco (contexto/blocos.py), antes de os eventos encolherem.
    try:
        data["blocos"] = blocos.medir(run.get("prompt"), run.get("events"), run.get("agent"), run.get("model"))
    except Exception as e:  # noqa: BLE001 - a medida nunca derruba o registro
        db.log("observability", f"tarefa #{task_id}: blocos do contexto não medidos: {e}", "warn")
    # O protocolo em sombra (protocolo.py): o pacote tipado da aresta medido ao lado do texto de hoje.
    try:
        data["protocolo"] = _protocolo(task, run)
    except Exception as e:  # noqa: BLE001
        db.log("observability", f"tarefa #{task_id}: protocolo não medido: {e}", "warn")
    # D13 em sombra (contexto/compositor.py): o que o orçamento de contexto escolheria, fechado com o uso medido.
    if isinstance(data.get("blocos"), dict):
        try:
            compositor.sombra(task, run, data["blocos"])
        except Exception as e:  # noqa: BLE001 - a sombra nunca derruba o registro
            db.log("observability", f"tarefa #{task_id}: sombra do contexto não gravada: {e}", "warn")
    cost = run.get("cost_usd")
    models = data.get("models") if isinstance(data.get("models"), dict) else {}
    if not isinstance(cost, (int, float)) and models and all(not isinstance(u.get("cost_usd"), (int, float)) for u in models.values()):
        cost = estimate(models)
        data["cost_estimated"] = cost is not None
    if len(json.dumps(data, default=str)) > RUN_DATA_MAX:
        events = data.get("events") or []
        while events and len(json.dumps(data, default=str)) > RUN_DATA_MAX:
            del events[len(events) // 2:]
        data["events_truncated"] = True
    row = db.one("""INSERT INTO agent_runs (job_id, task_id, step, agent, model, outcome, exit_code, started_at, ended_at, turns, input_tokens, output_tokens,
                    cache_read_tokens, cache_creation_tokens, cost_usd, data) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                 task["job_id"], task_id, task["key"], str(run.get("agent") or "?")[:60], (run.get("model") or None), str(run.get("outcome") or "")[:300] or None,
                 _int(run.get("exit_code")), _ts(run.get("started")), _ts(run.get("ended")), _int(run.get("turns")), _int(usage.get("input")), _int(usage.get("output")),
                 _int(usage.get("cache_read")), _int(usage.get("cache_creation")), cost if isinstance(cost, (int, float)) else None, db.j(data))
    # Os turnos e os tokens da execução nas estatísticas do núcleo (registro.py): o quantil dos estimadores sai daí.
    from . import registro
    est = task.get("turnos_estimados")
    registro.observar_execucao(task["key"], run.get("agent"), run.get("model"), _int(run.get("turns")), _int(usage.get("input")),
                               plano=registro.faixa_plano(int(est)) if isinstance(est, str) and est.isdigit() else "")
    # A taxonomia dos turnos da execução (turnos.py) no registro: as chamadas de cada tipo por passo e, no code e no fix,
    # a cauda sem edição. O juiz lê daí, sem varrer os eventos de novo.
    try:
        from . import turnos
        turnos.observar_execucao(task["key"], run.get("events"), run.get("prompt"))
    except Exception as e:  # noqa: BLE001 - a medida nunca derruba o registro
        db.log("observability", f"tarefa #{task_id}: taxonomia dos turnos não gravada: {e}", "warn")
    # Os fatos do ambiente que a execução confirmou ou contradisse (memory.ambiente): um erro aqui não perde o registro.
    if isinstance(run.get("fatos"), dict):
        try:
            memory.ambiente(task["job_id"], run["fatos"])
        except Exception as e:
            db.log("memory", f"job #{task['job_id']}: fatos do ambiente não gravados: {e}", "warn")
    return {"id": row["id"] if row else None}


# Somas para o painel (contrato com a tela de execuções): tokens_in não conta o cache (vem em cache_read e cache_creation),
# duration_s é o tempo do agente rodando (soma das execuções) e custo/tokens são null quando nenhuma execução os trouxe.
_SUMS = """count(*) AS runs, sum(input_tokens)::bigint AS tokens_in, sum(output_tokens)::bigint AS tokens_out, sum(cache_read_tokens)::bigint AS cache_read,
           sum(cache_creation_tokens)::bigint AS cache_creation, sum(cost_usd)::float AS cost_usd, sum(turns)::bigint AS turns,
           round(sum(extract(epoch FROM ended_at - started_at)))::int AS duration_s,
           bool_or(coalesce((data->>'cost_estimated')::boolean, false)) AS cost_estimated,
           count(*) FILTER (WHERE cost_usd IS NULL AND input_tokens IS NOT NULL) AS unpriced"""


def _round(key: str) -> int | None:
    if key == "code":
        return 0
    head, _, n = key.rpartition("-")
    return int(n) if head in ("fix", "gates") and n.isdigit() else None


def job_usage(job_id: int) -> dict:
    steps = db.q(f"SELECT step AS key, agent, model, {_SUMS} FROM agent_runs WHERE job_id = %s GROUP BY step, agent, model ORDER BY min(id)", job_id)
    for s in steps:
        s["round"] = _round(s["key"] or "")
    total = db.one(f"SELECT {_SUMS} FROM agent_runs WHERE job_id = %s", job_id)
    return {"total": total, "steps": steps, "trace_url": trace_url(job_id) if configured() else None, "langfuse": configured()}


def jobs_usage(job_ids: list[int]) -> dict[int, dict]:
    rows = db.q(f"SELECT job_id, {_SUMS} FROM agent_runs WHERE job_id = ANY(%s) GROUP BY job_id", job_ids)
    return {r.pop("job_id"): r for r in rows}


def usage(days: int) -> dict:
    """Uso por dia e as quebras por agente, repositório e passo, nos últimos `days` dias (pelo início da execução)."""
    since = "started_at > now() - make_interval(days => %s)"
    sums = """count(DISTINCT job_id) AS jobs, count(*) AS runs, sum(cost_usd)::float AS cost_usd, sum(input_tokens)::bigint AS tokens_in,
              sum(output_tokens)::bigint AS tokens_out, sum(cache_read_tokens)::bigint AS cache_read,
              coalesce(sum(cost_usd) FILTER (WHERE (data->>'cost_estimated')::boolean), 0)::float AS cost_estimated_usd,
              count(*) FILTER (WHERE cost_usd IS NULL AND input_tokens IS NOT NULL) AS unpriced"""
    series = db.q(f"""SELECT to_char(date_trunc('day', started_at AT TIME ZONE 'America/Sao_Paulo'), 'YYYY-MM-DD') AS day, {sums}
                      FROM agent_runs WHERE {since} GROUP BY 1 ORDER BY 1""", days)
    by = lambda col: db.q(f"SELECT {col} AS key, {sums} FROM agent_runs r JOIN jobs j ON j.id = r.job_id WHERE r.{since} GROUP BY 1 ORDER BY cost_usd DESC NULLS LAST, runs DESC", days)
    return {"days": days, "series": series, "by_agent": by("r.agent"), "by_repo": by("j.repo"),
            "by_step": by("regexp_replace(r.step, '-[0-9]+$', '')"), "langfuse": configured(), "langfuse_url": PUBLIC_URL if configured() else None}


# ---------------------------------------------------------------- ids e link

def _salt() -> str:
    """Um id desta instalação: com o banco recriado, o job #1 novo não cai no trace do job #1 antigo."""
    if _state["salt"] is None:
        db.q("INSERT INTO settings (key, value) VALUES ('observability_id', %s) ON CONFLICT (key) DO NOTHING", db.j(secrets.token_hex(8)))
        _state["salt"] = db.one("SELECT value FROM settings WHERE key = 'observability_id'")["value"]
    return _state["salt"]


def _hex(name: str, size: int) -> str:
    return hashlib.sha256(f"{_salt()}:{name}".encode()).hexdigest()[:size]


def trace_id(job_id: int) -> str:
    return _hex(f"job-{job_id}", 32)


def _project() -> str | None:
    if _state["project"] is None:
        pid = os.environ.get("LANGFUSE_PROJECT_ID", "").strip()
        if not pid:
            try:
                pid = (_request("GET", "/api/public/projects").get("data") or [{}])[0].get("id")
            except Exception:
                pid = None
        _state["project"] = pid or None
    return _state["project"]


def trace_url(job_id: int) -> str | None:
    project = _project()
    return f"{PUBLIC_URL}/project/{project}/traces/{trace_id(job_id)}" if project else None


def score(job_id: int, name: str, value: float, comment: str = "") -> None:
    """Uma nota no trace do job (o acerto do benchmark). Sem Langfuse, ou com ele fora do ar, não faz nada."""
    if not configured():
        return
    try:
        _request("POST", "/api/public/scores", {"id": _hex(f"score-{job_id}-{name}", 32), "traceId": trace_id(job_id), "name": name,
                                                "value": value, "dataType": "NUMERIC", "comment": _clean(comment, 500),
                                                **({"environment": ENVIRONMENT} if ENVIRONMENT else {})})
    except Exception as e:
        db.log("orchestrator", f"Langfuse: nota {name} do job #{job_id} não enviada: {e}", "warn")


# ---------------------------------------------------------------- envio

def _request(method: str, path: str, body: Any = None) -> Any:
    auth = base64.b64encode(f"{PUBLIC_KEY}:{SECRET_KEY}".encode()).decode()
    data = json.dumps(body, default=str).encode() if body is not None else None
    req = urllib.request.Request(HOST + path, data=data, method=method,
                                 headers={"Authorization": f"Basic {auth}", "Content-Type": "application/json", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            raw = res.read().decode()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Langfuse respondeu {e.code} em {path}: {e.read().decode(errors='replace')[:300]}") from None


def _loop() -> None:
    while True:
        time.sleep(INTERVAL_S)
        if not replicas.is_leader():
            continue  # só o líder exporta, para nada ir em dobro
        try:
            while export_once():
                pass
            if _state["failing"]:
                db.log("orchestrator", "Langfuse de volta: envio dos traces retomado")
            _state["failing"] = False
        except Exception as e:
            if not _state["failing"]:
                db.log("orchestrator", f"Langfuse: envio dos traces parado ({e}); tenta de novo a cada {int(INTERVAL_S)} s", "error")
            _state["failing"] = True


def export_once() -> bool:
    """Manda um lote do que falta. Devolve True se mandou algo (pode haver mais)."""
    tasks = db.q("""SELECT id, job_id, key, step, status, error, worker, payload->>'prompt' AS prompt, result, created_at, claimed_at, finished_at
                    FROM tasks WHERE observed_at IS NULL AND status IN ('done', 'failed', 'cancelled') AND finished_at > now() - interval '7 days'
                    ORDER BY id LIMIT 50""")
    runs = db.q("SELECT * FROM agent_runs WHERE observed_at IS NULL AND created_at > now() - interval '7 days' ORDER BY id LIMIT 10")
    events = db.q("""SELECT e.id, e.job_id, e.at, e.step, e.kind, e.text FROM jobs j
                     CROSS JOIN LATERAL (SELECT * FROM job_events e WHERE e.job_id = j.id AND e.id > j.observed_event AND e.kind <> 'log' ORDER BY e.id LIMIT 200) e
                     WHERE j.updated_at > now() - interval '7 days' OR j.status IN ('queued', 'running')
                     ORDER BY e.id LIMIT 500""")
    if not (tasks or runs or events):
        return False
    job_ids = {r["job_id"] for r in (*tasks, *runs, *events)}
    jobs = {j["id"]: j for j in db.q("""SELECT j.id, j.title, j.repo, j.agent, j.status, j.ticket, c.name AS client FROM jobs j
                                        LEFT JOIN clients c ON c.id = j.client_id WHERE j.id = ANY(%s)""", list(job_ids))}
    spans: list[dict] = []
    for t in tasks:
        spans.append(_task_span(jobs[t["job_id"]], t))
    for r in runs:
        spans.extend(_run_spans(jobs[r["job_id"]], r))
    for e in events:
        spans.append(_event_span(jobs[e["job_id"]], e))
    for i in range(0, len(spans), 200):
        _request("POST", "/api/public/otel/v1/traces", _otlp(spans[i:i + 200]))
    if tasks:
        db.q("UPDATE tasks SET observed_at = now() WHERE id = ANY(%s)", [t["id"] for t in tasks])
    if runs:
        db.q("UPDATE agent_runs SET observed_at = now() WHERE id = ANY(%s)", [r["id"] for r in runs])
    last: dict[int, int] = {}
    for e in events:
        last[e["job_id"]] = max(last.get(e["job_id"], 0), e["id"])
    for job_id, event_id in last.items():
        db.q("UPDATE jobs SET observed_event = GREATEST(observed_event, %s) WHERE id = %s", event_id, job_id)
    return True


# ---------------------------------------------------------------- spans (OTLP JSON com os atributos do Langfuse)

def _clean(value: Any, limit: int = TEXT_MAX) -> str:
    s = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    s = redact.text(s)
    return s if len(s) <= limit else s[:limit] + f"\n… ({len(s) - limit} caracteres omitidos)"


def _ns(value: Any) -> str:
    if isinstance(value, datetime):
        value = value.timestamp()
    return str(int(float(value or time.time()) * 1e9))


def _trace_attrs(job: dict) -> dict:
    ticket = job.get("ticket") or {}
    tags = [job["repo"], job["agent"], *([ticket["kind"]] if ticket.get("kind") else []), *([job["client"]] if job.get("client") else [])]
    attrs = {"langfuse.trace.name": f"job #{job['id']} · {job['title']}"[:200], "session.id": job["repo"], "user.id": job.get("client") or "operador",
             "langfuse.trace.tags": tags, "langfuse.trace.metadata.job": str(job["id"]), "langfuse.trace.metadata.repo": job["repo"]}
    if ticket.get("url"):
        attrs["langfuse.trace.metadata.ticket"] = ticket["url"]
    if ticket.get("kind") == "benchmark":
        # Benchmark (benchmark.py): a rodada é a sessão; caso e modelo nas tags, para filtrar e comparar no Langfuse.
        attrs["session.id"] = f"benchmark #{ticket.get('run')}"
        attrs["langfuse.trace.tags"] = [*tags, f"benchmark #{ticket.get('run')}", f"caso:{ticket.get('case')}", *([f"modelo:{ticket['model']}"] if ticket.get("model") else [])]
        attrs["langfuse.trace.metadata.benchmark"] = str(ticket.get("run"))
        attrs["langfuse.trace.metadata.caso"] = str(ticket.get("case"))
    if ENVIRONMENT:
        attrs["langfuse.environment"] = ENVIRONMENT
    return attrs


def _span(job: dict, key: str, name: str, kind: str, start: Any, end: Any, parent: str | None = None, error: str | None = None, **attrs: Any) -> dict:
    a = {**_trace_attrs(job), "langfuse.observation.type": kind, **{k: v for k, v in attrs.items() if v is not None}}
    if error:
        a["langfuse.observation.level"] = "ERROR"
        a["langfuse.observation.status_message"] = _clean(error, 1000)
    return {"traceId": trace_id(job["id"]), "spanId": _hex(key, 16), **({"parentSpanId": parent} if parent else {}), "name": name[:200], "kind": 1,
            "startTimeUnixNano": _ns(start), "endTimeUnixNano": _ns(end or start), "attributes": a,
            "status": {"code": 2, "message": _clean(error, 1000)} if error else {"code": 1}}


def _task_span(job: dict, t: dict) -> dict:
    result = t["result"] or {}
    return _span(job, f"task-{t['id']}", t["key"], "span", t["claimed_at"] or t["created_at"], t["finished_at"],
                 error=t["error"] or (None if t["status"] == "done" else t["status"]),
                 **{"langfuse.observation.input": _clean(t["prompt"]) if t["prompt"] else None,
                    "langfuse.observation.output": _clean(result) if result else None,
                    "langfuse.observation.metadata.step": t["step"], "langfuse.observation.metadata.worker": t["worker"] or "",
                    "langfuse.observation.metadata.status": t["status"], "langfuse.observation.metadata.queued_at": t["created_at"].isoformat()})


def _run_spans(job: dict, r: dict) -> list[dict]:
    data = r["data"] or {}
    run_key = f"run-{r['id']}"
    run_id = _hex(run_key, 16)
    parent = _hex(f"task-{r['task_id']}", 16) if r["task_id"] else None
    start, end = r["started_at"], r["ended_at"] or r["started_at"]
    failed = r["exit_code"] not in (0, None) or (r["outcome"] or "").startswith(("erro", "cancelado"))
    out = [_span(job, run_key, r["agent"], "agent", start, end, parent=parent,
                 error=(r["outcome"] or f"saiu com {r['exit_code']}") if failed else None,
                 **{"langfuse.observation.input": _clean(data.get("prompt") or "", 50_000), "langfuse.observation.output": _clean(data.get("output") or "", 20_000),
                    "langfuse.observation.metadata.exit_code": str(r["exit_code"]), "langfuse.observation.metadata.turns": str(r["turns"] or ""),
                    "langfuse.observation.metadata.outcome": r["outcome"] or "", "langfuse.observation.metadata.session": data.get("session") or ""})]
    # Tokens e custo: uma generation por modelo (o Claude Code pode usar mais de um), ou uma só com o total. O custo
    # estimado (Codex e Gemini) não vai: o Langfuse calcula o dele pela tabela de preços que mantém.
    models = data.get("models") or {}
    if not models and (r["model"] or r["input_tokens"] is not None):
        models = {r["model"] or r["agent"]: {"input": r["input_tokens"], "output": r["output_tokens"], "cache_read": r["cache_read_tokens"],
                               "cache_creation": r["cache_creation_tokens"], "cost_usd": float(r["cost_usd"]) if r["cost_usd"] is not None else None}}
    for name, u in models.items():
        usage = {k: int(u[src]) for k, src in (("input", "input"), ("output", "output"), ("cache_read_input_tokens", "cache_read"),
                                               ("cache_creation_input_tokens", "cache_creation")) if isinstance(u.get(src), (int, float))}
        out.append(_span(job, f"{run_key}-model-{name}", name, "generation", start, end, parent=run_id,
                         **{"langfuse.observation.model.name": name, "langfuse.observation.usage_details": json.dumps(usage) if usage else None,
                            "langfuse.observation.cost_details": json.dumps({"total": u["cost_usd"]})
                            if isinstance(u.get("cost_usd"), (int, float)) and not data.get("cost_estimated") else None}))
    # Ferramentas e texto do agente, na ordem em que chegaram.
    events = data.get("events") or []
    results = {e.get("id"): e for e in events if e.get("kind") == "tool_result"}
    tools = {e.get("id"): f"{run_key}-tool-{e.get('id')}" for e in events if e.get("kind") == "tool_use" and e.get("id")}
    for i, e in enumerate(events):
        kind = e.get("kind")
        under = _hex(tools[e["parent"]], 16) if e.get("parent") in tools else run_id
        if kind == "tool_use" and e.get("id"):
            res = results.get(e["id"]) or {}
            out.append(_span(job, tools[e["id"]], str(e.get("name") or "ferramenta"), "tool", e.get("t"), res.get("t") or end, parent=under,
                             error=_clean(res.get("output") or "erro", 1000) if res.get("error") else None,
                             **{"langfuse.observation.input": _clean(e.get("input") or ""), "langfuse.observation.output": _clean(res.get("output") or "")}))
        elif kind in ("text", "thinking"):
            out.append(_span(job, f"{run_key}-ev-{i}", "texto" if kind == "text" else "raciocínio", "event", e.get("t"), e.get("t"), parent=under,
                             **{"langfuse.observation.output": _clean(e.get("text") or "")}))
    return out


def _event_span(job: dict, e: dict) -> dict:
    return _span(job, f"event-{e['id']}", e["text"][:120], "event", e["at"], e["at"], error=e["text"] if e["kind"] == "error" else None,
                 **{"langfuse.observation.input": _clean(e["text"]), "langfuse.observation.metadata.kind": e["kind"],
                    "langfuse.observation.metadata.step": e["step"] or ""})


def _value(v: Any) -> dict:
    if isinstance(v, bool):
        return {"boolValue": v}
    if isinstance(v, int):
        return {"intValue": str(v)}
    if isinstance(v, float):
        return {"doubleValue": v}
    if isinstance(v, (list, tuple)):
        return {"arrayValue": {"values": [_value(x) for x in v]}}
    return {"stringValue": v if isinstance(v, str) else str(v)}


def _otlp(spans: list[dict]) -> dict:
    for s in spans:
        s["attributes"] = [{"key": k, "value": _value(v)} for k, v in s["attributes"].items()]
    return {"resourceSpans": [{"resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "vvbuilder"}}]},
                               "scopeSpans": [{"scope": {"name": "vvbuilder", "version": "1"}, "spans": spans}]}]}
