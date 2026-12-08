"""Memória da esteira por repositório: o que um job ensina vai para o prompt dos próximos.

Cada repositório junta entradas em repo_memory, de seis tipos:

  - convencao  escrita por uma pessoa no painel (ou pela API): "aqui a data é sempre em UTC", "rota nova passa pelo Acesso";
  - recusa     a nota de quem recusou um job na revisão humana;
  - gate       o gate que falhou na primeira rodada, com quantos jobs e o trecho da última falha;
  - correcao   o resumo da correção que fez esse gate passar depois (o que funcionou);
  - revisor    o achado bloqueante ou importante do Revisor, contado quando volta em outro job;
  - ambiente   um fato do ambiente que o agente descobriu falhando (worker/fatos.py): "`pytest` falha aqui; use
               `python3 -m pytest`", "conexões a tal host falham no sandbox". Entra no prompt depois de 3 jobs confirmarem
               e é encerrado sozinho quando um job o contradiz (a forma que falhava funcionou, o host respondeu), como as
               micro-skills do TokenEconomizer (Microsoft Research).

O Planner, o Coder, o Fixer e o Revisor recebem as entradas no fim do prompt (block()): convenções sempre; recusas dos
últimos 90 dias; fatos do ambiente confirmados; falhas de gate e achados que se repetiram (em dois jobs ou mais), com a
correção que funcionou. A falha de gate que passa de primeira em 3 jobs seguidos da mesma área sai sozinha. O
bloco tem teto de tamanho e passa pela mesma limpeza das issues (redact.py): sem CPF, e-mail, telefone nem credencial.

Além disso, o Planner (ou o Coder, sem o passo de plano) recebe os jobs encerrados deste repositório mais parecidos com
a issue nova (similar_block()): o que cada um mudou, como terminou e o que travou. A semelhança junta duas buscas: a de
texto do Postgres (palavras em comum, em português) e a de sentido (embedding local, embedding.py, no pgvector), por
Reciprocal Rank Fusion. Vale o caso que aconteceu uma vez só, que as entradas acima, contadas por repetição, deixam de fora.

Uma entrada não se apaga quando deixa de valer: ela é encerrada (valid_to, quem encerrou) ou, se é uma convenção que
mudou, substituída pela nova (superseded_by), e o painel mostra o histórico. Só a vigente vai para o prompt; a falha de
gate ou o achado que voltam depois de encerrados reabrem a entrada, contando de novo do zero.

Falhas de gate e achados do Revisor guardam os arquivos que citam (paths). Quando o job já diz onde mexe (os caminhos da
issue, do plano, do diff), essas entradas só entram se forem da mesma área (as duas primeiras pastas); as sem arquivo e
as convenções e recusas entram sempre. O bloco corta por entrada inteira, não no meio do texto.
"""

from __future__ import annotations

import hashlib
import os
import re

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import db, embedding, redact

router = APIRouter()

SCHEMA = """
CREATE TABLE IF NOT EXISTS repo_memory (
  id serial PRIMARY KEY,
  repo text NOT NULL,
  kind text NOT NULL,
  key text NOT NULL,
  text text NOT NULL,
  count int NOT NULL DEFAULT 1,
  jobs int[] NOT NULL DEFAULT '{}',
  author text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (repo, kind, key)
);
ALTER TABLE repo_memory ADD COLUMN IF NOT EXISTS valid_to timestamptz;
ALTER TABLE repo_memory ADD COLUMN IF NOT EXISTS ended_by text;
ALTER TABLE repo_memory ADD COLUMN IF NOT EXISTS superseded_by int REFERENCES repo_memory(id) ON DELETE SET NULL;
ALTER TABLE repo_memory ADD COLUMN IF NOT EXISTS paths text[] NOT NULL DEFAULT '{}';
-- Jobs seguidos em que o gate da entrada passou de primeira (gates_passed_first); volta a 0 quando ele falha de novo.
ALTER TABLE repo_memory ADD COLUMN IF NOT EXISTS limpos int NOT NULL DEFAULT 0;
"""

