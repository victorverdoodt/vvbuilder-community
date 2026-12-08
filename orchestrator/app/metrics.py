"""Desempenho da esteira: quantos jobs de agente terminam em entrega, quantos sem ninguém intervir, quanto os gates
reprovam e quanto tempo cada job e cada passo leva. O painel mostra na aba Uso e custo (GET /api/metrics).

Conta os jobs de código criados no período: os de issue, do painel e de conflito. Ficam de fora os de deploy (agente
"deploy") e as análises de erro (ticket log_analysis), que não escrevem código, e os do benchmark (benchmark.py), que
têm as métricas deles, e as rodadas externas (externo.py), que não são da esteira.

    entregue          o job chegou à entrega (result.delivery): PR aberto, ou o commit no repositório local
    decidido          entregue, recusado na revisão, parado nos gates ou com falha (não conta cancelado nem em andamento)
    sem intervenção   entregue com aprovação automática e sem retomada manual (jobs.retries)
    gates de primeira a primeira rodada dos gates passou, sem correção
    tempo até o PR    da criação do job ao fim do passo deliver (inclui a fila e a espera da aprovação)
    tempo de máquina  a soma dos passos no worker (do claim ao fim)
    tokens            entrada (sem cache), cache lido, cache gravado e saída, somados (a convenção do observe.py do worker);
                      por entrega, como o custo, conta também os jobs que não entregaram
    cache             a fração da entrada que veio do cache lido (lido / (entrada + lido + gravado))
    cache por CLI     o mesmo por CLI, passo e execução nova ou sessão retomada (o Fixer continua o Coder), com a entrada
                      e o custo médios por execução: as CLIs cobram o cache de jeitos diferentes (o Claude Code grava e lê
                      por bloco, o OpenCode e o Codex só leem o prefixo igual), e é aqui que a retomada mostra se paga

A retomada apaga o passo que falhou (api_jobs.retry): o tempo e a falha dele saem da tabela por passo, e a execução do agente
continua em agent_runs. A contagem de retomadas começou com esta versão: jobs anteriores contam como sem retomada.
"""

from __future__ import annotations

from typing import Any

from . import db

SCHEMA = "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS retries int NOT NULL DEFAULT 0;"

IN_PROGRESS = ("queued", "running", "awaiting_approval", "awaiting_answer")

_JOBS = """
WITH j AS (
  SELECT j.id, j.agent, j.repo, j.status, j.created_at, j.retries,
         coalesce(j.ticket->>'kind', 'painel') AS origin,
         j.result ? 'delivery' AS delivered,
         EXISTS (SELECT 1 FROM job_events e WHERE e.job_id = j.id AND e.kind = 'info' AND e.text LIKE 'Aprovado automaticamente%%') AS auto_approved,
         (j.result->'gate_history'->0->>'ok')::boolean AS first_gates_ok,
         coalesce(j.result->'gate_history', '[]') AS gate_history, jsonb_array_length(coalesce(j.result->'gate_history', '[]')) AS gate_rounds,
         (SELECT extract(epoch FROM max(t.finished_at) - j.created_at) FROM tasks t WHERE t.job_id = j.id AND t.key = 'deliver' AND t.status = 'done') AS to_pr_s,
         (SELECT sum(extract(epoch FROM t.finished_at - t.claimed_at)) FROM tasks t WHERE t.job_id = j.id AND t.claimed_at IS NOT NULL AND t.finished_at IS NOT NULL) AS machine_s,
         (SELECT sum(r.cost_usd) FROM agent_runs r WHERE r.job_id = j.id)::float AS cost_usd,
         (SELECT sum(coalesce(r.input_tokens, 0) + coalesce(r.cache_read_tokens, 0) + coalesce(r.cache_creation_tokens, 0)) FROM agent_runs r WHERE r.job_id = j.id) AS prompt_tokens,
         (SELECT sum(r.cache_read_tokens) FROM agent_runs r WHERE r.job_id = j.id) AS cache_read_tokens,
         (SELECT sum(r.output_tokens) FROM agent_runs r WHERE r.job_id = j.id) AS output_tokens
  FROM jobs j
  WHERE j.created_at > now() - make_interval(days => %s) AND j.agent <> 'deploy' AND coalesce(j.ticket->>'kind', '') NOT IN ('log_analysis', 'benchmark', 'externo', 'autoajuste')
), d AS (
  SELECT *, delivered OR status NOT IN ('queued', 'running', 'awaiting_approval', 'awaiting_answer', 'paused', 'cancelled') AS decided FROM j
)
"""

