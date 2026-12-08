"""Benchmark da esteira: um conjunto fixo de bugs de referência para medir os agentes (acerto, custo e tempo por CLI e
modelo), comparável entre rodadas.

O conjunto fica em bench/: um repositório pequeno (base/, a Loja API em Node sem dependências, com testes e o
contrato no VVPost) e os casos (casos/<id>/caso.json), cada um com o defeito que entra na base, a issue que a esteira
recebe e um teste oculto (casos/<id>/oraculo.test.js). O oráculo roda junto da regressão de bench/oraculo/, que cobre a
API inteira: o caso só conta como resolvido se o defeito sumiu e nada mais quebrou.

Uma rodada (POST /api/benchmarks) cruza casos × agentes (CLI e modelo) × repetições. Cada combinação vira um job comum
da esteira num repositório próprio do caso (kind "bench", bench-<caso>), sem revisão humana e sem memória entre jobs.
Quando o job termina, o passo "oracle" do worker põe o teste oculto na pasta do job, roda e tira; o agente nunca vê o
oráculo, que vai do orquestrador para o worker só nesse passo. O resultado de cada combinação:

    acertou         entregou e o oráculo passou: o PR que a esteira abriria corrige o defeito
    entrega_errada  entregou, mas o oráculo reprovou: o PR estaria errado (o pior caso: gates e Revisor deixaram passar)
    barrada         o oráculo passou, mas a esteira não entregou (gates ou Revisor barraram uma correção certa)
    nao_corrigiu    não entregou e o oráculo reprovou
    cancelado       o job foi cancelado (não conta nas taxas)
    erro            o oráculo não rodou (não conta nas taxas)

As métricas de cada combinação ficam gravadas no fim (custo, tokens, tempo de agente e de máquina, correções, score), para
a comparação não mudar depois. A versão do conjunto (hash da base, dos casos e dos oráculos) e a dos prompts entram na
rodada: só se comparam rodadas da mesma versão do conjunto. Os jobs do benchmark ficam fora do desempenho da esteira
(metrics.py), que mede o trabalho real, mas o gasto deles conta no uso e nos tetos.
"""

from __future__ import annotations

import hashlib
import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import benchmark_swe, db, mecanismos, observability, roteador

router = APIRouter()