KINDS = ("convencao", "recusa", "gate", "correcao", "revisor", "ambiente")
# Jobs que confirmam um fato do ambiente antes de ele ir ao prompt, e jobs seguidos com o gate passando de primeira
# antes de a falha dele sair do prompt.
FATO_JOBS = 3
LIMPOS_MAX = 3
BLOCK_MAX = 4000
RECENT_DAYS = 90
TEXT_MAX = 600
PATHS_MAX = 20


def init() -> None:
    db.script(SCHEMA)
    db.script(SIMILAR_INDEX)
    _vector_init()


def _clean(text: str, limit: int = TEXT_MAX) -> str:
    text = redact.text(" ".join(str(text or "").split()))
    return text if len(text) <= limit else text[: limit - 1] + "…"


def remember(repo: str, kind: str, key: str, text: str, job_id: int | None = None, author: str | None = None,
             paths: list[str] | None = None) -> None:
    """Grava a entrada ou, se já existe (mesmo repositório, tipo e chave), conta mais um job, troca o texto pelo novo e
    junta os arquivos. O mesmo job não conta duas vezes. A entrada encerrada que volta reabre e conta do zero. Os
    repositórios do benchmark não têm memória: cada rodada começa do mesmo ponto."""
    if _bench(repo):
        return
    jobs = [job_id] if job_id else []
    paths = sorted({p for p in (paths or []) if p})[:PATHS_MAX]
    db.q("""INSERT INTO repo_memory (repo, kind, key, text, jobs, author, paths) VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (repo, kind, key) DO UPDATE SET text = EXCLUDED.text, updated_at = now(),
              count = CASE WHEN repo_memory.valid_to IS NOT NULL THEN 1
                           ELSE repo_memory.count + CASE WHEN EXCLUDED.jobs <@ repo_memory.jobs AND cardinality(EXCLUDED.jobs) > 0 THEN 0 ELSE 1 END END,
              jobs = CASE WHEN repo_memory.valid_to IS NOT NULL THEN EXCLUDED.jobs
                          ELSE (SELECT coalesce(array_agg(DISTINCT j), '{}') FROM unnest(repo_memory.jobs || EXCLUDED.jobs) j) END,
              paths = (SELECT coalesce(array_agg(DISTINCT p), '{}') FROM (SELECT p FROM unnest(repo_memory.paths || EXCLUDED.paths) p LIMIT %s) x),
              valid_to = NULL, ended_by = NULL, superseded_by = NULL, limpos = 0""",
         repo, kind, key[:200], _clean(text), jobs, author, paths, PATHS_MAX)


def _bench(repo: str) -> bool:
    return bool(db.one("SELECT 1 FROM repos WHERE name = %s AND kind = 'bench'", repo))


def _excerpt(output: str) -> str:
    """O trecho da falha que diz alguma coisa: as linhas com erro/falha/assert, senão o fim."""
    lines = [l.strip() for l in str(output or "").splitlines() if l.strip()]
    hits = [l for l in lines if re.search(r"(?i)(error|erro|fail|falh|assert|expected|esperava|not ok)", l)]
    return " | ".join((hits or lines)[-4:])


# ------------------------------------------------------------------ o que cada passo ensina (chamado pelo graph.py)

def gates_failed_first(repo: str, job_id: int, gates: dict) -> None:
    for name, g in (gates.get("gates") or {}).items():
        if not g.get("ok"):
            excerpt = _excerpt(g.get("output", ""))
            remember(repo, "gate", name, f"Última falha: {excerpt}", job_id, paths=paths_in(excerpt))


def fixed(repo: str, job_id: int, gate_names: list[str], summary: str) -> None:
    """Os gates que falharam e passaram depois da correção: o resumo do Fixer é o que funcionou."""
    for name in gate_names:
        remember(repo, "correcao", name, f"Job #{job_id}: {summary}", job_id)


