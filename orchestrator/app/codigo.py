"""O índice do código para o MCP codigo (worker/vvbuilder_worker/codigo_mcp.py): a busca por sentido e por palavra nos
trechos de um commit do repositório.

O worker corta o commit em trechos (worker/vvbuilder_worker/codigo.py: cada função, classe ou método pelo tree-sitter, e
o resto em janelas) e manda só o que o orquestrador ainda não tem. A chave de um trecho é o blob do arquivo: um commit
novo reaproveita tudo o que não mudou, e só os arquivos mexidos são cortados e passam pelo embedding. O vetor é o do
embedding local da memória (embedding.py, no pgvector); sem ele, a busca fica só no texto do Postgres. As duas buscas se
juntam por Reciprocal Rank Fusion, como os jobs parecidos (memory.py).

    code_commits  repo, commit e se o índice dele está pronto
    code_files    caminho e blob de cada arquivo do commit
    code_chunks   os trechos de cada blob: linhas, símbolo, texto, palavras e vetor

O mecanismo "codigo" (mecanismos.py) liga o MCP no passo; desligado, nada aqui é chamado. Ficam os ÚLTIMOS_COMMITS
índices de cada repositório; os blobs que nenhum deles usa saem.
"""

from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from . import db, embedding, extensoes

router = APIRouter()

ULTIMOS_COMMITS = 3
# Quantos candidatos cada busca traz para a fusão, e o teto de resultados por pedido.
CANDIDATOS = 30
N_MAX = 20
RRF_K = 60
TEXTO_MAX = 4000
TRECHO_RESPOSTA_LINHAS = 30
_COMMIT = re.compile(r"[0-9a-f]{7,64}")

SCHEMA = """
CREATE TABLE IF NOT EXISTS code_commits (
  repo text NOT NULL,
  commit text NOT NULL,
  status text NOT NULL DEFAULT 'indexando',
  arquivos int NOT NULL DEFAULT 0,
  created_at timestamptz NOT NULL DEFAULT now(),
  pronto_em timestamptz,
  PRIMARY KEY (repo, commit)
);
CREATE TABLE IF NOT EXISTS code_files (
  repo text NOT NULL,
  commit text NOT NULL,
  path text NOT NULL,
  blob text NOT NULL,
  PRIMARY KEY (repo, commit, path)
);
CREATE INDEX IF NOT EXISTS code_files_blob ON code_files (blob);
CREATE TABLE IF NOT EXISTS code_chunks (
  blob text NOT NULL,
  idx int NOT NULL,
  inicio int NOT NULL,
  fim int NOT NULL,
  simbolo text,
  texto text NOT NULL,
  tsv tsvector NOT NULL,
  PRIMARY KEY (blob, idx)
);
CREATE INDEX IF NOT EXISTS code_chunks_tsv ON code_chunks USING gin (tsv);
-- Blobs já cortados, também os sem trecho (arquivo vazio): para não pedir de novo.
CREATE TABLE IF NOT EXISTS code_blobs (
  blob text PRIMARY KEY,
  created_at timestamptz NOT NULL DEFAULT now()
);
"""

_vetor = False


def init() -> None:
    global _vetor
    db.script(SCHEMA)
    try:
        db.script("""CREATE EXTENSION IF NOT EXISTS vector;
ALTER TABLE code_chunks ADD COLUMN IF NOT EXISTS model text;
ALTER TABLE code_chunks ADD COLUMN IF NOT EXISTS embedding vector;""")
        _vetor = True
    except Exception as e:
        _vetor = False
        db.log("codigo", f"pgvector indisponível, a busca no código fica só no texto: {e}", "warn")


# ------------------------------------------------------------------ palavras

# Palavras que aparecem em toda pergunta e em todo trecho (português e inglês): só atrapalham o ranking.
VAZIAS = frozenset("""de do da dos das no na nos nas em um uma uns umas que se por para com como ao aos onde quando qual
quais sem mais ou os as é ser foi tem the of to in on at is are be by for with from and or an it this that as not""".split())


