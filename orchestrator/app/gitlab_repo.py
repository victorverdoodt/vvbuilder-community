"""Repositório de código no GitLab (gitlab.com ou self-managed): o job clona, trabalha e entrega um merge request, como
faz com o PR no GitHub.

Roadmap, "Entrada pelo Jira Cloud, Linear e GitLab": faltava o GitLab como repositório de código (clone, MR). A conexão é
a mesma das issues do GitLab (trackers.py: endereço em config, token de acesso pessoal, de grupo ou de projeto com o
escopo api, cifrado em secret). O token também clona e envia a branch: vai ao worker só na resposta do claim, num
cabeçalho do git (usuário oauth2), como o token de instalação do GitHub.

    POST /api/repos/gitlab   cadastra {connection_id, projeto: "grupo/subgrupo/projeto", issues_label?, vvpost_*?,
                             client?}; confere o projeto na API e liga as issues com a etiqueta (fonte gitlab_issues)

A entrega abre o merge request da branch do job para a principal, com "Closes #N" quando a issue é do mesmo projeto, e o
comentário vai na issue. O que ainda é só do GitHub (a esteira em arquivo, o deploy, a continuação por comentário no PR,
o merge pelo VVBuilder nos projetos) recusa ou ignora o repositório do GitLab.
"""

from __future__ import annotations

import urllib.parse

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import clients, db, trackers

router = APIRouter()


def _conexao(connection_id: int) -> tuple[dict, dict]:
    kind, config, secret = trackers.connection(connection_id)
    if kind != "gitlab":
        raise trackers.TrackerError(f"A conexão {connection_id} não é do GitLab.")
    return config, secret


def _api(connection_id: int, method: str, path: str, body=None):
    config, secret = _conexao(connection_id)
    return trackers._gitlab(config, secret, method, path, body)


def _id(projeto: str) -> str:
    return urllib.parse.quote(projeto, safe="")


def token(repo: dict) -> str:
    return _conexao(repo["connection_id"])[1]["token"]


def abrir_mr(repo: dict, branch: str, base: str, titulo: str, corpo: str) -> dict:
    """Abre o merge request da branch do job; o job retomado reaproveita o que está aberto para a mesma branch."""
    caminho = f"/projects/{_id(repo['full_name'])}/merge_requests"
    try:
        return _api(repo["connection_id"], "POST", caminho, {"source_branch": branch, "target_branch": base, "title": titulo,
                                                             "description": corpo, "remove_source_branch": True})
    except trackers.TrackerError as e:
        if " 409" not in str(e):
            raise
        aberto = _api(repo["connection_id"], "GET", f"{caminho}?state=opened&source_branch={urllib.parse.quote(branch)}") or []
        if aberto:
            return aberto[0]
        raise


def fecha(ticket: dict, repo: dict) -> str:
    """O "Closes #N" do merge request quando a issue de origem é do mesmo projeto (o GitLab fecha no merge na principal)."""
    projeto, _, iid = str(ticket.get("external_id") or "").rpartition("#")
    return f"\n\nCloses #{iid}" if ticket.get("kind") == "gitlab_issues" and projeto == repo["full_name"] and iid.isdigit() else ""


def corpo(texto: str, entrega: dict, ticket: dict, repo: dict) -> str:
    """O corpo do PR com as capturas pelo endereço do GitLab (/-/raw/) e o "Closes" da issue."""
    shots = entrega.get("screenshots") or {}
    partes = [f"**{f.get('descricao') or f['nome']}**\n\n![{f['nome']}]({repo.get('html_url')}/-/raw/{shots['commit']}/{f['path']})"
              for f in shots.get("files") or []]
    return texto + ("\n\n**Evidências visuais**\n\n" + "\n\n".join(partes) if partes else "") + fecha(ticket, repo)


class RepoGitlab(BaseModel):
    connection_id: int
    projeto: str = Field(pattern=r"^[\w.-]+(/[\w.-]+)+$", max_length=200, examples=["acme/api"])
    vvpost_project: str | None = Field(default=None, max_length=100)
    vvpost_workspace: str = Field(default="vvpost", max_length=200)
    vvpost_environment: str = Field(default="vvbuilder", max_length=100)
    issues_label: str | None = Field(default="vvbuilder", max_length=50)
    client: str | None = Field(default=None, max_length=41)


@router.post("/api/repos/gitlab", status_code=201)
def cadastrar_gitlab(body: RepoGitlab):
    """Cadastra um projeto do GitLab como repositório de código: confere na API que o token o vê e pode escrever."""
    try:
        p = _api(body.connection_id, "GET", f"/projects/{_id(body.projeto)}")
    except trackers.TrackerError as e:
        raise HTTPException(400, f"O GitLab não mostrou {body.projeto} para este token: {e}") from None
    nivel = max(int(((p.get("permissions") or {}).get(k) or {}).get("access_level") or 0) for k in ("project_access", "group_access"))
    if nivel and nivel < 30:
        raise HTTPException(400, f"O token só lê {body.projeto}: o VVBuilder envia branches e abre merge requests (Developer ou acima).")
    full = p.get("path_with_namespace") or body.projeto
    conn = db.one("SELECT client_id FROM connections WHERE id = %s", body.connection_id)
    cliente = clients.resolve(body.client) if body.client else (conn or {}).get("client_id")
    row = db.one("""INSERT INTO repos (name, kind, connection_id, full_name, clone_url, html_url, default_branch, vvpost_project,
                                       vvpost_workspace, vvpost_environment, client_id)
                    VALUES (%s, 'gitlab', %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (name) DO NOTHING RETURNING id""",
                 full, body.connection_id, full, p["http_url_to_repo"], p.get("web_url"), p.get("default_branch") or "main",
                 body.vvpost_project or full.split("/")[-1], body.vvpost_workspace, body.vvpost_environment, cliente)
    if row is None:
        raise HTTPException(409, f"{full} já está cadastrado.")
    if body.issues_label is not None:
        db.q("INSERT INTO ticket_sources (kind, repo_id, config, connection_id) VALUES ('gitlab_issues', %s, %s, %s)",
             row["id"], db.j({"label": body.issues_label, "project": full}), body.connection_id)
    db.log("connections", f"repositório {full} (GitLab) cadastrado"
           + (f", issues com a etiqueta '{body.issues_label}' viram jobs" if body.issues_label is not None else ""))
    return {"id": row["id"], "name": full, "default_branch": p.get("default_branch") or "main"}


def repo_para_worker(r: dict) -> dict:
    """O que o worker recebe além do comum: o token e o usuário do git (oauth2, como o GitLab pede ao token)."""
    return {"token": token(r), "auth_user": "oauth2"}