def critique(repo: str, job_id: int, findings: list[dict]) -> None:
    for f in findings:
        if f.get("gravidade") not in ("bloqueante", "importante"):
            continue
        text = str(f.get("texto") or "")
        # O mesmo achado em outro job: mesmo arquivo (sem a linha, que muda) e o começo do texto, sem números.
        path = str(f.get("arquivo") or "").split(":")[0]
        key = hashlib.sha1(f"{path}|{re.sub(r'[0-9]+', '', text.lower())[:80]}".encode()).hexdigest()[:16]
        remember(repo, "revisor", key, f"[{f.get('gravidade')}] {f.get('arquivo') or '?'}: {text}", job_id, paths=[path] if path else None)


def gates_passed_first(repo: str, job_id: int, gates: dict, paths: list[str] | None = None) -> None:
    """Os gates que passaram de primeira: a falha registrada deles (da mesma área do job, ou sem arquivo) conta um job
    limpo, e com LIMPOS_MAX seguidos sai do prompt. O job que a registrou não conta."""
    ok = [name for name, g in (gates.get("gates") or {}).items() if g.get("ok")]
    if not ok or _bench(repo):
        return
    rows = db.q("""SELECT id, paths, limpos FROM repo_memory WHERE repo = %s AND kind = 'gate' AND valid_to IS NULL AND key = ANY(%s)
                   AND NOT (%s = ANY(jobs))""", repo, ok, job_id)
    for r in rows:
        if paths and r.get("paths") and not same_area(r["paths"], paths):
            continue
        if r["limpos"] + 1 >= LIMPOS_MAX:
            db.q("UPDATE repo_memory SET limpos = limpos + 1, valid_to = now(), ended_by = %s WHERE id = %s",
                 f"passou de primeira em {LIMPOS_MAX} jobs seguidos (até o job #{job_id})", r["id"])
        else:
            db.q("UPDATE repo_memory SET limpos = limpos + 1 WHERE id = %s", r["id"])


def ambiente(job_id: int, obs: dict) -> None:
    """O que uma execução mostrou do ambiente (worker/fatos.py): cada fato que ela confirma conta o job; o fato vigente que
    ela contradiz (a forma que falhava funcionou, o host respondeu) é encerrado."""
    job = db.one("SELECT repo FROM jobs WHERE id = %s", job_id)
    if not job or _bench(job["repo"]):
        return
    repo = job["repo"]
    for f in obs.get("confirma") or []:
        if isinstance(f, dict) and str(f.get("chave") or "").startswith(("forma:", "rede:")) and f.get("texto"):
            remember(repo, "ambiente", str(f["chave"]), str(f["texto"]), job_id)
    contra = [str(k) for k in obs.get("funcionou") or []] + [f"rede:{h}" for h in obs.get("hosts_ok") or []]
    if contra:
        db.q("""UPDATE repo_memory SET valid_to = now(), ended_by = %s WHERE repo = %s AND kind = 'ambiente' AND valid_to IS NULL
                AND key = ANY(%s)""", f"contradito pelo job #{job_id}", repo, contra)


def rejected(repo: str, job_id: int, title: str, note: str | None, by: str | None) -> None:
    if note and note.strip():
        remember(repo, "recusa", str(job_id), f"Job #{job_id} \"{title}\" recusado por {by or '?'}: {note}", job_id)


# ------------------------------------------------------------------ a área do job

# Um caminho de arquivo no texto: pelo menos uma pasta e um nome (src/frete/prazo.ts, tests/), sem ser parte de uma URL.
_PATH = re.compile(r"(?<![\w/.:@-])(?:[\w@.-]+/)+[\w@.-]*")


