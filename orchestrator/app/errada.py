"""A entrega errada: o sinal da produção de que um job entregue não devia ter entrado.

Pela moeda (entrega.chave), a entrega errada é pior que não entregar. Mas o juiz e a condutância só viam a entrega, e o
job entregue contava como acerto mesmo quando o PR voltava depois (juiz.py: "esse sinal é um passo próprio"). Aqui o
sinal entra em jobs.result.errada, e condutancia.resultado dá 0 ao job marcado, abaixo do job que não entregou (que
também é 0 mas não conta como entrega na chave). O que marca:

    revert    o push na branch padrão traz o revert do PR do job, achado nesta ordem: "Reverts dono/repo#N" (o botão
              Revert do GitHub); o (#N) do fim do título revertido (o squash do GitHub); "This reverts commit <sha>",
              com o PR do commit perguntado ao GitHub; e, por último, 'Revert "<título do job>"' só quando um único
              job entregue do repo tem aquele título (as tentativas do mesmo item de projeto repetem o título)
    reaberta  a issue de um job entregue foi reaberta por uma pessoa: o que o job entregou não resolveu
    gerente   POST /api/jobs/{id}/errada {"motivo", "by"}: quem acompanha diz que a entrega estava errada
              (DELETE /api/jobs/{id}/errada desfaz, com o motivo nos eventos)

Só job com entrega é marcado, e a primeira marca fica (a segunda só vira evento). A marca não mexe no updated_at: a
condutância e o juiz datam o job por ele, e o que se aprende é que o job daquela época saiu errado, não que algo
aconteceu hoje (a data da marca fica em errada.em). Nada é desfeito no repo: o sinal é para quem aprende (juiz,
condutância, núcleo), não para a entrega.
"""

from __future__ import annotations

import re
import time

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import db

router = APIRouter()
CHAVE = "errada"
_REVERTS = re.compile(r"\bReverts\s+([\w.-]+/[\w.-]+)#(\d+)", re.I)
_TITULO = re.compile(r'^Revert\s+"(.+?)"', re.I | re.M)
_NUMERO = re.compile(r"^(.*?)\s*\(#(\d+)\)$")  # o squash do GitHub termina o título com (#N)
_SHA = re.compile(r"This reverts commit ([0-9a-f]{7,40})", re.I)


def marcar(job_id: int, por: str, detalhe: str, autor: str) -> bool:
    """Marca o job entregue como entrega errada. False quando ele não entregou ou já estava marcado."""
    row = db.one("SELECT result ? 'delivery' AS entregue, result ? 'errada' AS ja FROM jobs WHERE id = %s", job_id)
    if not row or not row["entregue"]:
        return False
    if row["ja"]:
        db.event(job_id, "info", f"De novo como entrega errada ({por}, {autor}): {detalhe}")
        return False
    db.q("UPDATE jobs SET result = result || %s WHERE id = %s",  # sem o updated_at: a época do job não muda
         db.j({CHAVE: {"por": por, "detalhe": detalhe[:500], "autor": autor[:120], "em": time.time()}}), job_id)
    db.event(job_id, "warn", f"Entrega errada ({por}, {autor}): {detalhe}. O job passa a contar como a pior saída para "
             "quem aprende (juiz, condutância, núcleo).")
    return True


def _jobs_do_repo(connection_id: int, full: str) -> list[dict]:
    return db.q("""SELECT j.id, j.title, j.result->'delivery'->>'pr_number' AS pr, j.result ? 'errada' AS ja
                   FROM jobs j JOIN repos r ON r.name = j.repo
                   WHERE r.connection_id = %s AND lower(r.full_name) = lower(%s) AND j.result ? 'delivery'
                   ORDER BY j.id DESC LIMIT 500""", connection_id, full)


def _pr_do_commit(connection_id: int, full: str, sha: str) -> int | None:
    from . import github
    try:
        prs = github.call("GET", f"/repos/{full}/commits/{sha}/pulls", github.installation_token(connection_id, full)) or []
        return int(prs[0]["number"]) if prs else None
    except Exception:  # noqa: BLE001 - sem o GitHub, sobra o título
        return None