BENCH = Path(__file__).parent / "bench"
PROMPTS = Path(__file__).parent / "prompts"
# Pasta do oráculo dentro do repositório do job, só durante o passo oracle.
ORACLE_DIR = ".vvbuilder-oraculo"
# Projeto VVPost dos repositórios do benchmark no tenant (tenant/tenant.json).
VVPOST_PROJECT = "bench"
TICK_S = 5.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS bench_runs (
  id serial PRIMARY KEY,
  status text NOT NULL DEFAULT 'running',
  conjunto text NOT NULL,
  prompts text NOT NULL,
  config jsonb NOT NULL,
  note text,
  created_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz
);
CREATE TABLE IF NOT EXISTS bench_results (
  id serial PRIMARY KEY,
  run_id int NOT NULL REFERENCES bench_runs(id) ON DELETE CASCADE,
  caso text NOT NULL,
  agent text NOT NULL,
  model text NOT NULL DEFAULT '',
  rep int NOT NULL DEFAULT 1,
  job_id int REFERENCES jobs(id),
  status text NOT NULL DEFAULT 'pending',
  outcome text,
  oracle jsonb,
  metrics jsonb,
  started_at timestamptz,
  finished_at timestamptz,
  UNIQUE (run_id, caso, agent, model, rep)
);
CREATE INDEX IF NOT EXISTS bench_results_run ON bench_results (run_id);
"""

# O job que chegou aqui terminou para o benchmark (o oráculo pode rodar). "paused" (botão de parar) espera.
JOB_DONE = ("delivered", "released", "rejected", "failed", "gates_failed", "release_failed", "release_rejected", "budget_exceeded")
OUTCOMES = ("acertou", "entrega_errada", "barrada", "nao_corrigiu", "cancelado", "erro")

_start: Callable[[int], None] | None = None


# ------------------------------------------------------------------ o conjunto

class ConjuntoInvalido(Exception):
    pass


def _read_tree(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): p.read_text(encoding="utf-8") for p in sorted(root.rglob("*")) if p.is_file()}


@lru_cache(maxsize=1)
def _load() -> dict:
    base = _read_tree(BENCH / "base")
    oraculo = _read_tree(BENCH / "oraculo")
    casos: dict[str, dict] = {}
    for d in sorted((BENCH / "casos").iterdir()):
        if not (d / "caso.json").is_file():
            continue
        c = json.loads((d / "caso.json").read_text(encoding="utf-8"))
        if c.get("id") != d.name:
            raise ConjuntoInvalido(f"bench/casos/{d.name}: o id do caso.json tem de ser o nome da pasta")
        c["oraculo"] = (d / "oraculo.test.js").read_text(encoding="utf-8")
        c["seed"] = apply_bug(base, c["bug"], d.name)
        casos[d.name] = c
    digest = hashlib.sha256(json.dumps({"base": base, "oraculo": oraculo, "casos": {k: {x: v[x] for x in ("issue", "bug", "oraculo")} for k, v in casos.items()}},
                                       sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]
    return {"base": base, "oraculo": oraculo, "casos": casos, "versao": digest}


def apply_bug(base: dict[str, str], bug: list[dict], caso: str) -> dict[str, str]:
    """A base com o defeito do caso: cada troca ("de" → "para") tem de achar o trecho exatamente uma vez."""
    files = dict(base)
    for b in bug:
        text = files.get(b["arquivo"])
        if text is None or text.count(b["de"]) != 1:
            raise ConjuntoInvalido(f"bench/casos/{caso}: o trecho de {b['arquivo']} não aparece exatamente uma vez na base")
        files[b["arquivo"]] = text.replace(b["de"], b["para"], 1)
    return files


def conjunto() -> dict:
    """O conjunto para o painel e para a rodada: versão e casos, sem o oráculo."""
    data = _load()
    return {"versao": data["versao"], "casos": [{k: c.get(k) for k in ("id", "titulo", "nivel", "categoria")} for c in data["casos"].values()]}


def caso(caso_id: str) -> dict:
    c = _load()["casos"].get(caso_id) or benchmark_swe.caso(caso_id)  # o conjunto local ou uma instância do SWE-bench
    if c is None:
        raise KeyError(caso_id)
    return c


def repo_name(caso_id: str) -> str:
    return f"bench-{caso_id}"


def caso_of_repo(repo: str) -> str | None:
    if not repo.startswith("bench-"):
        return None
    c = repo[len("bench-"):]
    return c if c in _load()["casos"] or benchmark_swe.caso(c) else None


def seed(caso_id: str) -> dict:
    """O repositório do caso (a base com o defeito), para o worker criar o repositório local na primeira vez; de uma
    instância do SWE-bench, o repositório e o commit base que o worker busca."""
    c = caso(caso_id)
    if c.get("swe"):
        return benchmark_swe.seed(c)
    files = c["seed"]
    digest = hashlib.sha256(json.dumps(files, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]
    return {"hash": digest, "files": files}


def oracle_payload(caso_id: str) -> dict:
    """O que o passo oracle põe em ORACLE_DIR: o apoio, a regressão e o teste do caso. Numa instância do SWE-bench, o
    pedido da predição (o diff contra o commit base); a nota vem do harness oficial (benchmark_swe.py)."""
    if (c := caso(caso_id)).get("swe"):
        return benchmark_swe.oracle_payload(c)
    files = {**_load()["oraculo"], "caso.test.js": caso(caso_id)["oraculo"]}
    tests = sorted(f"{ORACLE_DIR}/{name}" for name in files if name.endswith(".test.js"))
    # TAP explícito: o worker lê "not ok N - ..." e "# pass N" (steps.py), e o node 23+ fora de terminal já sai no spec.
    return {"dir": ORACLE_DIR, "files": files, "command": ["node", "--test", "--test-reporter=tap", *tests]}


def simulated_payload(caso_id: str) -> dict:
    """Só para o agente simulado (testes sem chave): a correção certa (os arquivos da base que o defeito mudou) ou, com
    "simulado": "erra" no caso, uma mudança que não corrige (para a rodada mostrar uma entrega errada)."""
    c = caso(caso_id)
    if c.get("simulado") == "erra" or c.get("swe"):
        return {"erra": True, "files": {}}
    base = _load()["base"]
    return {"erra": False, "files": {b["arquivo"]: base[b["arquivo"]] for b in c["bug"]}}


def prompts_version() -> str:
    """Os prompts da esteira entram na rodada: uma mudança neles muda o resultado."""
    h = hashlib.sha256()
    for p in sorted(PROMPTS.glob("*.md")):
        h.update(p.name.encode() + b"\0" + p.read_bytes())
    return h.hexdigest()[:12]


# ------------------------------------------------------------------ banco e repositórios

def init(start: Callable[[int], None]) -> None:
    """start: conducao.start, para os jobs da rodada entrarem no grafo como os outros."""
    global _start
    _start = start
    db.script(SCHEMA)
    benchmark_swe.init()
    from . import replicas

    replicas.leader_loop("benchmark", tick, TICK_S)


def ensure_repos(casos: list[str]) -> None:
    for c in casos:
        db.q("""INSERT INTO repos (name, kind, default_branch, vvpost_project) VALUES (%s, 'bench', 'main', %s)
                ON CONFLICT (name) DO NOTHING""", repo_name(c), VVPOST_PROJECT)


def is_bench_repo(repo: str | None) -> bool:
    return bool(repo) and bool(db.one("SELECT 1 FROM repos WHERE name = %s AND kind = 'bench'", repo))


def ticket_of(job_id: int) -> dict:
    t = (db.one("SELECT ticket FROM jobs WHERE id = %s", job_id) or {}).get("ticket") or {}
    return t if t.get("kind") == "benchmark" else {}


# ------------------------------------------------------------------ rodada

class AgenteInput(BaseModel):
    agent: str = Field(min_length=1, max_length=40)
    model: str | None = Field(default=None, max_length=120)


class RodadaInput(BaseModel):
    agentes: list[AgenteInput] = Field(min_length=1, max_length=6)
    casos: list[str] | None = None
    repeticoes: int = Field(default=1, ge=1, le=5)
    paralelo: int = Field(default=2, ge=1, le=8)
    max_fixes: int | None = Field(default=None, ge=0, le=5)
    # Teto da rodada inteira: passou dele, as combinações que faltam não começam (as que estão rodando terminam).
    teto_usd: float | None = Field(default=None, gt=0, le=1000)
    # Passo de plano nesta rodada ("sempre" ou "nunca"); sem ele, o das regras do painel.
    plano: str | None = Field(default=None, pattern="^(sempre|nunca)$")
    # Mecanismos desta rodada (mecanismos.py), por cima das regras: {"mapa": false} é o braço sem o mapa do repositório;
    # {"investigacao": true} roda a rodada no modo de investigação (o REA nas combinações com DeepSeek).
    mecanismos: dict[str, bool] | None = None
    # Níveis do roteador desta rodada (roteador.validar), por cima das regras; só muda alguma coisa no agente "auto".
    roteador: dict | None = None
    # O Revisor desta rodada ({"agent", "model"}), por cima das regras: o benchmark não mexe mais no painel inteiro para
    # trocar o juiz (07/11: o Revisor cruzado entre modelos grátis exigiu trocar a regra global e lembrar de voltar).
    revisor: AgenteInput | None = None
    note: str | None = Field(default=None, max_length=300)
    # Conjunto da rodada: o local (sem nada) ou um conjunto do SWE-bench importado (benchmark_swe.py), como "verified-mini".
    swe: str | None = Field(default=None, max_length=80)


def create(body: RodadaInput) -> dict:
    data = _load()
    if body.swe:
        conhecidos = benchmark_swe.casos(body.swe)
        if not conhecidos:
            raise HTTPException(400, f"Conjunto do SWE-bench sem instâncias: {body.swe} (importe com scripts/swebench/conjunto.py)")
        data = {"casos": dict.fromkeys(conhecidos), "versao": benchmark_swe.versao(body.swe)}
    casos = body.casos or list(data["casos"])
    unknown = [c for c in casos if c not in data["casos"]]
    if unknown:
        raise HTTPException(400, f"Caso(s) fora do conjunto: {', '.join(unknown)}")
    agentes = [(a.agent.strip(), (a.model or "").strip()) for a in body.agentes]
    if len(set(agentes)) != len(agentes):
        raise HTTPException(400, "O mesmo agente e modelo aparece duas vezes.")
    if any(a == benchmark_swe.PURO and (not body.swe or not m) for a, m in agentes):
        raise HTTPException(400, f"O braço {benchmark_swe.PURO} é do SWE-bench (\"swe\") e precisa do modelo.")
    unknown_mec = [k for k in (body.mecanismos or {}) if k not in mecanismos.NOMES]
    if unknown_mec:
        raise HTTPException(400, f"Mecanismo(s) desconhecido(s): {', '.join(unknown_mec)} (use {', '.join(mecanismos.NOMES)})")
    try:
        rot = roteador.validar(body.roteador) if body.roteador is not None else None
    except ValueError as e:
        raise HTTPException(400, str(e))
    max_fixes = db.settings()["max_fixes"] if body.max_fixes is None else body.max_fixes
    settings = db.settings()
    config = {"casos": casos, **({"swe": body.swe} if body.swe else {}), "agentes": [{"agent": a, "model": m or None} for a, m in agentes], "repeticoes": body.repeticoes,
              "paralelo": body.paralelo, "max_fixes": max_fixes, "teto_usd": body.teto_usd,
              # O que mais muda o resultado e não está no conjunto nem nos prompts: as regras de quando.
              "reviewer_agent": body.revisor.agent.strip() if body.revisor else settings.get("reviewer_agent"),
              "reviewer_model": ((body.revisor.model or "").strip() or None) if body.revisor else settings.get("reviewer_model"),
              **({"revisor_da_rodada": True} if body.revisor else {}),
              "agent_max_turns": settings.get("agent_max_turns"), "job_budget_usd": settings.get("job_budget_usd"),
              "plano": body.plano or settings.get("plan_step") or "sempre",
              "mecanismos": {**mecanismos.padrao(), **mecanismos.limpar(settings.get("mecanismos")), **mecanismos.limpar(body.mecanismos)},
              **({"roteador": rot} if rot else {})}
    ensure_repos(casos)
    run = db.one("INSERT INTO bench_runs (conjunto, prompts, config, note) VALUES (%s, %s, %s, %s) RETURNING id",
                 data["versao"], prompts_version(), db.j(config), body.note)
    assert run is not None
    with db.pool.connection() as c, c.cursor() as cur:
        # Em ordem de repetição, caso e agente: com paralelo baixo, os agentes andam juntos e um não fica para o fim.
        cur.executemany("INSERT INTO bench_results (run_id, caso, agent, model, rep) VALUES (%s, %s, %s, %s, %s)",
                        [(run["id"], caso_id, a, m, rep) for rep in range(1, body.repeticoes + 1) for caso_id in casos for a, m in agentes])
    db.log("benchmark", f"rodada #{run['id']}: {len(casos)} caso(s) × {len(agentes)} agente(s) × {body.repeticoes} repetição(ões), conjunto {data['versao']}")
    return {"id": run["id"], "combinacoes": len(casos) * len(agentes) * body.repeticoes}


def _start_result(run: dict, r: dict) -> None:
    c = caso(r["caso"])
    # O braço puro do SWE-bench: um job do OpenCode que só roda o Coder (benchmark_swe.PURO, graph.after_code).
    puro = r["agent"] == benchmark_swe.PURO
    ticket = {"kind": "benchmark", "run": run["id"], "case": r["caso"], "rep": r["rep"], "model": r["model"] or None, "external_id": f"bench-{run['id']}-{r['id']}",
              "plano": "nunca" if puro else run["config"].get("plano"), "mecanismos": run["config"].get("mecanismos"),
              **({"puro": True} if puro else {}),
              **({"revisor": {"agent": run["config"]["reviewer_agent"], "model": run["config"].get("reviewer_model")}}
                 if run["config"].get("revisor_da_rodada") else {}),
              **({"roteador": run["config"]["roteador"]} if run["config"].get("roteador") else {})}
    job = db.one("""INSERT INTO jobs (title, issue, repo, agent, max_fixes, require_approval, ticket) VALUES (%s, %s, %s, %s, %s, false, %s) RETURNING id""",
                 f"[benchmark #{run['id']}] {c['titulo']}"[:200], c["issue"], repo_name(r["caso"]), "opencode" if puro else r["agent"],
                 0 if puro else run["config"]["max_fixes"], db.j(ticket))
    assert job is not None
    db.q("UPDATE bench_results SET job_id = %s, status = 'running', started_at = now() WHERE id = %s", job["id"], r["id"])
    who = r["agent"] + (f" ({r['model']})" if r["model"] else "")
    db.event(job["id"], "info", f"Benchmark #{run['id']}: caso {r['caso']} ({c['nivel']}, {c['categoria']}), {who}, repetição {r['rep']}. "
                                "Sem revisão humana e sem a memória do repositório; no fim, o teste oculto do caso decide se acertou.")
    if _start is not None:
        _start(job["id"])


def _enqueue_oracle(job_id: int, caso_id: str) -> None:
    job = db.one("SELECT id, title, issue, repo, agent FROM jobs WHERE id = %s", job_id)
    assert job is not None
    payload = {"step": "oracle", "job": {k: job[k] for k in ("id", "title", "issue", "repo", "agent")}, "oraculo": oracle_payload(caso_id)}
    db.q("INSERT INTO tasks (job_id, key, step, payload) VALUES (%s, 'oracle', 'oracle', %s) ON CONFLICT (job_id, key) DO NOTHING", job_id, db.j(payload))
    db.event(job_id, "step", "oracle: teste oculto do benchmark na fila", "oracle")


def outcome(delivered: bool, oracle_ok: bool) -> str:
    if delivered:
        return "acertou" if oracle_ok else "entrega_errada"
    return "barrada" if oracle_ok else "nao_corrigiu"


def job_metrics(job_id: int) -> dict:
    """O que a combinação custou e levou, gravado no fim (o oráculo não entra no tempo de máquina)."""
    j = db.one("""SELECT j.status, j.score, j.result ? 'delivery' AS delivered, (j.result->'gate_history'->0->>'ok')::boolean AS first_gates_ok,
                         greatest(jsonb_array_length(coalesce(j.result->'gate_history', '[]')) - 1, 0) AS fixes,
                         j.result->'critique'->>'verdict' AS critique, j.result->'critique'->>'agent' AS reviewer,
                         (SELECT count(*) FROM jsonb_array_elements(coalesce(j.result->'critique'->'findings', '[]')) f WHERE f->>'gravidade' = 'bloqueante') AS blocking,
                         (SELECT extract(epoch FROM max(t.finished_at) - j.created_at) FROM tasks t WHERE t.job_id = j.id AND t.key <> 'oracle') AS wall_s,
                         (SELECT sum(extract(epoch FROM t.finished_at - t.claimed_at)) FROM tasks t WHERE t.job_id = j.id AND t.key <> 'oracle'
                            AND t.claimed_at IS NOT NULL AND t.finished_at IS NOT NULL) AS machine_s
                  FROM jobs j WHERE j.id = %s""", job_id) or {}
    u = observability.jobs_usage([job_id]).get(job_id) or {}
    models = [r["model"] for r in db.q("SELECT DISTINCT model FROM agent_runs WHERE job_id = %s AND model IS NOT NULL AND step <> 'critique' ORDER BY 1", job_id)]
    return {"job_status": j.get("status"), "delivered": bool(j.get("delivered")), "score": j.get("score"), "first_gates_ok": j.get("first_gates_ok"),
            "fixes": j.get("fixes"), "critique": j.get("critique"), "reviewer": j.get("reviewer"), "blocking": j.get("blocking"),
            "wall_s": _f(j.get("wall_s")), "machine_s": _f(j.get("machine_s")), "agent_s": u.get("duration_s"), "runs": u.get("runs"),
            "cost_usd": u.get("cost_usd"), "cost_estimated": bool(u.get("cost_estimated")), "unpriced": u.get("unpriced"),
            "tokens_in": u.get("tokens_in"), "tokens_out": u.get("tokens_out"), "cache_read": u.get("cache_read"), "cache_creation": u.get("cache_creation"),
            "turns": u.get("turns"), "models": models}


def _tokens(m: list[dict]) -> int:
    return sum((x.get("tokens_in") or 0) + (x.get("cache_read") or 0) + (x.get("cache_creation") or 0) + (x.get("tokens_out") or 0) for x in m)


def _f(v: Any) -> float | None:
    return round(float(v), 1) if v is not None else None


def _finish(r: dict, outcome_: str, oracle: dict | None) -> None:
    metrics = job_metrics(r["job_id"]) if r["job_id"] else r.get("metrics")
    db.q("UPDATE bench_results SET status = 'done', outcome = %s, oracle = %s, metrics = %s, finished_at = now() WHERE id = %s",
         outcome_, db.j(oracle) if oracle is not None else None, db.j(metrics) if metrics is not None else None, r["id"])
    if r["job_id"]:
        label = {"acertou": "acertou", "entrega_errada": "entregou errado", "barrada": "corrigiu, mas a esteira barrou",
                 "nao_corrigiu": "não corrigiu", "cancelado": "cancelado", "erro": "o oráculo não rodou"}[outcome_]
        detail = f" ({oracle['pass']} de {oracle['pass'] + oracle['fail']} testes ocultos)" if oracle and "pass" in oracle else ""
        db.event(r["job_id"], "info" if outcome_ == "acertou" else "error", f"Benchmark: {label}{detail}.", "oracle")
        if outcome_ in ("acertou", "entrega_errada", "barrada", "nao_corrigiu"):
            observability.score(r["job_id"], "benchmark.acerto", 1 if outcome_ == "acertou" else 0, f"{r['caso']}: {outcome_}")


def tick() -> None:
    """O líder conduz as rodadas: oráculo de quem terminou, combinações novas até o paralelo, e o fim da rodada."""
    for run in db.q("SELECT id, config FROM bench_runs WHERE status = 'running' ORDER BY id"):
        _tick_run(run)


def _tick_run(run: dict) -> None:
    rows = db.q("""SELECT r.id, r.caso, r.agent, r.model, r.rep, r.job_id, r.status, j.status AS job_status,
                          t.status AS oracle_status, t.result AS oracle_result, t.error AS oracle_error
                   FROM bench_results r LEFT JOIN jobs j ON j.id = r.job_id LEFT JOIN tasks t ON t.job_id = r.job_id AND t.key = 'oracle'
                   WHERE r.run_id = %s ORDER BY r.id""", run["id"])
    for r in rows:
        if r["status"] == "running":
            if r["job_status"] == "cancelled":
                _finish(r, "cancelado", None)
            elif r["job_status"] in JOB_DONE:
                _enqueue_oracle(r["job_id"], r["caso"])
                db.q("UPDATE bench_results SET status = 'oracle' WHERE id = %s", r["id"])
        elif r["status"] == "oracle":
            if r["oracle_status"] == "done":
                o = r["oracle_result"] or {}
                if o.get("tipo") == "predicao":  # SWE-bench: a nota vem do harness (POST /api/benchmarks/{id}/avaliacao)
                    db.q("UPDATE bench_results SET status = 'avaliacao', oracle = %s, metrics = %s WHERE id = %s",
                         db.j(o), db.j(job_metrics(r["job_id"])), r["id"])
                    db.event(r["job_id"], "info", f"Benchmark: predição guardada ({len(o.get('patch') or '')} caracteres de diff); falta a nota do harness.", "oracle")
                else:
                    _finish(r, outcome(bool(job_metrics(r["job_id"])["delivered"]), bool(o.get("ok"))), o)
            elif r["oracle_status"] in ("failed", "cancelled"):
                _finish(r, "erro", {"error": (r["oracle_error"] or r["oracle_status"])[-1000:]})
    rows = db.q("SELECT id, caso, agent, model, rep, job_id, status FROM bench_results WHERE run_id = %s ORDER BY id", run["id"])
    active = sum(1 for r in rows if r["status"] in ("running", "oracle"))
    pending = [r for r in rows if r["status"] == "pending"]
    cap = run["config"].get("teto_usd")
    if pending and cap is not None and _spent(run["id"]) >= cap:
        db.q("UPDATE bench_results SET status = 'skipped', finished_at = now() WHERE run_id = %s AND status = 'pending'", run["id"])
        db.log("benchmark", f"rodada #{run['id']}: teto de US$ {cap:.2f} atingido; {len(pending)} combinação(ões) não começaram", "warn")
        pending = []
    for r in pending[: max(0, int(run["config"].get("paralelo") or 1) - active)]:
        try:
            _start_result(run, r)
        except Exception as e:  # um caso que não sobe não segura a rodada
            db.q("UPDATE bench_results SET status = 'done', outcome = 'erro', oracle = %s, finished_at = now() WHERE id = %s", db.j({"error": str(e)[-500:]}), r["id"])
            db.log("benchmark", f"rodada #{run['id']}: {r['caso']} com {r['agent']} não começou: {e}", "error")
    if not db.one("SELECT 1 FROM bench_results WHERE run_id = %s AND status IN ('pending', 'running', 'oracle', 'avaliacao')", run["id"]):
        db.q("UPDATE bench_runs SET status = 'done', finished_at = now() WHERE id = %s AND status = 'running'", run["id"])
        db.log("benchmark", f"rodada #{run['id']} terminou")


def _spent(run_id: int) -> float:
    return float((db.one("""SELECT coalesce(sum(a.cost_usd), 0)::float AS s FROM agent_runs a JOIN bench_results r ON r.job_id = a.job_id
                            WHERE r.run_id = %s""", run_id) or {}).get("s") or 0)


def cancel(run_id: int, by: str) -> dict:
    run = db.one("SELECT status FROM bench_runs WHERE id = %s", run_id)
    if run is None:
        raise HTTPException(404)
    if run["status"] != "running":
        raise HTTPException(409, "A rodada já terminou.")
    db.q("UPDATE bench_results SET status = 'skipped', finished_at = now() WHERE run_id = %s AND status = 'pending'", run_id)
    jobs = [r["job_id"] for r in db.q("SELECT job_id FROM bench_results WHERE run_id = %s AND status IN ('running', 'oracle') AND job_id IS NOT NULL", run_id)]
    for job_id in jobs:
        db.q("UPDATE tasks SET status = 'cancelled', error = %s, finished_at = now() WHERE job_id = %s AND status IN ('queued', 'running')", f"cancelado por {by}", job_id)
        db.q("UPDATE jobs SET status = 'cancelled', current_step = NULL, updated_at = now() WHERE id = %s AND status <> ALL(%s)", job_id, ["cancelled", *JOB_DONE])
        db.event(job_id, "info", f"Benchmark cancelado por {by}.")
    db.q("UPDATE bench_runs SET status = 'cancelled', finished_at = now() WHERE id = %s", run_id)
    db.q("UPDATE bench_results SET status = 'done', outcome = 'cancelado', finished_at = now() WHERE run_id = %s AND status IN ('running', 'oracle')", run_id)
    return {"ok": True, "jobs": jobs}


# ------------------------------------------------------------------ resultados

def _p50(values: list[float]) -> float | None:
    v = sorted(x for x in values if x is not None)
    if not v:
        return None
    mid = len(v) // 2
    return v[mid] if len(v) % 2 else (v[mid - 1] + v[mid]) / 2


def summarize(results: list[dict]) -> dict:
    """Uma linha do resumo (um agente e modelo, ou um nível): taxas sobre as combinações válidas (sem cancelado e erro)."""
    done = [r for r in results if r["status"] == "done"]
    valid = [r for r in done if r["outcome"] in ("acertou", "entrega_errada", "barrada", "nao_corrigiu")]
    count = {o: sum(1 for r in done if r["outcome"] == o) for o in OUTCOMES}
    m = [r["metrics"] or {} for r in valid]
    costs = [x["cost_usd"] for x in m if x.get("cost_usd") is not None]
    cost = sum(costs) if costs else None
    rate = lambda n: n / len(valid) if valid else None  # noqa: E731
    fixed = count["acertou"] + count["barrada"]
    return {"combinacoes": len(results), "terminadas": len(done), "validas": len(valid), **count,
            "taxa_acerto": rate(count["acertou"]), "taxa_entrega_errada": rate(count["entrega_errada"]),
            # O agente corrigiu (o oráculo passou), entregue ou não: mede o agente; a de acerto mede a esteira inteira.
            "taxa_corrigiu": rate(fixed), "taxa_gates_de_primeira": (sum(1 for x in m if x.get("first_gates_ok")) / sum(1 for x in m if x.get("first_gates_ok") is not None))
            if any(x.get("first_gates_ok") is not None for x in m) else None,
            "correcoes_media": sum(x.get("fixes") or 0 for x in m) / len(m) if m else None,
            "custo_usd": cost, "custo_por_acerto": cost / count["acertou"] if cost is not None and count["acertou"] else None,
            "custo_estimado": any(x.get("cost_estimated") for x in m), "sem_preco": sum(x.get("unpriced") or 0 for x in m),
            "tokens_in": sum(x.get("tokens_in") or 0 for x in m), "tokens_out": sum(x.get("tokens_out") or 0 for x in m),
            # Tudo o que os agentes leram e escreveram (entrada, cache lido e gravado, saída) sobre os acertos, como o custo por acerto.
            "tokens_por_acerto": _tokens(m) / count["acertou"] if count["acertou"] and _tokens(m) else None,
            "agente_p50_s": _p50([x.get("agent_s") for x in m]), "maquina_p50_s": _p50([x.get("machine_s") for x in m]),
            "total_p50_s": _p50([x.get("wall_s") for x in m])}


def _results(run_id: int) -> list[dict]:
    return db.q("""SELECT id, caso, agent, model, rep, job_id, status, outcome, oracle, metrics, started_at, finished_at
                   FROM bench_results WHERE run_id = %s ORDER BY caso, agent, model, rep""", run_id)


def _by_agent(results: list[dict]) -> list[dict]:
    keys = sorted({(r["agent"], r["model"]) for r in results})
    return [{"agent": a, "model": m or None, **summarize([r for r in results if (r["agent"], r["model"]) == (a, m)])} for a, m in keys]


def _previous(run: dict, agent: str, model: str | None) -> dict | None:
    """A rodada anterior terminada com o mesmo conjunto, agente e modelo: a base da comparação, só nos casos desta rodada."""
    casos = run["config"]["casos"]
    prev = db.one("""SELECT b.id, b.prompts, b.config, b.created_at FROM bench_runs b WHERE b.id < %s AND b.status = 'done' AND b.conjunto = %s
                     AND EXISTS (SELECT 1 FROM bench_results r WHERE r.run_id = b.id AND r.agent = %s AND r.model = %s AND r.status = 'done' AND r.caso = ANY(%s))
                     ORDER BY b.id DESC LIMIT 1""", run["id"], run["conjunto"], agent, model or "", casos)
    if prev is None:
        return None
    rows = [r for r in _results(prev["id"]) if r["agent"] == agent and r["model"] == (model or "") and r["caso"] in casos]
    s = summarize(rows)
    # Rodada de antes da chave dos mecanismos: o padrão, como a esteira era (sem investigação).
    mec = lambda config: {**mecanismos.padrao(), **((config or {}).get("mecanismos") or {})}
    return {"run": prev["id"], "same_prompts": prev["prompts"] == run["prompts"], "same_mecanismos": mec(prev.get("config")) == mec(run["config"]),
            "created_at": prev["created_at"], "casos": len({r["caso"] for r in rows}),
            **{k: s[k] for k in ("validas", "taxa_acerto", "taxa_entrega_errada", "taxa_corrigiu", "custo_por_acerto", "tokens_por_acerto", "custo_usd",
                           "agente_p50_s", "total_p50_s")}}


def run_view(run_id: int, detail: bool = True) -> dict:
    run = db.one("SELECT * FROM bench_runs WHERE id = %s", run_id)
    if run is None:
        raise HTTPException(404)
    results = _results(run_id)
    agents = _by_agent(results)
    for a in agents:
        a["anterior"] = _previous(run, a["agent"], a["model"])
    out = {**run, "conjunto_atual": run["conjunto"] == _load()["versao"], "agentes": agents, "total": summarize(results)}
    if detail:
        casos = _load()["casos"] if not run["config"].get("swe") else {c: benchmark_swe.caso(c) or {} for c in run["config"]["casos"]}
        out["por_nivel"] = [{"nivel": n, **summarize([r for r in results if casos.get(r["caso"], {}).get("nivel") == n])}
                            for n in ("fácil", "média", "difícil") if any(casos.get(r["caso"], {}).get("nivel") == n for r in results)]
        out["casos"] = [{**{k: casos[c].get(k) for k in ("id", "titulo", "nivel", "categoria")}} for c in run["config"]["casos"] if c in casos]
        pesados = ("output", "patch", "log_harness", "trajetoria", "tests_status")  # inteiros no export (benchmark_swe.exportar)
        out["resultados"] = [{**r, "oracle": {k: v for k, v in (r["oracle"] or {}).items() if k not in pesados} if r["oracle"] else None} for r in results]
        out["trace_urls"] = {r["job_id"]: observability.trace_url(r["job_id"]) for r in results if r["job_id"]} if observability.configured() else {}
    return out


# ------------------------------------------------------------------ rotas

@router.get("/api/benchmarks/conjunto")
def get_conjunto():
    return conjunto()


@router.post("/api/benchmarks", status_code=201)
def post_run(body: RodadaInput):
    return create(body)


@router.get("/api/benchmarks")
def list_runs(limit: int = 20):
    return [run_view(r["id"], detail=False) for r in db.q("SELECT id FROM bench_runs ORDER BY id DESC LIMIT %s", max(1, min(limit, 100)))]


@router.get("/api/benchmarks/{run_id}")
def get_run(run_id: int):
    return run_view(run_id)


class CancelInput(BaseModel):
    by: str = Field(default="painel", max_length=80)


@router.post("/api/benchmarks/{run_id}/cancel")
def post_cancel(run_id: int, body: CancelInput | None = None):
    return cancel(run_id, (body.by if body else "painel").strip() or "painel")


# ------------------------------------------------------------------ SWE-bench (benchmark_swe.py)

@router.post("/api/benchmarks/swe/instancias")
def post_swe_instancias(body: benchmark_swe.ImportarInput):
    return benchmark_swe.importar(body)


@router.get("/api/benchmarks/{run_id}/predicoes")
def get_predicoes(run_id: int, agent: str | None = None, model: str | None = None):
    return benchmark_swe.predicoes(run_id, agent, model)


@router.post("/api/benchmarks/{run_id}/avaliacao")
def post_avaliacao(run_id: int, body: benchmark_swe.AvaliacaoInput):
    if db.one("SELECT 1 FROM bench_runs WHERE id = %s", run_id) is None:
        raise HTTPException(404)
    return benchmark_swe.aplicar_avaliacao(run_id, body, job_metrics, _finish)


@router.get("/api/benchmarks/{run_id}/export")
def get_export(run_id: int):
    return benchmark_swe.exportar(run_id)