# Uma linha de resumo: o total ou um grupo (agente, origem). Taxas em fração (0 a 1), null sem base para calcular.
_SUMMARY = """count(*) AS jobs, count(*) FILTER (WHERE decided) AS decided, count(*) FILTER (WHERE delivered) AS delivered,
  count(*) FILTER (WHERE delivered AND auto_approved AND retries = 0) AS autonomous,
  count(*) FILTER (WHERE delivered AND retries = 0) AS delivered_no_retry,
  count(*) FILTER (WHERE status = 'gates_failed') AS gates_failed, count(*) FILTER (WHERE status = 'rejected') AS rejected,
  count(*) FILTER (WHERE status = 'failed') AS failed, count(*) FILTER (WHERE status = 'cancelled') AS cancelled,
  count(*) FILTER (WHERE NOT decided AND status <> 'cancelled') AS in_progress, sum(retries)::int AS retries,
  (count(*) FILTER (WHERE delivered))::float / nullif(count(*) FILTER (WHERE decided), 0) AS success_rate,
  (count(*) FILTER (WHERE delivered AND auto_approved AND retries = 0))::float / nullif(count(*) FILTER (WHERE decided), 0) AS autonomous_rate,
  (count(*) FILTER (WHERE first_gates_ok))::float / nullif(count(*) FILTER (WHERE first_gates_ok IS NOT NULL), 0) AS first_gates_rate,
  avg(gate_rounds - 1) FILTER (WHERE gate_rounds > 0)::float AS fixes_avg,
  percentile_cont(0.5) WITHIN GROUP (ORDER BY to_pr_s) AS to_pr_p50_s, percentile_cont(0.9) WITHIN GROUP (ORDER BY to_pr_s) AS to_pr_p90_s,
  percentile_cont(0.5) WITHIN GROUP (ORDER BY machine_s) FILTER (WHERE decided) AS machine_p50_s,
  sum(cost_usd)::float AS cost_usd, sum(cost_usd)::float / nullif(count(*) FILTER (WHERE delivered), 0) AS cost_per_delivery,
  (sum(prompt_tokens) + sum(output_tokens))::bigint AS tokens,
  (sum(prompt_tokens) + sum(output_tokens))::float / nullif(count(*) FILTER (WHERE delivered), 0) AS tokens_per_delivery,
  sum(cache_read_tokens)::float / nullif(sum(prompt_tokens), 0) AS cache_rate"""


def init() -> None:
    db.script(SCHEMA)


def performance(days: int) -> dict[str, Any]:
    total = db.one(f"{_JOBS} SELECT {_SUMMARY} FROM d", days)
    by = lambda col: db.q(f"{_JOBS} SELECT {col} AS key, {_SUMMARY} FROM d GROUP BY 1 ORDER BY count(*) DESC, 1", days)  # noqa: E731
    # Cada rodada dos gates (result.gate_history) com o resultado de cada gate.
    gates = db.q(f"""{_JOBS} SELECT g.key AS gate, count(*) AS rounds, count(*) FILTER (WHERE g.value = 'false'::jsonb) AS failures,
                        count(DISTINCT d.id) FILTER (WHERE g.value = 'false'::jsonb) AS jobs_failed, count(DISTINCT d.id) AS jobs,
                        count(*) FILTER (WHERE g.value = 'false'::jsonb AND (h->>'iteration')::int = 0) AS first_round_failures
                      FROM d, jsonb_array_elements(d.gate_history) h, jsonb_each(coalesce(h->'gates', '{{}}')) g
                      GROUP BY 1 ORDER BY failures DESC, 1""", days)
    # Passos do worker: duração (do claim ao fim) e fila (da criação ao claim), na ordem em que aparecem na esteira.
    steps = db.q(f"""{_JOBS} SELECT regexp_replace(t.key, '-[0-9]+$', '') AS step, count(*) AS runs, count(*) FILTER (WHERE t.status = 'failed') AS failed,
                        percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM t.finished_at - t.claimed_at)) AS p50_s,
                        percentile_cont(0.9) WITHIN GROUP (ORDER BY extract(epoch FROM t.finished_at - t.claimed_at)) AS p90_s,
                        percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM t.claimed_at - t.created_at)) AS queue_p50_s
                      FROM tasks t JOIN d ON d.id = t.job_id
                      WHERE t.claimed_at IS NOT NULL AND t.finished_at IS NOT NULL AND t.status IN ('done', 'failed')
                      GROUP BY 1 ORDER BY min(t.id)""", days)
    # Tokens por passo (plan, code, fix, critique...; as rodadas e as novas tentativas do roteador juntas): onde o job gasta.
    tokens = db.q(f"""{_JOBS} SELECT regexp_replace(r.step, '(-r[0-9]+)?(-[0-9]+)?$', '') AS step, count(*) AS runs,
                         sum(coalesce(r.input_tokens, 0) + coalesce(r.cache_read_tokens, 0) + coalesce(r.cache_creation_tokens, 0) + coalesce(r.output_tokens, 0))::bigint AS tokens,
                         percentile_cont(0.5) WITHIN GROUP (ORDER BY coalesce(r.input_tokens, 0) + coalesce(r.cache_read_tokens, 0)
                                                                     + coalesce(r.cache_creation_tokens, 0) + coalesce(r.output_tokens, 0)) AS tokens_p50,
                         sum(r.output_tokens)::bigint AS output_tokens,
                         sum(r.cache_read_tokens)::float / nullif(sum(coalesce(r.input_tokens, 0) + coalesce(r.cache_read_tokens, 0) + coalesce(r.cache_creation_tokens, 0)), 0) AS cache_rate,
                         percentile_cont(0.5) WITHIN GROUP (ORDER BY r.turns) AS turns_p50
                       FROM agent_runs r JOIN d ON d.id = r.job_id WHERE r.step IS NOT NULL AND r.input_tokens IS NOT NULL
                       GROUP BY 1 ORDER BY tokens DESC NULLS LAST, 1""", days)
    cache = db.q(f"""{_JOBS} SELECT r.agent, regexp_replace(r.step, '(-r[0-9]+)?(-[0-9]+)?$', '') AS step,
                        (r.data->>'resumed') IS NOT NULL AS retomada, count(*) AS runs,
                        sum(r.cache_read_tokens)::float / nullif(sum(coalesce(r.input_tokens, 0) + coalesce(r.cache_read_tokens, 0) + coalesce(r.cache_creation_tokens, 0)), 0) AS cache_rate,
                        sum(r.cache_creation_tokens)::float / nullif(sum(coalesce(r.input_tokens, 0) + coalesce(r.cache_read_tokens, 0) + coalesce(r.cache_creation_tokens, 0)), 0) AS cache_write_rate,
                        avg(coalesce(r.input_tokens, 0) + coalesce(r.cache_read_tokens, 0) + coalesce(r.cache_creation_tokens, 0)) AS prompt_tokens_avg,
                        avg(r.cost_usd)::float AS cost_avg
                      FROM agent_runs r JOIN d ON d.id = r.job_id WHERE r.step IS NOT NULL AND r.input_tokens IS NOT NULL
                      GROUP BY 1, 2, 3 ORDER BY 1, 2, 3""", days)
    return {"days": days, "total": total, "by_agent": by("agent"), "by_origin": by("origin"), "by_repo": by("repo"), "gates": gates, "steps": steps,
            "tokens": tokens, "cache": cache}