def revertidos(connection_id: int, full: str, commits: list[dict]) -> list[int]:
    """Os jobs cujo PR o push reverteu: pelo número do PR (dito no revert, no fim do título ou pelo commit revertido) ou,
    por último, pelo título, só quando um único job entregue do repo o tem."""
    msgs = [str(c.get("message") or "") for c in commits or []]
    prs = {int(n) for m in msgs for repo, n in _REVERTS.findall(m) if repo.lower() == full.lower()}
    titulos = set()
    for m in msgs:
        for t in _TITULO.findall(m):
            if (n := _NUMERO.match(t.strip())):
                prs.add(int(n[2]))
            else:
                titulos.add(t.strip())
    for m in msgs:
        if not _REVERTS.search(m) and not any(_NUMERO.match(t.strip()) for t in _TITULO.findall(m)):
            for sha in _SHA.findall(m):
                if (pr := _pr_do_commit(connection_id, full, sha)) is not None:
                    prs.add(pr)
                    titulos.difference_update(t.strip() for t in _TITULO.findall(m))
    if not prs and not titulos:
        return []
    jobs = _jobs_do_repo(connection_id, full)
    por_titulo: dict[str, list[dict]] = {}
    for j in jobs:
        por_titulo.setdefault((j["title"] or "").strip(), []).append(j)
    feitos = []
    for j in jobs:
        pr = int(j["pr"]) if str(j["pr"] or "").isdigit() else None
        titulo = (j["title"] or "").strip()
        if j["ja"]:
            continue
        if pr is not None and pr in prs:
            como = f"PR #{pr}"
        elif titulo in titulos and len(por_titulo[titulo]) == 1:
            como = f'"{titulo}"'
        else:
            continue
        if marcar(j["id"], "revert", f"o push em {full} reverteu {como}", "github"):
            feitos.append(j["id"])
    for t in titulos:
        if len(por_titulo.get(t, [])) > 1:
            db.log("errada", f"{full}: revert de \"{t}\" sem o número do PR e {len(por_titulo[t])} jobs entregues com esse "
                   "título: nenhum marcado", "warn")
    return feitos


def reaberta(connection_id: int, full: str, numero: int, autor: str) -> list[int]:
    """Os jobs entregues da issue reaberta."""
    feitos = []
    for j in db.q("""SELECT j.id FROM jobs j JOIN repos r ON r.name = j.repo
                     WHERE r.connection_id = %s AND lower(r.full_name) = lower(%s) AND j.result ? 'delivery'
                       AND j.ticket->>'kind' = 'github_issues' AND j.ticket->>'external_id' = %s""",
                  connection_id, full, f"#{numero}"):
        if marcar(j["id"], "reaberta", f"a issue #{numero} foi reaberta", autor):
            feitos.append(j["id"])
    return feitos


class Marca(BaseModel):
    motivo: str = Field(min_length=3, max_length=500)
    by: str = Field(default="painel", max_length=120)


@router.post("/api/jobs/{job_id}/errada")
def marcar_api(job_id: int, body: Marca):
    if not db.one("SELECT 1 FROM jobs WHERE id = %s", job_id):
        raise HTTPException(404)
    return {"ok": True, "marcou": marcar(job_id, "gerente", body.motivo.strip(), body.by.strip() or "painel")}


@router.delete("/api/jobs/{job_id}/errada")
def desmarcar(job_id: int, by: str = "painel", motivo: str = ""):
    row = db.one("SELECT result ? 'errada' AS ja FROM jobs WHERE id = %s", job_id)
    if not row:
        raise HTTPException(404)
    if row["ja"]:
        db.q("UPDATE jobs SET result = result - 'errada' WHERE id = %s", job_id)
        db.event(job_id, "info", f"{by[:120]} tirou a marca de entrega errada" + (f": {motivo[:300]}" if motivo else "."))
    return {"ok": True, "tirou": bool(row["ja"])}