def paths_in(text: str | None) -> list[str]:
    found = []
    for m in _PATH.finditer(str(text or "")):
        p = m.group(0).strip("./")
        if p and "/" in p and not p.startswith(("http", "www.")) and p not in found:
            found.append(p)
    return found[:PATHS_MAX]


def area(path: str) -> tuple[str, ...]:
    """As duas primeiras pastas do caminho (src/frete/prazo.ts → src, frete); arquivo na raiz → ()."""
    parts = [p for p in path.strip("/").split("/") if p]
    if parts and "." in parts[-1]:
        parts = parts[:-1]
    return tuple(parts[:2])


def same_area(a: list[str], b: list[str]) -> bool:
    """Algum caminho de a e algum de b na mesma área: uma área é o começo da outra (src, frete e src contam)."""
    areas = {area(p) for p in b}
    return any(x[: len(y)] == y or y[: len(x)] == x for x in (area(p) for p in a) for y in areas)


def job_paths(job: dict) -> list[str]:
    """Onde o job mexe, pelo que já se sabe dele: os arquivos do diff (evidências e diffstat), os do plano e os da issue."""
    result = (db.one("SELECT result FROM jobs WHERE id = %s", job["id"]) or {}).get("result") or {} if job.get("id") else {}
    found = list((result.get("evidence") or {}).get("files") or [])
    stat = str((result.get("code") or {}).get("diffstat") or "")
    found += [l.split("|")[0].strip() for l in stat.splitlines() if "|" in l]
    found += paths_in(result.get("plan")) + paths_in(job.get("issue"))
    return list(dict.fromkeys(p for p in found if p))


# ------------------------------------------------------------------ o que vai para o prompt

def entries(repo: str) -> list[dict]:
    """Todas, as vigentes primeiro; as encerradas e substituídas ficam para o histórico do painel."""
    return db.q("""SELECT id, kind, key, text, count, jobs, author, paths, created_at, updated_at, valid_to, ended_by, superseded_by
                   FROM repo_memory WHERE repo = %s ORDER BY valid_to IS NOT NULL, kind, coalesce(valid_to, updated_at) DESC""", repo)


def block(repo: str | None, paths: list[str] | None = None, fatos: bool = True) -> str:
    """A seção "O que a esteira aprendeu neste repositório" para o prompt, ou "" sem nada que valha. Com paths (onde o
    job mexe), as falhas de gate e os achados com arquivo de outra área ficam de fora. fatos=False (o mecanismo
    desligado, mecanismos.py) deixa de fora os fatos do ambiente."""
    if not repo or _bench(repo):
        return ""
    rows = db.q(f"""SELECT kind, key, text, count, paths FROM repo_memory WHERE repo = %s AND valid_to IS NULL AND (
                      kind = 'convencao'
                      OR (kind = 'recusa' AND updated_at > now() - interval '{RECENT_DAYS} days')
                      OR (kind IN ('gate', 'revisor') AND count >= 2 AND updated_at > now() - interval '{RECENT_DAYS} days')
                      OR (kind = 'ambiente' AND count >= {FATO_JOBS} AND %s)
                      OR kind = 'correcao')
                    ORDER BY CASE kind WHEN 'convencao' THEN 0 WHEN 'ambiente' THEN 1 WHEN 'recusa' THEN 2 WHEN 'gate' THEN 3 WHEN 'revisor' THEN 4 ELSE 5 END,
                             count DESC, updated_at DESC""", repo, fatos)
    fixes = {r["key"]: r["text"] for r in rows if r["kind"] == "correcao"}
    parts: dict[str, list[str]] = {"convencao": [], "ambiente": [], "recusa": [], "gate": [], "revisor": []}
    # Da mesma área primeiro; as sem arquivo depois (a ordenação estável mantém a contagem dentro de cada grupo).
    rows = sorted(rows, key=lambda r: 0 if paths and r.get("paths") and same_area(r["paths"], paths) else 1)
    for r in rows:
        if r["kind"] in ("gate", "revisor") and paths and r.get("paths") and not same_area(r["paths"], paths):
            continue
        if r["kind"] == "gate":
            line = f"- {r['key']} falhou de primeira em {r['count']} jobs. {r['text']}"
            if r["key"] in fixes:
                line += f" O que resolveu: {fixes[r['key']]}"
            parts["gate"].append(line)
        elif r["kind"] in parts:
            parts[r["kind"]].append(f"- {r['text']}" + (f" (em {r['count']} jobs)" if r["kind"] == "revisor" else ""))
    titles = {"convencao": "Convenções deste repositório (escritas pela equipe)",
              "ambiente": "Fatos do ambiente (comandos que falharam aqui em jobs anteriores, e o que funcionou)", "recusa": "Mudanças recusadas na revisão humana, e por quê",
              "gate": "Gates que costumam falhar de primeira aqui", "revisor": "O que o Revisor já apontou mais de uma vez"}
    if not any(parts.values()):
        return ""
    # Entrada inteira ou nada: as que não cabem no teto viram uma contagem no fim, na ordem de importância das seções.
    out = "## O que a esteira aprendeu neste repositório\n\nDe jobs anteriores. Leve em conta; o pedido da issue vale mais."
    left = 0
    for k, lines in parts.items():
        if not lines:
            continue
        head = f"\n\n### {titles[k]}"
        for line in lines:
            add = (head if head else "") + "\n" + line
            if len(out) + len(add) > BLOCK_MAX - 60:
                left += 1
                continue
            out += add
            head = ""
    return out + (f"\n\n(Mais {left} entrada(s) ficaram fora pelo limite de tamanho.)" if left else "")


