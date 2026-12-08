"""A limpeza da mídia de um projeto no banco: os artefatos "midia" (GIF, PNG, vídeo das evidências, guardados como data
URL pelo worker midia.py) de todos os jobs do repositório do projeto.

O caso é o DW3 (25/11): a ROM, a BIOS e os saves saíram da VM, mas 3.146 capturas do jogo (589 MB) seguiam no banco do
orquestrador. Apagar à mão no banco não é caminho; esta rota é. Por padrão ela só conta (simular): o que apagaria, por
tipo de arquivo, e o tamanho. Com simular=false e quem pediu, apaga numa transação, registra no log e num evento de cada
job, e devolve a conta do que saiu. Os outros artefatos (diff, patch, docs, caderno, passagem) ficam: são texto do código
e das notas, não mídia do jogo. O backup do banco é antes, fora daqui (o deploy guarda um dump).

    POST /api/projetos/{id}/limpar-midia   {"simular": true}                    conta
    POST /api/projetos/{id}/limpar-midia   {"simular": false, "by": "gerente"}  apaga
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import db

router = APIRouter()

KINDS = ("midia",)


class LimparInput(BaseModel):
    simular: bool = True
    by: str = Field(default="", max_length=120)


def _alvo(projeto_id: int) -> str:
    p = db.one("SELECT repo FROM projetos WHERE id = %s", projeto_id)
    if p is None:
        raise HTTPException(404, "Projeto desconhecido.")
    return p["repo"]


def contar(repo: str) -> dict:
    linhas = db.q("""SELECT a.job_id, split_part(split_part(a.content, ';', 1), ':', 2) AS mime, count(*)::int AS n,
                            sum(length(a.content))::bigint AS bytes
                     FROM artifacts a JOIN jobs j ON j.id = a.job_id
                     WHERE j.repo = %s AND a.kind = ANY(%s)
                     GROUP BY a.job_id, mime""", repo, list(KINDS))
    por_tipo: dict[str, dict] = {}
    for r in linhas:
        t = por_tipo.setdefault(r["mime"] or "?", {"n": 0, "bytes": 0})
        t["n"] += r["n"]
        t["bytes"] += r["bytes"]
    return {"repo": repo, "artefatos": sum(r["n"] for r in linhas), "bytes": sum(r["bytes"] for r in linhas),
            "jobs": len({r["job_id"] for r in linhas}), "por_tipo": por_tipo}


def limpar(projeto_id: int, body: LimparInput) -> dict:
    repo = _alvo(projeto_id)
    conta = contar(repo)
    if body.simular:
        return {"simulado": True, **conta}
    if not body.by.strip():
        raise HTTPException(400, "Diga quem pediu (by) para apagar.")
    with db.pool.connection() as c, c.transaction():
        apagados = c.execute("""DELETE FROM artifacts a USING jobs j
                                WHERE j.id = a.job_id AND j.repo = %s AND a.kind = ANY(%s)
                                RETURNING a.job_id""", (repo, list(KINDS))).fetchall()
    jobs = sorted({r["job_id"] for r in apagados})
    texto = f"mídia do projeto apagada do banco por {body.by.strip()}"
    for job_id in jobs:
        db.event(job_id, "info", f"{texto} (limpeza_midia).")
    db.log("projetos", f"projeto #{projeto_id} ({repo}): {texto}: {len(apagados)} artefato(s) de {len(jobs)} job(s), "
                       f"{conta['bytes']} bytes")
    return {"simulado": False, **conta, "apagados": len(apagados)}


@router.post("/api/projetos/{projeto_id}/limpar-midia")
def post_limpar_midia(projeto_id: int, body: LimparInput | None = None):
    return limpar(projeto_id, body or LimparInput())
