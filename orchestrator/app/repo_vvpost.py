"""Repositório que vem do VVPost (kind "vvpost"): o workspace aberto no VVPost é o repositório, com o Git e as credenciais
dele, sem GitHub App. A página do plugin vvpost-vvbuilder manda o histórico commitado em bundles do Git
(vvpost.repo.send, em partes de base64) para POST /api/repos/{nome}/vvpost; o worker aplica os bundles no repositório
bare dele antes de cada passo (worker repo_vvpost.py). Na entrega, o worker devolve a branch do job num bundle, que a
página traz para o workspace por GET /api/jobs/{id}/vvpost (vvpost.repo.receive); o push fica com quem usa o VVPost.
Antes da entrega, a cada gates, o worker manda a prévia (o que o job fez até ali, sem mexer na pasta dele): o VVPost a
mostra no painel Git (review do plugin) para a pessoa ler o diff antes de aprovar, por GET /api/jobs/{id}/vvpost/previa.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from . import db, principal_vvpost
from .api_worker import worker_auth

router = APIRouter()

SCHEMA = """
CREATE TABLE IF NOT EXISTS repo_bundles (
  id bigserial PRIMARY KEY,
  repo_id int NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
  ref text NOT NULL,
  head text NOT NULL,
  since text,
  data bytea NOT NULL,
  criado_em timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS repo_bundles_repo ON repo_bundles (repo_id, id);
-- De onde veio o bundle: "vvpost" (o workspace mandou) ou "vvbuilder" (o orquestrador juntou um item ou começou o
-- repositório vazio, principal_vvpost.py). O workspace traz o que é do VVBuilder antes de mandar de novo.
ALTER TABLE repo_bundles ADD COLUMN IF NOT EXISTS origem text NOT NULL DEFAULT 'vvpost';
-- As partes de um envio em andamento (vvpost.repo.send manda em pedaços de 4 MB): somem quando o bundle fecha.
CREATE TABLE IF NOT EXISTS repo_bundle_partes (
  repo_id int NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
  head text NOT NULL,
  parte int NOT NULL,
  partes int NOT NULL,
  data bytea NOT NULL,
  criado_em timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (repo_id, head, parte)
);
ALTER TABLE repo_bundle_partes ADD COLUMN IF NOT EXISTS transfer text;
CREATE TABLE IF NOT EXISTS job_bundles (
  job_id int PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
  branch text NOT NULL,
  head text NOT NULL,
  data bytea NOT NULL,
  criado_em timestamptz NOT NULL DEFAULT now()
);
-- A mesma branch com todo o histórico (GET .../vvpost?completo=1), feita na primeira vez que o workspace pede.
ALTER TABLE job_bundles ADD COLUMN IF NOT EXISTS completo bytea;
-- A prévia do job antes da aprovação (a cada gates): um commit do que o job fez até ali, sobre a principal.
CREATE TABLE IF NOT EXISTS job_previas (
  job_id int PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
  head text NOT NULL,
  base text NOT NULL,
  data bytea NOT NULL,
  criado_em timestamptz NOT NULL DEFAULT now()
);
"""

# Cada parte da volta (GET /api/jobs/{id}/vvpost?part=n): 4 MB viram ~5,4 MB em base64, abaixo do teto de 10 MB da
# resposta no VVPost.
PARTE = 4 * 1024 * 1024
MAX_PARTES = 128  # 512 MB, o teto do bundle no VVPost
SHA = re.compile(r"^[0-9a-f]{40,64}$")
NOME = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$"


def init() -> None:
    db.script(SCHEMA)


def _repo(nome: str) -> dict:
    repo = db.one("SELECT id, name, kind, default_branch FROM repos WHERE name = %s", nome)
    if not repo:
        raise HTTPException(404, f"Repositório {nome} não cadastrado.")
    if repo["kind"] != "vvpost":
        raise HTTPException(409, f"{nome} não é um repositório do VVPost (é {repo['kind']}).")
    return repo


def _ultimo(repo_id: int) -> dict | None:
    return db.one("SELECT id, ref, head, origem, criado_em FROM repo_bundles WHERE repo_id = %s ORDER BY id DESC LIMIT 1", repo_id)


class RepoVvpost(BaseModel):
    model_config = {"json_schema_extra": {"examples": [{"name": "projeto", "default_branch": "main",
                                                        "remote": "https://github.com/dono/projeto.git"}]}}
    name: str = Field(pattern=NOME)
    default_branch: str = Field(default="main", pattern=r"^[\w./-]{1,100}$")
    # O origin do workspace, sem credencial (vvpost.repo.info): só para mostrar no painel.
    remote: str | None = Field(default=None, max_length=500)
    # O workspace sem nenhum commit (ou que ainda não é Git): o VVBuilder começa o repositório com o commit inicial, e o
    # workspace o traz de volta (GET /api/repos/{nome}/vvpost/principal). Num repositório que já tem principal, nada muda.
    vazio: bool = False


@router.post("/api/repos/vvpost")
def cadastrar_repo_vvpost(body: RepoVvpost, response: Response):
    """Cadastra o workspace aberto no VVPost como repositório (o mesmo nome de novo devolve o que existe)."""
    html = body.remote if body.remote and body.remote.startswith("https://") else None
    row = db.one("""INSERT INTO repos (name, kind, default_branch, html_url, vvpost_project) VALUES (%s, 'vvpost', %s, %s, %s)
                    ON CONFLICT (name) DO NOTHING RETURNING id""", body.name, body.default_branch, html, body.name)
    if row is None:
        repo = _repo(body.name)
        response.status_code = 200
        inicial = principal_vvpost.iniciar_vazio(repo) if body.vazio else None
        return {"id": repo["id"], "name": repo["name"], "criado": False, **({"inicial": inicial} if inicial else {})}
    db.log("connections", f"repositório {body.name} cadastrado do VVPost (o workspace aberto manda o histórico)")
    response.status_code = 201
    inicial = principal_vvpost.iniciar_vazio({"id": row["id"], "name": body.name, "default_branch": body.default_branch}) if body.vazio else None
    return {"id": row["id"], "name": body.name, "criado": True, **({"inicial": inicial} if inicial else {})}


@router.get("/api/repos/{nome}/vvpost")
def estado_repo_vvpost(nome: str):
    """O commit que o orquestrador já tem da branch principal: a página manda só o que veio depois (since)."""
    repo = _repo(nome)
    ultimo = _ultimo(repo["id"])
    return {"name": nome, "default_branch": repo["default_branch"], "head": ultimo["head"] if ultimo else None,
            "ref": ultimo["ref"] if ultimo else None, "em": ultimo["criado_em"] if ultimo else None,
            # "vvbuilder": a principal de agora foi o VVBuilder que fez (item juntado, repositório começado vazio); o
            # workspace a traz (GET .../vvpost/principal) antes de mandar o que fez depois.
            "origem": ultimo["origem"] if ultimo else None,
            "projetos": [r["id"] for r in db.q("SELECT id FROM projetos WHERE repo = %s AND status IN ('planejando', 'executando') ORDER BY id",
                                               nome)] if db.one("SELECT to_regclass('projetos') IS NOT NULL AS ok")["ok"] else [],
            "bundles": (db.one("SELECT count(*) AS n FROM repo_bundles WHERE repo_id = %s", repo["id"]) or {}).get("n", 0)}


class Parte(BaseModel):
    model_config = {"json_schema_extra": {"examples": [{"ref": "main", "head": "a" * 40, "since": None, "part": 0, "parts": 1,
                                                        "data": "UEFSVEU="}]}}
    ref: str = Field(pattern=r"^[\w./-]{1,100}$")
    head: str = Field(pattern=SHA.pattern)
    since: str | None = Field(default=None, pattern=SHA.pattern)
    transfer: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    part: int = Field(ge=0, lt=MAX_PARTES)
    parts: int = Field(ge=1, le=MAX_PARTES)
    data: str


@router.post("/api/repos/{nome}/vvpost")
def receber_bundle_vvpost(nome: str, body: Parte):
    """Uma parte do bundle (vvpost.repo.send). A última fecha o bundle, que os workers aplicam na ordem."""
    repo = _repo(nome)
    if body.part >= body.parts:
        raise HTTPException(400, "part fora de parts")
    if body.ref != repo["default_branch"]:
        raise HTTPException(400, f"O repositório {nome} recebe só a branch principal ({repo['default_branch']}), não {body.ref}.")
    ultimo = _ultimo(repo["id"])
    if body.since and (not ultimo or body.since != ultimo["head"]):
        # O since que o orquestrador não tem como último quebraria a corrente dos bundles: a página manda tudo de novo.
        raise HTTPException(409, "since não é o último commit recebido: mande o histórico inteiro (sem since).")
    try:
        dados = base64.b64decode(body.data, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(400, "data não é base64")
    if not dados:
        raise HTTPException(400, "parte vazia")
    db.q("""INSERT INTO repo_bundle_partes (repo_id, head, parte, partes, data, transfer) VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (repo_id, head, parte) DO UPDATE SET data = EXCLUDED.data, partes = EXCLUDED.partes, transfer = EXCLUDED.transfer, criado_em = now()""",
         repo["id"], body.head, body.part, body.parts, dados, body.transfer)
    partes = db.q("SELECT parte, data FROM repo_bundle_partes WHERE repo_id = %s AND head = %s AND partes = %s AND transfer IS NOT DISTINCT FROM %s ORDER BY parte",
                  repo["id"], body.head, body.parts, body.transfer)
    if [p["parte"] for p in partes] != list(range(body.parts)):
        return {"recebido": body.part, "faltam": body.parts - len(partes)}
    bundle = b"".join(bytes(p["data"]) for p in partes)
    if body.transfer and hashlib.sha256(bundle).hexdigest() != body.transfer:
        raise HTTPException(400, "As partes recebidas não correspondem ao pacote Git enviado.")
    end = bundle.find(b"\n\n")
    header = bundle[:end].splitlines() if end > 0 else []
    if f"{body.head} refs/heads/{body.ref}".encode() not in header:
        raise HTTPException(400, "O commit ou a branch indicada não corresponde ao pacote Git.")
    if not body.since and (falta := principal_vvpost.contem_o_juntado(repo, bundle, body.ref)):
        # O envio inteiro sem o que o VVBuilder juntou (o workspace não trouxe a principal) apagaria os itens entregues.
        db.q("DELETE FROM repo_bundle_partes WHERE repo_id = %s AND head = %s", repo["id"], body.head)
        raise HTTPException(409, f"A {body.ref} do workspace não tem {falta[:10]}, que o VVBuilder juntou: traga a principal "
                                 f"(vvbuilder/principal) e junte na {body.ref} antes de mandar.")
    row = db.one("INSERT INTO repo_bundles (repo_id, ref, head, since, data) VALUES (%s, %s, %s, %s, %s) RETURNING id",
                 repo["id"], body.ref, body.head, body.since, bundle)
    db.q("DELETE FROM repo_bundle_partes WHERE repo_id = %s AND (head = %s OR criado_em < now() - interval '1 day')", repo["id"], body.head)
    db.log("connections", f"{nome}: {body.ref} @ {body.head[:10]} veio do VVPost ({len(bundle)} bytes"
           f"{', só o que mudou' if body.since else ', histórico inteiro'})")
    return {"bundle": row["id"], "head": body.head, "bytes": len(bundle)}


@router.get("/api/repos/{nome}/vvpost/principal")
def devolver_principal(nome: str, part: int = 0):
    """A principal inteira num bundle de uma ref só, em partes de base64, para o workspace trazer como
    vvbuilder/principal (vvpost.repo.receive): o que o VVBuilder juntou volta ao VVPost."""
    repo = _repo(nome)
    dados = principal_vvpost.bundle_da_principal(repo)
    if not dados:
        raise HTTPException(404, f"{nome} ainda não tem a principal.")
    head, data = dados
    partes = max(1, -(-len(data) // PARTE))
    if part < 0 or part >= partes:
        raise HTTPException(400, f"part vai de 0 a {partes - 1}")
    return {"parts": partes, "part": part, "branch": "vvbuilder/principal", "head": head,
            "data": base64.b64encode(data[part * PARTE:(part + 1) * PARTE]).decode()}


@router.get("/api/jobs/{job_id}/vvpost")
def devolver_bundle_job(job_id: int, part: int = 0, completo: bool = False):
    """A branch do job num bundle, em partes de base64 (vvpost.repo.receive), depois da entrega. O bundle leva só o que
    o job fez, sobre a principal do VVBuilder; com completo=1 leva todo o histórico, para o workspace que não tem essa
    principal (o receive recusa o bundle por falta de pré-requisito)."""
    row = db.one("SELECT j.branch, j.head, length(j.data) AS n, length(j.completo) AS c, t.repo FROM job_bundles j "
                 "JOIN jobs t ON t.id = j.job_id WHERE j.job_id = %s", job_id)
    if not row:
        raise HTTPException(404, f"O job #{job_id} ainda não tem a branch para o VVPost (só depois da entrega).")
    coluna, n = "data", row["n"]
    if completo:
        coluna, n = "completo", row["c"]
        if n is None:
            try:
                dados = principal_vvpost.bundle_completo_do_job({"name": row["repo"]}, job_id)
            except principal_vvpost.ErroPrincipal as e:
                raise HTTPException(409, f"O job #{job_id} não monta a branch inteira: {e}")
            if dados is None:
                raise HTTPException(404, f"O job #{job_id} ainda não tem a branch para o VVPost (só depois da entrega).")
            db.q("UPDATE job_bundles SET completo = %s WHERE job_id = %s", dados, job_id)
            n = len(dados)
    partes = max(1, -(-n // PARTE))
    if part < 0 or part >= partes:
        raise HTTPException(400, f"part vai de 0 a {partes - 1}")
    pedaco = db.one(f"SELECT substring({coluna} FROM %s FOR %s) AS d FROM job_bundles WHERE job_id = %s", part * PARTE + 1, PARTE, job_id)
    return {"parts": partes, "part": part, "branch": row["branch"], "head": row["head"],
            "data": base64.b64encode(bytes(pedaco["d"])).decode()}


@router.get("/api/jobs/{job_id}/vvpost/previa")
def devolver_previa_job(job_id: int, part: int = 0, expected: str | None = None):
    """A prévia do job num bundle, em partes de base64 (o review do VVPost): o que o job fez até os últimos gates, para a
    pessoa ler o diff no painel Git antes de aprovar. O commit da prévia fica numa ref só dela, nunca numa branch."""
    row = db.one("SELECT head, base, length(data) AS n, criado_em FROM job_previas WHERE job_id = %s", job_id)
    if not row:
        raise HTTPException(404, f"O job #{job_id} ainda não tem prévia (ela chega depois dos gates).")
    if expected is not None and row["head"] != expected:
        raise HTTPException(409, "A conversa mudou. Revise as alterações novamente.")
    partes = max(1, -(-row["n"] // PARTE))
    if part < 0 or part >= partes:
        raise HTTPException(400, f"part vai de 0 a {partes - 1}")
    pedaco = db.one("SELECT substring(data FROM %s FOR %s) AS d FROM job_previas WHERE job_id = %s AND head = %s", part * PARTE + 1, PARTE, job_id, row["head"])
    if not pedaco:
        raise HTTPException(409, "A prévia mudou. Atualize a conversa.")
    return {"parts": partes, "part": part, "head": row["head"], "base": row["base"], "em": row["criado_em"],
            "data": base64.b64encode(bytes(pedaco["d"])).decode()}


# ---------------------------------------------------------------- o worker

@router.get("/api/worker/repos/{nome}/bundles")
def worker_bundles_vvpost(nome: str, after: int = 0, _who: str | None = Depends(worker_auth)):
    """Os bundles do repositório depois do último que o worker aplicou, na ordem."""
    repo = _repo(nome)
    return {"bundles": db.q("SELECT id, ref, head, since FROM repo_bundles WHERE repo_id = %s AND id > %s ORDER BY id",
                            repo["id"], after)}


@router.get("/api/worker/repos/{nome}/bundles/{bundle_id}")
def worker_bundle_vvpost(nome: str, bundle_id: int, _who: str | None = Depends(worker_auth)):
    """Um bundle em bytes, para o worker aplicar no repositório bare."""
    repo = _repo(nome)
    row = db.one("SELECT data FROM repo_bundles WHERE repo_id = %s AND id = %s", repo["id"], bundle_id)
    if not row:
        raise HTTPException(404, "bundle não encontrado")
    return Response(content=bytes(row["data"]), media_type="application/octet-stream")


@router.put("/api/worker/jobs/{job_id}/vvpost")
async def guardar_bundle_job(job_id: int, request: Request, branch: str, head: str, _who: str | None = Depends(worker_auth)):
    """A branch entregue do job num bundle (worker repo_vvpost.entregar), para a página do VVPost trazer."""
    if not re.match(r"^[\w./-]{1,200}$", branch) or not SHA.match(head):
        raise HTTPException(400, "branch ou head inválido")
    dados = await request.body()
    if not dados or len(dados) > MAX_PARTES * PARTE:
        raise HTTPException(400, "bundle vazio ou maior que 512 MB")
    db.q("""INSERT INTO job_bundles (job_id, branch, head, data) VALUES (%s, %s, %s, %s)
            ON CONFLICT (job_id) DO UPDATE SET branch = EXCLUDED.branch, head = EXCLUDED.head, data = EXCLUDED.data,
                                                completo = NULL, criado_em = now()""",
         job_id, branch, head, dados)
    return {"job": job_id, "bytes": len(dados)}


@router.put("/api/worker/jobs/{job_id}/vvpost/previa")
async def guardar_previa_job(job_id: int, request: Request, head: str, base: str, _who: str | None = Depends(worker_auth)):
    """A prévia do job (worker repo_vvpost.previa, a cada gates): a última fica, e o job diz qual é em result.previa_vvpost."""
    if not SHA.match(head) or not re.match(r"^[\w./-]{1,100}$", base):
        raise HTTPException(400, "head ou base inválido")
    dados = await request.body()
    if not dados or len(dados) > MAX_PARTES * PARTE:
        raise HTTPException(400, "bundle vazio ou maior que 512 MB")
    if not db.one("SELECT id FROM jobs WHERE id = %s", job_id):
        raise HTTPException(404, f"job #{job_id} não existe")
    db.q("""INSERT INTO job_previas (job_id, head, base, data) VALUES (%s, %s, %s, %s)
            ON CONFLICT (job_id) DO UPDATE SET head = EXCLUDED.head, base = EXCLUDED.base, data = EXCLUDED.data, criado_em = now()""",
         job_id, head, base, dados)
    db.merge_result(job_id, {"previa_vvpost": {"head": head, "base": base, "bytes": len(dados)}})
    return {"job": job_id, "head": head, "bytes": len(dados)}