# ------------------------------------------------------------------ jobs parecidos

# O texto de busca de um job: o título pesa mais que a issue. A mesma expressão no índice e na consulta.
_JOB_VECTOR = "(setweight(to_tsvector('portuguese', title), 'A') || setweight(to_tsvector('portuguese', issue), 'B'))"
SIMILAR_INDEX = f"CREATE INDEX IF NOT EXISTS jobs_busca ON jobs USING gin ({_JOB_VECTOR});"
SIMILAR_MAX = 3
# Palavras (já reduzidas ao radical) que o job antigo precisa ter em comum com o novo para contar como parecido.
SIMILAR_MIN_TERMS = 3
SIMILAR_BLOCK_MAX = 2500
SIMILAR_QUERY_MAX = 4000
# Como cada job terminou, no texto do prompt. Os outros status (rodando, falha do worker, cancelado) não ensinam nada.
OUTCOMES = {"delivered": "entregue", "awaiting_production": "entregue", "released": "entregue", "release_failed": "entregue",
            "release_rejected": "entregue", "gates_failed": "parou nos gates", "rejected": "recusado na revisão humana"}


# Os filtros de candidato, iguais nas duas buscas: mesmo repositório, encerrado, sem deploy nem benchmark.
_CANDIDATE = """j.repo = %s AND j.id <> %s AND j.status = ANY(%s) AND j.agent <> 'deploy'
                AND coalesce(j.ticket->>'kind', '') <> 'benchmark'"""
# Quantos candidatos cada busca traz para a fusão, e a semelhança de sentido (cosseno, 0 a 1) mínima para contar. Calibrado
# no modelo padrão: pedidos do mesmo assunto deram de 0,53 a 0,72 e os sem relação, 0,17 ou menos.
SIMILAR_CANDIDATES = 10
SIMILAR_MIN_SENSE = 0.45
# Reciprocal Rank Fusion: a posição em cada busca vale 1 / (RRF_K + posição).
RRF_K = 60
_vector_ok: bool | None = None


