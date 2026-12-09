"""Conflito na promoção (deploy por branch): a branch de produção tem commits que a de staging não tem (um PR que
entrou direto na main, um hotfix) e o PR de promoção não junta. Ninguém resolve à mão: o VVBuilder abre um job que
junta a branch de produção na de staging, e ele segue o caminho de qualquer job (plano, código, todos os gates,
homologação, PR na develop). Ao fim, a promoção roda de novo e o PR de promoção junta.

No worker, a pasta do job começa com o merge já iniciado (`git merge --no-commit origin/<produção>`, steps.workdir),
o agente resolve os arquivos, um gate a mais recusa marcadores de conflito, e a entrega faz o commit de merge (dois
pais). O PR desse job entra na develop por merge, não por squash: é o que torna a main ancestral da develop.
"""

from __future__ import annotations

from typing import Callable

from . import db, esteira

_start: Callable[[int], None] | None = None


def init(start: Callable[[int], None]) -> None:
    global _start
    _start = start


def is_conflict(error: Exception) -> bool:
    text = str(error).lower()
    return "405" in text and "conflict" in text


def open_job(repo: dict, staging: str, production: str, pr: int, from_job: int | None) -> int | None:
    """O job que junta a produção na staging. Um por repositório de cada vez: o que já está aberto é devolvido."""
    open_ = db.one("""SELECT id FROM jobs WHERE repo = (SELECT name FROM repos WHERE id = %s) AND ticket->>'kind' = 'merge_conflict'
                      AND status NOT IN ('delivered', 'rejected', 'failed', 'released', 'release_rejected', 'release_failed', 'gates_failed', 'cancelled')""",
                   repo["id"])
    if open_:
        return open_["id"]
    nome = (db.one("SELECT name FROM repos WHERE id = %s", repo["id"]) or {}).get("name")
    s = esteira.regras(nome)
    title = f"Juntar {production} na {staging} (conflito na promoção, PR #{pr})"
    issue = (f"O PR #{pr} de promoção ({staging} → {production}) de {repo['full_name']} tem conflito: a {production} tem commits que a "
             f"{staging} não tem.\n\nA pasta do job já começa com `git merge --no-commit origin/{production}` em andamento. Resolva cada "
             f"arquivo em conflito (os marcadores `<<<<<<<` e `>>>>>>>`) mantendo a intenção dos dois lados. Quando a {staging} já tem "
             f"a mudança da {production} (veio por outro caminho), fique com o lado da {staging}. Não faça commit nem `git merge --abort`: "
             "a entrega faz o commit de merge. O contrato no VVPost (pasta vvpost/) precisa continuar válido e em dia com o código.")
    job = db.one("""INSERT INTO jobs (title, issue, repo, agent, max_fixes, require_approval, ticket)
                    SELECT %s, %s, name, %s, %s, %s, %s FROM repos WHERE id = %s RETURNING id""",
                 title[:200], issue, esteira.agente_padrao(nome, s), int(s["max_fixes"]), bool(s["require_approval"]),
                 db.j({"kind": "merge_conflict", "merge_from": production, "external_id": f"PR #{pr}", "promotion_pr": pr, "from_job": from_job}),
                 repo["id"])
    assert job is not None
    db.event(job["id"], "info", f"Criado pelo conflito na promoção" + (f" do job #{from_job}" if from_job else "") + f" (PR #{pr}): junta {production} na {staging} pelo pipeline.")
    db.log("pipeline", f"{repo['full_name']}: conflito no PR #{pr} ({staging} → {production}) virou o job #{job['id']}")
    assert _start is not None
    _start(job["id"])
    return job["id"]
