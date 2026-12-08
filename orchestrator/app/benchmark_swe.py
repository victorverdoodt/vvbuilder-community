"""SWE-bench no benchmark da esteira: casos reais de projetos Python (o SWE-bench Verified Mini, 50 instâncias), com a
nota dada pelo harness oficial do SWE-bench, fora do VVBuilder.

O caminho de uma instância:

    importar   scripts/swebench/conjunto.py baixa o conjunto (Hugging Face) e manda só o que é público para o agente:
               repositório, commit base, enunciado e dificuldade (POST /api/benchmarks/swe/instancias). O patch de
               referência, o test_patch, os testes FAIL_TO_PASS/PASS_TO_PASS e as dicas nunca entram aqui: a recusa é
               explícita, para nenhum passo da esteira poder ver a resposta.
    job        o caso vira um job comum do benchmark (benchmark.py) num repositório bench-<instância>: o worker busca o
               commit base no GitHub (só aquele commit, sem o histórico depois dele) e a issue é o enunciado.
    predição   no lugar do teste oculto, o passo oracle devolve o diff do que o job deixou contra o commit base, inteiro
               (o "model_patch" do SWE-bench). O resultado fica em "avaliacao" até a nota voltar.
    avaliação  scripts/swebench/avaliar.py exporta as predições (GET /api/benchmarks/{id}/predicoes), roda o harness oficial
               (Docker por instância) e devolve o relatório (POST /api/benchmarks/{id}/avaliacao): resolvido ou não e os
               testes FAIL_TO_PASS/PASS_TO_PASS um a um, guardados inteiros no resultado.
    braço puro o agente "puro:opencode" da rodada: um job do worker com o mesmo modelo, o mesmo sandbox, a mesma chave
               do painel pelo portão e o mesmo MCP ambiente, que só roda o Coder com o enunciado (prompt_puro), sem
               plano, gates, Revisor nem Fixer (graph.after_code). A comparação fica pareada por instância e o uso sai do
               mesmo leitor.

O resultado de cada combinação segue o do benchmark: a esteira acerta quando entregou e o harness resolveu; o patch que
ela barrou também é avaliado (barrada = estava certo). O braço puro não tem esteira: o patch que ele deixou é a entrega.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from fastapi import HTTPException
from pydantic import BaseModel, Field

from . import db

SCHEMA = """
CREATE TABLE IF NOT EXISTS swe_instancias (
  id text PRIMARY KEY,
  conjunto text NOT NULL,
  repo text NOT NULL,
  base_commit text NOT NULL,
  issue text NOT NULL,
  dificuldade text,
  versao text,
  criado timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS swe_instancias_conjunto ON swe_instancias (conjunto);
"""

# O que é resposta ou dica e nunca pode chegar ao agente.
PROIBIDOS = ("patch", "test_patch", "FAIL_TO_PASS", "PASS_TO_PASS", "hints_text", "environment_setup_commit")
# Dificuldade do SWE-bench Verified (tempo estimado por quem anotou) nos níveis do benchmark.
NIVEIS = {"<15 min fix": "fácil", "15 min - 1 hour": "média", "1-4 hours": "difícil", ">4 hours": "difícil"}
# Agente do braço sem a esteira (o modelo vai na coluna model). Não tem job: fica fora do aprendizado (condutancia).
PURO = "puro:opencode"
# A instrução do braço puro: o enunciado e o mínimo para o agente saber onde está, sem nada do processo da esteira. A nota
# do MCP ambiente entra pelo worker, como na esteira.
PROMPT_PURO = """Você está no repositório {repo}, no diretório atual. Resolva a issue abaixo mudando o código do repositório.
Não mude os testes existentes. Quando terminar, as mudanças devem estar nos arquivos (não precisa commitar).

<issue>
{issue}
</issue>"""


def prompt_puro(caso_id: str, issue: str) -> str:
    c = db.one("SELECT repo FROM swe_instancias WHERE id = %s", caso_id)
    return PROMPT_PURO.format(repo=(c or {}).get("repo") or caso_id, issue=issue)
ID = re.compile(r"^[A-Za-z0-9_.-]+__[A-Za-z0-9_.-]+-\d+$")
REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*$")
COMMIT = re.compile(r"^[0-9a-f]{40}$")


def init() -> None:
    db.script(SCHEMA)


# ------------------------------------------------------------------ o conjunto

class Instancia(BaseModel, extra="allow"):
    instance_id: str = Field(min_length=3, max_length=200)
    repo: str = Field(min_length=3, max_length=200)
    base_commit: str
    problem_statement: str = Field(min_length=1, max_length=200_000)
    difficulty: str | None = None
    version: str | None = None


class ImportarInput(BaseModel):
    conjunto: str = Field(min_length=1, max_length=80, pattern=r"^[a-z0-9-]+$")
    instancias: list[Instancia] = Field(min_length=1, max_length=600)


def validar(i: Instancia) -> None:
    extras = sorted(set(i.model_extra or {}) & set(PROIBIDOS))
    if extras:
        raise HTTPException(400, f"{i.instance_id}: {', '.join(extras)} é resposta ou dica do SWE-bench e não entra no VVBuilder")
    if not ID.match(i.instance_id) or not REPO.match(i.repo) or not COMMIT.match(i.base_commit):
        raise HTTPException(400, f"{i.instance_id}: id, repositório ou commit base fora do formato do SWE-bench")


def importar(body: ImportarInput) -> dict:
    for i in body.instancias:
        validar(i)
    with db.pool.connection() as c, c.cursor() as cur:
        cur.executemany("""INSERT INTO swe_instancias (id, conjunto, repo, base_commit, issue, dificuldade, versao) VALUES (%s, %s, %s, %s, %s, %s, %s)
                           ON CONFLICT (id) DO UPDATE SET conjunto = excluded.conjunto, repo = excluded.repo, base_commit = excluded.base_commit,
                           issue = excluded.issue, dificuldade = excluded.dificuldade, versao = excluded.versao""",
                        [(i.instance_id, body.conjunto, i.repo, i.base_commit, i.problem_statement, i.difficulty, i.version) for i in body.instancias])
    db.log("benchmark", f"SWE-bench: {len(body.instancias)} instância(s) no conjunto {body.conjunto}, versão {versao(body.conjunto)}")
    return {"conjunto": body.conjunto, "instancias": len(body.instancias), "versao": versao(body.conjunto)}


def _linhas(conjunto: str) -> list[dict]:
    return db.q("SELECT id, repo, base_commit, issue, dificuldade FROM swe_instancias WHERE conjunto = %s ORDER BY id", conjunto)


def casos(conjunto: str) -> list[str]:
    return [r["id"] for r in _linhas(conjunto)]


def versao(conjunto: str) -> str:
    """A versão do conjunto (como a do benchmark local): só se comparam rodadas do mesmo conjunto."""
    data = [[r["id"], r["repo"], r["base_commit"], r["issue"]] for r in _linhas(conjunto)]
    return "swe-" + hashlib.sha256(json.dumps(data, ensure_ascii=False).encode()).hexdigest()[:8]


def _tabela() -> bool:
    return bool((db.one("SELECT to_regclass('swe_instancias') IS NOT NULL AS ok") or {}).get("ok"))


def caso(caso_id: str) -> dict | None:
    """A instância no formato de um caso do benchmark (titulo, issue, nivel, categoria), ou None."""
    if not ID.match(caso_id or "") or not _tabela():
        return None
    r = db.one("SELECT id, conjunto, repo, base_commit, issue, dificuldade FROM swe_instancias WHERE id = %s", caso_id)
    return como_caso(r) if r else None


def como_caso(r: dict) -> dict:
    primeira = next((x.strip() for x in r["issue"].splitlines() if x.strip()), r["id"])
    return {"id": r["id"], "swe": True, "conjunto": r.get("conjunto"), "repo": r["repo"], "base_commit": r["base_commit"],
            "titulo": f"{r['id']}: {primeira}"[:160], "issue": r["issue"], "dificuldade": r.get("dificuldade"),
            "nivel": NIVEIS.get(r.get("dificuldade") or "", "média"), "categoria": r["repo"]}


def seed(c: dict) -> dict:
    """O worker busca o commit base no GitHub (worker passo_repo / swe.py), um repositório local por commit."""
    return {"hash": c["base_commit"][:12], "git": f"https://github.com/{c['repo']}.git", "commit": c["base_commit"]}


def oracle_payload(c: dict) -> dict:
    """O passo oracle de uma instância não testa nada: devolve o diff do job contra o commit base (a predição)."""
    return {"tipo": "predicao", "base": c["base_commit"]}


# ------------------------------------------------------------------ predições e nota do harness

def predicoes(run_id: int, agent: str | None = None, model: str | None = None) -> list[dict]:
    """As predições da rodada no formato do harness (uma por linha do JSONL), com o patch inteiro. model_name_or_path
    identifica a combinação (braço e modelo), e o harness grava um relatório por nome."""
    rows = db.q("""SELECT caso, agent, model, rep, oracle FROM bench_results WHERE run_id = %s AND status IN ('avaliacao', 'done')
                   AND oracle ? 'patch' ORDER BY caso, agent, model, rep""", run_id)
    out = []
    for r in rows:
        if (agent and r["agent"] != agent) or (model is not None and r["model"] != model):
            continue
        out.append({"instance_id": r["caso"], "model_name_or_path": nome_do_braco(run_id, r["agent"], r["model"], r["rep"]),
                    "model_patch": r["oracle"]["patch"]})
    return out


def nome_do_braco(run_id: int, agent: str, model: str, rep: int) -> str:
    base = f"vvb{run_id}__{agent}__{model or 'padrao'}__r{rep}"
    return re.sub(r"[^A-Za-z0-9_.-]", "-", base)


class Avaliado(BaseModel):
    instance_id: str
    model_name_or_path: str
    resolved: bool
    # O relatório do harness por instância (report.json), inteiro: FAIL_TO_PASS e PASS_TO_PASS com sucesso e falha.
    tests_status: dict[str, Any] | None = None
    patch_applied: bool | None = None
    erro: str | None = Field(default=None, max_length=20_000)
    log: str | None = Field(default=None, max_length=2_000_000)


class AvaliacaoInput(BaseModel):
    harness: str = Field(default="swebench", max_length=120)  # versão do harness que deu a nota
    avaliados: list[Avaliado] = Field(min_length=1, max_length=5000)


def resultado(delivered: bool, resolvido: bool, puro: bool) -> str:
    if puro:  # sem esteira, o patch é a entrega
        return "acertou" if resolvido else "nao_corrigiu"
    if delivered:
        return "acertou" if resolvido else "entrega_errada"
    return "barrada" if resolvido else "nao_corrigiu"


def aplicar_avaliacao(run_id: int, body: AvaliacaoInput, job_metrics, finish) -> dict:
    """A nota do harness volta para cada combinação: o relatório inteiro no oracle e o resultado final."""
    rows = db.q("SELECT id, caso, agent, model, rep, job_id, status, oracle, metrics FROM bench_results WHERE run_id = %s", run_id)
    por_nome = {(r["caso"], nome_do_braco(run_id, r["agent"], r["model"], r["rep"])): r for r in rows}
    feitos, fora = 0, []
    for a in body.avaliados:
        r = por_nome.get((a.instance_id, a.model_name_or_path))
        if r is None or r["status"] not in ("avaliacao", "done"):
            fora.append(f"{a.instance_id}/{a.model_name_or_path}")
            continue
        oracle = {**(r["oracle"] or {}), "ok": a.resolved, "resolvido": a.resolved, "harness": body.harness,
                  "tests_status": a.tests_status, "patch_applied": a.patch_applied, "erro": a.erro, "log_harness": a.log,
                  "pass": _conta(a.tests_status, "success"), "fail": _conta(a.tests_status, "failure")}
        puro = r["agent"] == PURO
        delivered = bool(job_metrics(r["job_id"])["delivered"]) if r["job_id"] else False
        finish(r, resultado(delivered, a.resolved, puro), oracle)
        feitos += 1
    return {"avaliados": feitos, "fora": fora[:50]}


def _conta(status: dict | None, chave: str) -> int:
    return sum(len((v or {}).get(chave) or []) for v in (status or {}).values() if isinstance(v, dict))


# ------------------------------------------------------------------ o export para o aprendiz e o relatório

def exportar(run_id: int) -> list[dict]:
    """Uma linha por instância e braço, para o relatório (scripts/swebench/relatorio.py), o sintetico_real e a forja:
    as tags (modelo, com ou sem esteira, repositório, dificuldade), o resultado, o uso e o diff inteiro."""
    run = db.one("SELECT id, conjunto, config FROM bench_runs WHERE id = %s", run_id)
    if run is None:
        raise HTTPException(404)
    rows = db.q("""SELECT r.caso, r.agent, r.model, r.rep, r.job_id, r.status, r.outcome, r.oracle, r.metrics, s.repo, s.dificuldade,
                          j.result->'rotas' AS rotas, j.result->'triagem' AS triagem, j.current_step, j.status AS job_status
                   FROM bench_results r LEFT JOIN swe_instancias s ON s.id = r.caso LEFT JOIN jobs j ON j.id = r.job_id
                   WHERE r.run_id = %s ORDER BY r.caso, r.agent, r.model, r.rep""", run_id)
    jobs = [r["job_id"] for r in rows if r["job_id"]]
    passos: dict[int, list[dict]] = {}
    for a in (db.q("""SELECT job_id, step, agent, model, turns, input_tokens, output_tokens, cache_read_tokens, data->'events' AS events
                      FROM agent_runs WHERE job_id = ANY(%s) ORDER BY id""", jobs) if jobs else []):
        passos.setdefault(a["job_id"], []).append({k: a[k] for k in ("step", "agent", "model", "turns", "input_tokens", "output_tokens",
                                                                    "cache_read_tokens", "events")})
    mcps: dict[int, list[dict]] = {}
    for t in (db.q("""SELECT job_id, key, result->'mcps_medidos' AS m FROM tasks WHERE job_id = ANY(%s)
                      AND jsonb_typeof(result->'mcps_medidos') = 'array' ORDER BY id""", jobs) if jobs else []):
        mcps.setdefault(t["job_id"], []).extend({**x, "passo": t["key"]} for x in t["m"] if isinstance(x, dict))
    out = []
    for r in rows:
        o, m = r["oracle"] or {}, r["metrics"] or {}
        esteira = r["agent"] != PURO
        out.append({"rodada": run_id, "conjunto": run["conjunto"], "instancia": r["caso"], "rep": r["rep"],
                    "tags": {"modelo": r["model"] or None, "agente": r["agent"], "esteira": esteira, "repo": r["repo"],
                             "dificuldade": r["dificuldade"], "fonte": "benchmark-swe"},
                    "job": r["job_id"], "status": r["status"], "resultado": r["outcome"],
                    "entregou": bool(m.get("delivered")), "resolvido": o.get("resolvido"),
                    "onde_parou": r["job_status"],
                    "rodadas": m.get("fixes"), "triagem": r["triagem"], "rotas": r["rotas"],
                    "uso": {k: m.get(k) for k in ("tokens_in", "tokens_out", "cache_read", "cache_creation", "turns", "runs",
                                                  "agent_s", "wall_s", "machine_s", "cost_usd", "cost_estimated")},
                    "tests_status": o.get("tests_status"), "patch": o.get("patch"),
                    # A trajetória de cada passo (as ferramentas, para os desperdícios) e as medidas dos MCPs.
                    "passos": passos.get(r["job_id"], []),
                    "mcps": mcps.get(r["job_id"], [])})
    return out