def _vector_init() -> None:
    """pgvector para os embeddings dos jobs. Sem a extensão (imagem do Postgres sem pgvector), a busca fica só no texto."""
    global _vector_ok
    try:
        db.script("""CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE IF NOT EXISTS job_embeddings (
  job_id int PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
  model text NOT NULL,
  embedding vector NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);""")
        _vector_ok = True
    except Exception as e:
        _vector_ok = False
        db.log("memory", f"pgvector indisponível, jobs parecidos só pela busca de texto: {e}", "warn")


def _job_text(job: dict) -> str:
    return f"{job.get('title') or ''}\n{job.get('issue') or ''}"


def _by_text(job: dict) -> list[dict]:
    return db.q(f"""WITH t AS (SELECT array(SELECT lexeme FROM unnest(to_tsvector('portuguese', %s))) AS terms),
                      q AS (SELECT terms, to_tsquery('simple', array_to_string(array(SELECT quote_literal(x) FROM unnest(terms) x), ' | ')) AS query
                            FROM t WHERE cardinality(terms) > 0)
                    SELECT j.id, (SELECT count(*) FROM unnest({_JOB_VECTOR}) v WHERE v.lexeme = ANY(q.terms)) AS terms
                    FROM jobs j CROSS JOIN q
                    WHERE {_CANDIDATE} AND {_JOB_VECTOR} @@ q.query
                      AND (SELECT count(*) FROM unnest({_JOB_VECTOR}) v WHERE v.lexeme = ANY(q.terms)) >= %s
                    ORDER BY ts_rank({_JOB_VECTOR}, q.query) DESC, j.id DESC LIMIT %s""",
                _job_text(job)[:SIMILAR_QUERY_MAX], job["repo"], job.get("id") or 0, list(OUTCOMES), SIMILAR_MIN_TERMS, SIMILAR_CANDIDATES)


def _embedded(job: dict) -> str | None:
    """O vetor deste job (gravado, para quando ele terminar) e o dos encerrados do repositório que ainda não têm, no
    máximo SIMILAR_CANDIDATES * 5 por vez: o repositório antigo ganha os vetores aos poucos, sem um passo de migração."""
    if not _vector_ok:
        return None
    model = embedding.MODEL
    missing = db.q(f"""SELECT j.id, j.title, j.issue FROM jobs j LEFT JOIN job_embeddings e ON e.job_id = j.id AND e.model = %s
                       WHERE e.job_id IS NULL AND {_CANDIDATE} ORDER BY j.id DESC LIMIT %s""",
                   model, job["repo"], job.get("id") or 0, list(OUTCOMES), SIMILAR_CANDIDATES * 5)
    todo = ([job] if job.get("id") else []) + missing
    vectors = embedding.embed([_job_text(j) for j in todo] if todo else [_job_text(job)])
    if vectors is None:
        return None
    for j, v in zip(todo, vectors):
        db.q("""INSERT INTO job_embeddings (job_id, model, embedding) VALUES (%s, %s, %s::vector)
                ON CONFLICT (job_id) DO UPDATE SET model = EXCLUDED.model, embedding = EXCLUDED.embedding, created_at = now()""",
             j["id"], model, embedding.literal(v))
    return embedding.literal(vectors[0])


def _by_sense(job: dict) -> list[dict]:
    vector = _embedded(job)
    if vector is None:
        return []
    return db.q(f"""SELECT j.id, round((1 - (e.embedding <=> %s::vector))::numeric, 3)::float AS sense
                    FROM jobs j JOIN job_embeddings e ON e.job_id = j.id AND e.model = %s
                    WHERE {_CANDIDATE} AND 1 - (e.embedding <=> %s::vector) >= %s
                    ORDER BY e.embedding <=> %s::vector LIMIT %s""",
                vector, embedding.MODEL, job["repo"], job.get("id") or 0, list(OUTCOMES), vector, SIMILAR_MIN_SENSE, vector, SIMILAR_CANDIDATES)