def palavras(texto: str) -> list[str]:
    """As palavras do texto para a busca: identificadores quebrados em camelCase, snake_case e kebab, em minúsculas e sem
    repetir (getUserName vira get, user, name e getusername)."""
    out: list[str] = []
    vistos: set[str] = set()
    for ident in re.findall(r"[A-Za-z_][A-Za-z0-9_]*|[0-9]{2,}", texto):
        partes = [p for p in re.split(r"_+|(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", ident) if p]
        for p in [ident, *partes] if len(partes) > 1 else [ident]:
            p = p.lower()
            if len(p) >= 2 and p not in vistos and p not in VAZIAS:
                vistos.add(p)
                out.append(p)
    return out


def _tsv_texto(caminho: str, simbolo: str | None, texto: str) -> tuple[str, str]:
    """As palavras do caminho e do símbolo (peso A na busca) e as do corpo."""
    return " ".join(palavras(f"{caminho} {simbolo or ''}")), " ".join(palavras(texto))


# O caminho e o símbolo pesam mais que o corpo.
_TSV = "setweight(to_tsvector('simple', %s), 'A') || to_tsvector('simple', %s)"


# ------------------------------------------------------------------ escrita pelo worker

class Arquivos(BaseModel):
    repo: str = Field(min_length=1, max_length=200)
    commit: str = Field(min_length=7, max_length=64)
    # [[caminho, blob], ...]
    arquivos: list[list[str]] = Field(max_length=200_000)


class Trecho(BaseModel):
    inicio: int
    fim: int
    simbolo: str | None = Field(default=None, max_length=300)
    texto: str


class Blob(BaseModel):
    blob: str = Field(min_length=7, max_length=64)
    caminho: str = Field(max_length=1000)
    trechos: list[Trecho] = Field(max_length=2000)


class Trechos(BaseModel):
    itens: list[Blob] = Field(max_length=500)


class Pronto(BaseModel):
    repo: str
    commit: str