# ------------------------------------------------------------------ o resumo da semana

def _janela(ate_dias: int, dias: int) -> dict[str, Any]:
    """Os quatro números do alto de Uso e custo para os jobs decididos criados entre ate_dias + dias e ate_dias atrás."""
    from . import condutancia as cd
    from .entrega import valor
    rows = db.q("""
        SELECT j.repo, j.status, j.retries, j.result ? 'delivery' AS delivered, j.result ? 'errada' AS errada, j.result->'rotas'->'code'->>'nivel' AS nivel,
               greatest(jsonb_array_length(coalesce(j.result->'gate_history', '[]')) - 1, 0) AS fixes,
               (SELECT sum(r.cost_usd) FROM agent_runs r WHERE r.job_id = j.id)::float AS usd,
               (SELECT sum(extract(epoch FROM t.finished_at - t.claimed_at)) FROM tasks t WHERE t.job_id = j.id
                  AND t.finished_at IS NOT NULL AND t.claimed_at IS NOT NULL)::float / 3600 AS horas
        FROM jobs j
        WHERE j.created_at > now() - make_interval(days => %s) AND j.created_at <= now() - make_interval(days => %s)
          AND j.agent <> 'deploy' AND coalesce(j.ticket->>'kind', '') <> ALL(%s)
          AND (j.result ? 'delivery' OR j.status NOT IN ('queued', 'running', 'awaiting_approval', 'awaiting_answer', 'paused', 'cancelled'))""",
                ate_dias + dias, ate_dias, list(cd.FORA))
    n = len(rows)
    # Acerto e V sobre o mesmo conjunto: os jobs que a condutância sabe julgar (resultado ≠ None). A entrega errada
    # (errada.py: revert, issue reaberta, o gerente) não é acerto e custa no V.
    julgados = [(r, e) for r in rows
                if (e := cd.resultado(bool(r["delivered"]), r["status"], int(r["fixes"] or 0), int(r["retries"] or 0), bool(r.get("errada")))) is not None]
    vs = [valor(e, r["usd"], r["horas"], bool(r.get("errada")), repo=r["repo"], nivel=r["nivel"]) for r, e in julgados]
    media = lambda xs: round(sum(xs) / len(xs), 4) if xs else None  # noqa: E731
    return {"jobs": n, "julgados": len(julgados), "entregues": sum(1 for r in rows if r["delivered"]),
            "acerto": round(sum(1 for r, _ in julgados if r["delivered"] and not r.get("errada")) / len(julgados), 4) if julgados else None,
            "v_por_job": media(vs), "usd_por_job": media([r["usd"] or 0.0 for r in rows]),
            "horas_por_job": media([r["horas"] or 0.0 for r in rows])}


def resumo(dias: int) -> dict[str, Any]:
    """V por job (a moeda única da entrega, entrega.py), acerto, US$ e horas de máquina por job, na janela e na anterior
    do mesmo tamanho, para o painel mostrar a variação. Conta os jobs decididos (entregues, recusados, parados, falhos)."""
    return {"dias": dias, "atual": _janela(0, dias), "anterior": _janela(dias, dias)}