def fuse(*rankings: list[dict]) -> list[int]:
    """Reciprocal Rank Fusion: o job que aparece bem nas duas buscas sobe; empate, o mais novo."""
    score: dict[int, float] = {}
    for ranking in rankings:
        for pos, r in enumerate(ranking, 1):
            score[r["id"]] = score.get(r["id"], 0) + 1 / (RRF_K + pos)
    return sorted(score, key=lambda i: (-score[i], -i))


def similar(job: dict) -> list[dict]:
    """Os jobs encerrados do mesmo repositório mais parecidos com o título e a issue deste: pela busca de texto do
    Postgres (palavras em comum) e pelo sentido (embedding local no pgvector), juntas por Reciprocal Rank Fusion. Sem
    pgvector ou sem o modelo, só a de texto. Fora: o próprio job, os do benchmark e os jobs de deploy."""
    if not job.get("repo") or _bench(job["repo"]):
        return []
    text_rank = _by_text(job)
    try:
        sense_rank = _by_sense(job)
    except Exception as e:
        sense_rank = []
        db.log("memory", f"job #{job.get('id')}: busca por sentido falhou, fica a de texto: {e}", "warn")
    ids = fuse(text_rank, sense_rank)[:SIMILAR_MAX]
    if not ids:
        return []
    terms = {r["id"]: r["terms"] for r in text_rank}
    sense = {r["id"]: r["sense"] for r in sense_rank}
    rows = {r["id"]: r for r in db.q("""SELECT j.id, j.title, j.status, j.result, m.text AS recusa FROM jobs j
                                        LEFT JOIN repo_memory m ON m.repo = j.repo AND m.kind = 'recusa' AND m.key = j.id::text
                                        WHERE j.id = ANY(%s)""", ids)}
    return [{**rows[i], "terms": terms.get(i), "sense": sense.get(i)} for i in ids if i in rows]


def _first_failures(result: dict) -> list[str]:
    history = result.get("gate_history") or []
    return [k for k, ok in ((history[0].get("gates") or {}) if history else {}).items() if not ok]


def similar_line(row: dict) -> str:
    """Um job parecido no prompt: como terminou, o que mudou, o que travou."""
    r = row.get("result") or {}
    outcome = OUTCOMES.get(row["status"], row["status"])
    pr = (r.get("delivery") or {}).get("pr_url")
    parts = [f"- Job #{row['id']} \"{_clean(row['title'], 160)}\": {outcome}" + (f" ({pr})" if pr else "") + "."]
    files = (r.get("evidence") or {}).get("files") or []
    if files:
        parts.append("Arquivos: " + ", ".join(files[:8]) + (f" e mais {len(files) - 8}" if len(files) > 8 else "") + ".")
    summary = (r.get("code") or {}).get("summary")
    if summary:
        parts.append(_sentence(f"O que o Coder fez: {_clean(summary, 400)}"))
    first = _first_failures(r)
    if row["status"] == "gates_failed":
        last = [k for k, g in ((r.get("gates") or {}).get("gates") or {}).items() if not g.get("ok")]
        parts.append(f"Os gates {', '.join(last) or '?'} não passaram nem depois das correções.")
    elif first:
        parts.append(f"Falharam de primeira: {', '.join(first)} (passaram depois da correção).")
    if row.get("recusa"):
        # A entrada da recusa (rejected()) é "Job #N "título" recusado por quem: nota": aqui basta quem e a nota.
        parts.append(_sentence("Recusa de " + _clean(row["recusa"].partition(" recusado por ")[2] or row["recusa"], 300)))
    return " ".join(parts)


def _sentence(text: str) -> str:
    return text if text.endswith((".", "!", "?", "…")) else text + "."