def registrar(body: Arquivos) -> dict:
    """O commit e os arquivos dele; devolve os blobs que faltam cortar (e se o índice já está pronto)."""
    if not _COMMIT.fullmatch(body.commit):
        raise HTTPException(422, "commit inválido")
    feito = db.one("SELECT status FROM code_commits WHERE repo = %s AND commit = %s", body.repo, body.commit)
    if feito and feito["status"] == "pronto":
        return {"pronto": True, "faltam": []}
    pares = [(p[0], p[1]) for p in body.arquivos if len(p) == 2 and p[0] and _COMMIT.fullmatch(p[1] or "")]
    db.q("""INSERT INTO code_commits (repo, commit, arquivos) VALUES (%s, %s, %s)
            ON CONFLICT (repo, commit) DO UPDATE SET arquivos = EXCLUDED.arquivos""", body.repo, body.commit, len(pares))
    with db.pool.connection() as c, c.cursor() as cur:
        cur.execute("DELETE FROM code_files WHERE repo = %s AND commit = %s", (body.repo, body.commit))
        cur.executemany("INSERT INTO code_files (repo, commit, path, blob) VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                        [(body.repo, body.commit, p, b) for p, b in pares])
    blobs = sorted({b for _, b in pares})
    tem = {r["blob"] for r in db.q("SELECT blob FROM code_blobs WHERE blob = ANY(%s)", blobs)} if blobs else set()
    return {"pronto": False, "faltam": [b for b in blobs if b not in tem]}


def gravar(body: Trechos) -> dict:
    """Os trechos de cada blob, com as palavras e o vetor (quando o embedding está de pé)."""
    linhas = []
    for item in body.itens:
        for i, t in enumerate(item.trechos):
            texto = t.texto[:TEXTO_MAX]
            linhas.append((item.blob, i, t.inicio, t.fim, t.simbolo, texto, *_tsv_texto(item.caminho, t.simbolo, texto), item.caminho))
    vetores = embedding.embed([f"{l[8]} {l[4] or ''}\n{l[5]}" for l in linhas]) if _vetor and linhas else None
    with db.pool.connection() as c, c.cursor() as cur:
        for n, l in enumerate(linhas):
            if vetores is not None:
                cur.execute(f"""INSERT INTO code_chunks (blob, idx, inicio, fim, simbolo, texto, tsv, model, embedding)
                                VALUES (%s, %s, %s, %s, %s, %s, {_TSV}, %s, %s::vector) ON CONFLICT DO NOTHING""",
                            (*l[:8], embedding.MODEL, embedding.literal(vetores[n])))
            else:
                cur.execute(f"""INSERT INTO code_chunks (blob, idx, inicio, fim, simbolo, texto, tsv)
                                VALUES (%s, %s, %s, %s, %s, %s, {_TSV}) ON CONFLICT DO NOTHING""", l[:8])
        cur.executemany("INSERT INTO code_blobs (blob) VALUES (%s) ON CONFLICT DO NOTHING", [(i.blob,) for i in body.itens])
    return {"trechos": len(linhas), "vetores": vetores is not None}


def pronto(body: Pronto) -> dict:
    db.q("UPDATE code_commits SET status = 'pronto', pronto_em = now() WHERE repo = %s AND commit = %s", body.repo, body.commit)
    limpar(body.repo)
    return {"ok": True}


def limpar(repo: str) -> None:
    """Só os ÚLTIMOS_COMMITS índices prontos do repositório (e os que estão indexando); os blobs sem dono saem."""
    velhos = db.q("""SELECT commit FROM code_commits WHERE repo = %s AND status = 'pronto'
                     ORDER BY pronto_em DESC OFFSET %s""", repo, ULTIMOS_COMMITS)
    if not velhos:
        return
    commits = [v["commit"] for v in velhos]
    db.q("DELETE FROM code_files WHERE repo = %s AND commit = ANY(%s)", repo, commits)
    db.q("DELETE FROM code_commits WHERE repo = %s AND commit = ANY(%s)", repo, commits)
    db.q("DELETE FROM code_chunks c WHERE NOT EXISTS (SELECT 1 FROM code_files f WHERE f.blob = c.blob)")
    db.q("DELETE FROM code_blobs b WHERE NOT EXISTS (SELECT 1 FROM code_files f WHERE f.blob = b.blob)")


# ------------------------------------------------------------------ busca

class Busca(BaseModel):
    job_id: int
    consulta: str = Field(min_length=1, max_length=2000)
    commit: str | None = Field(default=None, max_length=64)
    n: int = Field(default=8, ge=1, le=N_MAX)


def commit_da_busca(repo: str, commit: str | None) -> tuple[str | None, str]:
    """O commit cujo índice responde, e o aviso: o pedido, se pronto; senão o último pronto do repositório; senão o
    pedido pela metade (o worker ainda indexa)."""
    if commit and db.one("SELECT 1 FROM code_commits WHERE repo = %s AND commit = %s AND status = 'pronto'", repo, commit):
        return commit, ""
    ultimo = db.one("SELECT commit FROM code_commits WHERE repo = %s AND status = 'pronto' ORDER BY pronto_em DESC LIMIT 1", repo)
    if ultimo:
        return ultimo["commit"], (f"o índice de {commit[:12]} ainda não está pronto; a resposta vem de {ultimo['commit'][:12]}, "
                                  "confira o arquivo antes de editar" if commit else "")
    if commit and db.one("SELECT 1 FROM code_commits WHERE repo = %s AND commit = %s", repo, commit):
        return commit, "o índice deste commit ainda está sendo montado: a resposta cobre só parte do repositório"
    return None, "o repositório ainda não tem índice; use simbolos, definicao, referencias ou o grep"


def _por_texto(repo: str, commit: str, consulta: str) -> list[dict]:
    termos = palavras(consulta)
    if not termos:
        return []
    termos = termos[:40]
    query = " | ".join(termos)
    # Primeiro quantas palavras diferentes da pergunta o trecho tem; depois o rank, dividido pelo tamanho do trecho.
    return db.q("""SELECT c.blob, c.idx FROM code_chunks c JOIN code_files f ON f.blob = c.blob
                   WHERE f.repo = %s AND f.commit = %s AND c.tsv @@ to_tsquery('simple', %s)
                   ORDER BY (SELECT count(*) FROM unnest(%s::text[]) t WHERE c.tsv @@ to_tsquery('simple', t)) DESC,
                            ts_rank(c.tsv, to_tsquery('simple', %s), 1) DESC, f.path LIMIT %s""",
                repo, commit, query, termos, query, CANDIDATOS)


def _por_sentido(repo: str, commit: str, consulta: str) -> list[dict]:
    if not _vetor:
        return []
    v = embedding.embed([consulta])
    if not v:
        return []
    return db.q("""SELECT c.blob, c.idx FROM code_chunks c JOIN code_files f ON f.blob = c.blob
                   WHERE f.repo = %s AND f.commit = %s AND c.model = %s AND c.embedding IS NOT NULL
                   ORDER BY c.embedding <=> %s::vector LIMIT %s""",
                repo, commit, embedding.MODEL, embedding.literal(v[0]), CANDIDATOS)


def fundir(listas: list[list[dict]], n: int) -> list[tuple[str, int]]:
    """Reciprocal Rank Fusion: a posição em cada busca vale 1 / (RRF_K + posição)."""
    nota: dict[tuple[str, int], float] = {}
    for lista in listas:
        for pos, r in enumerate(lista):
            k = (r["blob"], r["idx"])
            nota[k] = nota.get(k, 0.0) + 1.0 / (RRF_K + pos + 1)
    return [k for k, _ in sorted(nota.items(), key=lambda kv: -kv[1])[:n]]


def buscar(body: Busca) -> dict:
    job = db.one("SELECT repo FROM jobs WHERE id = %s", body.job_id)
    if not job:
        raise HTTPException(404, "job desconhecido")
    repo = job["repo"]
    commit, aviso = commit_da_busca(repo, body.commit if body.commit and _COMMIT.fullmatch(body.commit) else None)
    if commit is None:
        return {"commit": None, "aviso": aviso, "resultados": []}
    chaves = fundir([_por_sentido(repo, commit, body.consulta), _por_texto(repo, commit, body.consulta)], body.n)
    resultados = []
    for blob, idx in chaves:
        r = db.one("""SELECT f.path, c.inicio, c.fim, c.simbolo, c.texto FROM code_chunks c JOIN code_files f ON f.blob = c.blob
                      WHERE c.blob = %s AND c.idx = %s AND f.repo = %s AND f.commit = %s ORDER BY f.path LIMIT 1""",
                   blob, idx, repo, commit)
        if r:
            linhas = r["texto"].splitlines()
            trecho = "\n".join(linhas[:TRECHO_RESPOSTA_LINHAS]) + (f"\n… (+{len(linhas) - TRECHO_RESPOSTA_LINHAS} linhas)" if len(linhas) > TRECHO_RESPOSTA_LINHAS else "")
            resultados.append({"caminho": r["path"], "inicio": r["inicio"], "fim": r["fim"], "simbolo": r["simbolo"], "trecho": trecho})
    return {"commit": commit, "aviso": aviso, "resultados": resultados}


# ------------------------------------------------------------------ rotas do worker

def _worker(request: Request) -> str | None:
    return extensoes.identidade(request)


@router.post("/api/worker/codigo/arquivos", dependencies=[Depends(_worker)])
def api_arquivos(body: Arquivos) -> dict:
    return registrar(body)


@router.post("/api/worker/codigo/trechos", dependencies=[Depends(_worker)])
def api_trechos(body: Trechos) -> dict:
    return gravar(body)


@router.post("/api/worker/codigo/pronto", dependencies=[Depends(_worker)])
def api_pronto(body: Pronto) -> dict:
    return pronto(body)


@router.post("/api/worker/codigo/buscar", dependencies=[Depends(_worker)])
def api_buscar(body: Busca) -> dict:
    return buscar(body)


@router.get("/api/repos/{name}/codigo")
def api_estado(name: str) -> dict:
    """Os índices do repositório: commit, estado, arquivos e trechos."""
    return {"repo": name, "indices": db.q("""SELECT k.commit, k.status, k.arquivos, k.created_at, k.pronto_em,
                                                    (SELECT count(*) FROM code_files f JOIN code_chunks c ON c.blob = f.blob
                                                      WHERE f.repo = k.repo AND f.commit = k.commit) AS trechos
                                             FROM code_commits k WHERE k.repo = %s ORDER BY k.created_at DESC""", name)}