def similar_block(job: dict) -> tuple[str, list[int]]:
    """A seção "Jobs parecidos" para o prompt e os números dos jobs que entraram, ou ("", []) sem nenhum."""
    rows = similar(job)
    if not rows:
        return "", []
    out = ("## Jobs parecidos já feitos neste repositório\n\nA issue destes jobs encerrados tem palavras em comum com esta. "
           "Use como pista do que tocar e do que costuma travar; não é para repetir a mudança.\n\n" + "\n".join(similar_line(r) for r in rows))
    return (out if len(out) <= SIMILAR_BLOCK_MAX else out[: SIMILAR_BLOCK_MAX - 1] + "…"), [r["id"] for r in rows]


# ------------------------------------------------------------------ painel

class Note(BaseModel):
    text: str = Field(min_length=3, max_length=TEXT_MAX)
    by: str = Field(default="painel", max_length=80)


@router.get("/api/jobs/{job_id}/similar")
def list_similar(job_id: int):
    job = db.one("SELECT id, title, issue, repo FROM jobs WHERE id = %s", job_id)
    if job is None:
        raise HTTPException(404)
    text, _ = similar_block(job)
    return {"jobs": [{k: r[k] for k in ("id", "title", "status", "terms", "sense")} for r in similar(job)], "prompt": text,
            "busca": "texto e sentido" if _vector_ok and embedding.enabled() else "texto"}


@router.get("/api/repos/{name}/memory")
def list_memory(name: str):
    return {"entries": entries(name), "prompt": block(name)}


@router.post("/api/repos/{name}/memory", status_code=201)
def add_convention(name: str, body: Note):
    if db.one("SELECT 1 FROM repos WHERE name = %s", name) is None:
        raise HTTPException(404, f"Repositório {name} não está cadastrado.")
    key = hashlib.sha1(body.text.strip().lower().encode()).hexdigest()[:16]
    remember(name, "convencao", key, body.text, None, body.by)
    db.log("memory", f"{name}: convenção registrada por {body.by}")
    return {"ok": True}


@router.delete("/api/memory/{entry_id}")
def forget(entry_id: int, by: str = "painel", definitivo: bool = False):
    """Encerra a entrada: sai do prompt e fica no histórico. definitivo=true apaga de vez (texto escrito errado)."""
    if definitivo:
        row = db.one("DELETE FROM repo_memory WHERE id = %s RETURNING repo, kind", entry_id)
    else:
        row = db.one("""UPDATE repo_memory SET valid_to = now(), ended_by = %s WHERE id = %s AND valid_to IS NULL
                        RETURNING repo, kind""", by[:80], entry_id)
    if row is None:
        raise HTTPException(404, "Entrada não encontrada ou já encerrada.")
    db.log("memory", f"{row['repo']}: entrada {entry_id} ({row['kind']}) {'apagada' if definitivo else 'encerrada'} por {by}")
    return {"ok": True}


@router.put("/api/memory/{entry_id}")
def supersede(entry_id: int, body: Note):
    """A convenção mudou: grava a nova e encerra a antiga apontando para ela, no mesmo passo."""
    old = db.one("SELECT repo, kind FROM repo_memory WHERE id = %s AND valid_to IS NULL", entry_id)
    if old is None:
        raise HTTPException(404, "Entrada não encontrada ou já encerrada.")
    if old["kind"] != "convencao":
        raise HTTPException(409, "Só convenção se substitui; as outras entradas se encerram.")
    key = hashlib.sha1(body.text.strip().lower().encode()).hexdigest()[:16]
    remember(old["repo"], "convencao", key, body.text, None, body.by)
    new = db.one("SELECT id FROM repo_memory WHERE repo = %s AND kind = 'convencao' AND key = %s", old["repo"], key)
    if new is None or new["id"] == entry_id:
        raise HTTPException(409, "O texto novo é igual ao atual.")
    db.q("UPDATE repo_memory SET valid_to = now(), ended_by = %s, superseded_by = %s WHERE id = %s", body.by, new["id"], entry_id)
    db.log("memory", f"{old['repo']}: convenção {entry_id} substituída pela {new['id']} por {body.by}")
    return {"ok": True, "id": new["id"]}
