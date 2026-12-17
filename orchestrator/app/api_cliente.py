"""As rotas da configuração do cliente: conexões do GitHub, repositórios, fontes de tickets, ajustes e logs."""

from __future__ import annotations

import re
import secrets

from fastapi import APIRouter, HTTPException
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from . import clients, db, extensoes, github, mecanismos, roteador, tickets, trackers
from . import conducao

router = APIRouter()


def bad(e: Exception) -> HTTPException:
    return HTTPException(502 if isinstance(e, github.GitHubError) else 400, str(e))


@router.get("/api/connections")
def list_connections():
    rows = db.q("SELECT n.id, n.kind, n.name, n.config, n.status, n.created_at, c.name AS client FROM connections n LEFT JOIN clients c ON c.id = n.client_id ORDER BY n.id")
    for r in rows:
        if r["kind"] == "github" and r["config"].get("slug") and r["status"] != "error":
            r["install_url"] = github.install_url(r["config"])
            r["settings_url"] = github.settings_url(r["config"])
    return rows


class GitHubConnect(BaseModel):
    name: str = Field(min_length=3, max_length=34, pattern=r"^[A-Za-z0-9][A-Za-z0-9 ._-]*$")
    org: str | None = Field(default=None, max_length=100)
    # Cliente dono do GitHub App (clients.py); os repositórios adicionados por ele vêm para o mesmo cliente.
    client: str | None = Field(default=None, max_length=41)


@router.post("/api/connections/github")
def connect_github(body: GitHubConnect):
    """Começa a criação do GitHub App: o painel envia o manifesto ao GitHub num formulário."""
    state = secrets.token_urlsafe(24)
    client_id = clients.resolve(body.client)
    org = (body.org or "").strip() or None
    if org:
        # Nome errado ou conta pessoal no campo Organização: recusa antes de mandar a pessoa ao GitHub.
        try:
            org = github.check_org(org)
        except github.GitHubError as e:
            raise HTTPException(400, str(e)) from None
    row = db.one("INSERT INTO connections (kind, name, config, status, state, client_id) VALUES ('github', %s, %s, 'creating', %s, %s) RETURNING id",
                 body.name, db.j({"org": org} if org else {}), state, client_id)
    assert row is not None
    return {"id": row["id"], "action": github.create_url(org, state), "manifest": github.manifest(row["id"], body.name)}


@router.get("/api/connections/github/created")
def github_created(code: str, state: str):
    row = db.one("SELECT id, config FROM connections WHERE state = %s AND status = 'creating'", state)
    if row is None:
        raise HTTPException(400, "Pedido de conexão desconhecido ou já usado. Comece de novo na aba Conexões.")
    try:
        config, secret = github.convert(code)
    except Exception as e:
        db.q("UPDATE connections SET status = 'error', config = config || %s WHERE id = %s", db.j({"error": str(e)}), row["id"])
        db.log("connections", f"GitHub App não foi criado: {e}", "error")
        return RedirectResponse("/#conexoes", 303)
    wrong = github.wrong_owner(config, row["config"].get("org") or "")
    if wrong:
        # Fica registrado (com a chave, cifrada) só para o painel mostrar o que fazer; não segue para a instalação.
        db.q("UPDATE connections SET config = config || %s, secret = %s, status = 'error', state = NULL WHERE id = %s",
             db.j({**config, "error": wrong}), github.seal(secret), row["id"])
        db.log("connections", wrong, "error")
        return RedirectResponse("/#conexoes", 303)
    db.q("UPDATE connections SET config = config || %s, secret = %s, status = 'created', state = NULL WHERE id = %s", db.j(config), github.seal(secret), row["id"])
    db.log("connections", f"GitHub App {config['slug']} criado (id {config['app_id']}); falta instalar nos repositórios")
    if github.webhooks_on() and not secret.get("webhook_secret"):
        # O app nasceu com o webhook ligado, mas sem segredo: grava um, senão as entregas não teriam como ser conferidas.
        try:
            github.set_hook(row["id"])
        except Exception as e:
            db.log("connections", f"GitHub App {config['slug']}: o segredo do webhook não foi gravado ({e}); use Ligar webhooks em Conexões", "warn")
    return RedirectResponse(github.install_url(config), 303)


@router.get("/api/connections/github/installed")
def github_installed(connection: int, installation_id: int, setup_action: str = "install"):
    row = db.one("SELECT id, config FROM connections WHERE id = %s AND kind = 'github'", connection)
    if row is None:
        raise HTTPException(404)
    db.q("UPDATE connections SET config = config || %s, status = 'ready' WHERE id = %s", db.j({"installation_id": installation_id}), connection)
    try:
        inst = github.installation(connection)
        account = (inst.get("account") or {}).get("login")
        db.q("UPDATE connections SET config = config || %s WHERE id = %s", db.j({"account": account, "repository_selection": inst.get("repository_selection")}), connection)
    except Exception as e:
        db.log("connections", f"instalação {installation_id}: não leu os detalhes: {e}", "warn")
    db.log("connections", f"GitHub App {row['config'].get('slug')} instalado ({setup_action}, instalação {installation_id})")
    return RedirectResponse(f"/?conexao={connection}#repositorios", 303)


@router.get("/api/connections/{connection_id}/repositories")
def connection_repositories(connection_id: int):
    try:
        available = github.repositories(connection_id)
    except Exception as e:
        raise bad(e)
    added = {r["full_name"] for r in db.q("SELECT full_name FROM repos WHERE connection_id = %s", connection_id)}
    return [{**r, "added": r["full_name"] in added} for r in available]


class HookInput(BaseModel):
    rotate: bool = False


@router.post("/api/connections/{connection_id}/webhook")
def connection_webhook(connection_id: int, body: HookInput | None = None):
    """Liga os webhooks num app que nasceu sem eles: grava o endereço e um segredo novo pela API do GitHub. A API não
    marca o webhook como ativo nem assina os eventos: isso fica na página do app (settings_url)."""
    kind = (db.one("SELECT kind FROM connections WHERE id = %s", connection_id) or {}).get("kind")
    if kind in trackers.KINDS:
        # Jira, Linear e GitLab: o webhook é criado lá; aqui sai o endereço e um segredo novo para colar.
        return trackers.rotate_hook(connection_id)
    try:
        hook = github.set_hook(connection_id, rotate=bool(body and body.rotate))
    except Exception as e:
        raise bad(e)
    row = db.one("SELECT config FROM connections WHERE id = %s", connection_id)
    assert row is not None
    db.log("connections", f"webhook do app {row['config'].get('slug')} apontado para {github.HOOK_URL}")
    return {"url": hook.get("url") or github.HOOK_URL, "settings_url": github.settings_url(row["config"]), "events": github.EVENTS,
            "reachable": github.public_url_reachable(),
            "next": "Na página do app no GitHub, em Webhook, marque Active; em Permissions & events, assine Issues e Push e salve. "
                    "O GitHub manda um ping e a conexão passa a mostrar \"recebendo eventos\"."}


@router.delete("/api/connections/{connection_id}")
def delete_connection(connection_id: int):
    db.q("DELETE FROM connections WHERE id = %s", connection_id)
    db.log("connections", f"conexão {connection_id} removida (o app continua no GitHub até ser desinstalado lá)")
    return {"ok": True}


@router.get("/api/repos")
def list_repos():
    return db.q("""SELECT r.*, c.name AS connection_name, k.name AS client,
                   (SELECT count(*) FROM jobs j WHERE j.repo = r.name) AS jobs,
                   (SELECT count(*) FROM ticket_sources s WHERE s.repo_id = r.id) AS sources
                   FROM repos r LEFT JOIN connections c ON c.id = r.connection_id LEFT JOIN clients k ON k.id = r.client_id
                   WHERE r.kind NOT IN ('bench', 'externo') ORDER BY r.name""")


class RepoInput(BaseModel):
    connection_id: int
    full_name: str = Field(pattern=r"^[\w.-]+/[\w.-]+$")
    vvpost_project: str | None = Field(default=None, max_length=100)
    vvpost_workspace: str = Field(default="vvpost", max_length=200)
    vvpost_environment: str = Field(default="vvbuilder", max_length=100)
    issues_label: str | None = Field(default="vvbuilder", max_length=50)
    # Cliente do repositório (clients.py); sem ele, o da conexão.
    client: str | None = Field(default=None, max_length=41)


@router.post("/api/repos", status_code=201)
def add_repo(body: RepoInput):
    try:
        found = next((r for r in github.repositories(body.connection_id) if r["full_name"] == body.full_name), None)
    except Exception as e:
        raise bad(e)
    if found is None:
        raise HTTPException(400, f"O app não tem acesso a {body.full_name}: inclua o repositório na instalação.")
    conn = db.one("SELECT client_id FROM connections WHERE id = %s", body.connection_id)
    client_id = clients.resolve(body.client) if body.client else (conn or {}).get("client_id")
    row = db.one("""INSERT INTO repos (name, kind, connection_id, full_name, clone_url, html_url, default_branch, vvpost_project, vvpost_workspace, vvpost_environment, client_id)
                    VALUES (%s, 'github', %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (name) DO NOTHING RETURNING id""",
                 body.full_name, body.connection_id, body.full_name, found["clone_url"], found["html_url"], found["default_branch"],
                 body.vvpost_project or body.full_name.split("/")[1], body.vvpost_workspace, body.vvpost_environment, client_id)
    if row is None:
        raise HTTPException(409, f"{body.full_name} já está cadastrado.")
    if body.issues_label is not None:
        db.q("INSERT INTO ticket_sources (kind, repo_id, config) VALUES ('github_issues', %s, %s)", row["id"], db.j({"label": body.issues_label}))
    db.log("connections", f"repositório {body.full_name} cadastrado" + (f", issues com a etiqueta '{body.issues_label}' viram jobs" if body.issues_label is not None else ""))
    return {"id": row["id"]}


class RepoPatch(BaseModel):
    vvpost_project: str | None = None
    vvpost_workspace: str | None = None
    vvpost_environment: str | None = None
    # App do VVCloud onde o repositório roda ("" desliga o deploy) e o serviço do template que recebe a imagem.
    vvcloud_app: str | None = Field(default=None, pattern=r"^([a-z][a-z0-9-]{0,40})?$")
    vvcloud_service: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9-]{0,40}$")
    # Branch de onde saem os jobs e para onde vão os PRs (ex.: develop).
    default_branch: str | None = Field(default=None, pattern=r"^[\w./-]{1,100}$")
    # Deploy por branch (pipeline.py): {"staging": "develop", "production": "main"}; {} desliga.
    deploy_branches: dict[str, str] | None = None
    # App de celular (pipeline.py): {"branch": "main", "vvcloud_app": "meu-app"} gera a versão a cada commit na branch,
    # com aprovação no painel do VVCloud quando vvcloud_app vem (sem ele, a tag sai direto); {} desliga.
    mobile_release: dict[str, str] | None = None
    # Cliente do repositório (clients.py; "" tira o cliente). Os jobs que já existem ficam com o cliente de quando nasceram.
    client: str | None = Field(default=None, max_length=41)


@router.patch("/api/repos/{repo_id}")
def patch_repo(repo_id: int, body: RepoPatch):
    fields = {k: v for k, v in body.model_dump().items() if v is not None}
    if "client" in fields:
        fields["client_id"] = clients.resolve(fields.pop("client"))
    if fields.get("vvcloud_app") == "":
        fields["vvcloud_app"] = None
    if "deploy_branches" in fields:
        b = fields["deploy_branches"]
        if set(b) - {"staging", "production"} or any(not v or len(v) > 100 or any(c.isspace() for c in v) for v in b.values()):
            raise HTTPException(400, 'deploy_branches: {"staging": "<branch>", "production": "<branch>"}')
        fields["deploy_branches"] = db.j(b) if b else None
    implantacao = extensoes.pronto().implantacao
    if implantacao is None and {"vvcloud_app", "vvcloud_service", "deploy_branches", "mobile_release"} & set(fields):
        raise HTTPException(400, "Deploy e versão do app precisam de uma extensão de entrega (a do VVCloud).")
    if "mobile_release" in fields:
        m = fields["mobile_release"]
        if set(m) - {"branch", "vvcloud_app", *implantacao.chaves_do_app} or any(not v or len(v) > 100 or any(c.isspace() for c in v) for v in m.values()) \
                or ("vvcloud_app" in m and not re.match(r"^[a-z][a-z0-9-]{0,40}$", m["vvcloud_app"])):
            raise HTTPException(400, 'mobile_release: {"branch": "<branch>", "vvcloud_app": "<app do VVCloud, opcional>", '
                                     '"play_cliente": "<cliente do cofre de lojas>", "play_cofre": "https://<cofre>"}')
        try:
            implantacao.validar_app(m)
        except ValueError as e:
            raise HTTPException(400, str(e))
        fields["mobile_release"] = db.j(m) if m else None
    if fields:
        db.q(f"UPDATE repos SET {', '.join(f'{k} = %s' for k in fields)} WHERE id = %s", *fields.values(), repo_id)
    return {"ok": True}


@router.delete("/api/repos/{repo_id}")
def delete_repo(repo_id: int):
    db.q("DELETE FROM repos WHERE id = %s AND kind <> 'local'", repo_id)
    return {"ok": True}


@router.get("/api/sources")
def list_sources():
    return db.q("""SELECT s.*, r.name AS repo, r.html_url, c.kind AS connection_kind, c.name AS connection_name,
                   (SELECT count(*) FROM tickets t WHERE t.source_id = s.id) AS tickets
                   FROM ticket_sources s JOIN repos r ON r.id = s.repo_id LEFT JOIN connections c ON c.id = s.connection_id ORDER BY s.id""")


class SourceInput(BaseModel):
    repo_id: int
    kind: str = Field(default="github_issues", pattern="^(github_issues|jira|linear|gitlab_issues)$")
    label: str = Field(default="vvbuilder", max_length=50)
    agent: str | None = None
    # Jira, Linear e GitLab: a conexão e de onde vêm os tickets (projeto do Jira ou JQL, time do Linear, projeto do GitLab).
    connection_id: int | None = None
    project: str | None = Field(default=None, max_length=200, pattern=r"^[\w./-]+$")
    team: str | None = Field(default=None, max_length=20, pattern=r"^[A-Za-z0-9_-]+$")
    jql: str | None = Field(default=None, max_length=2000)


@router.post("/api/sources", status_code=201)
def add_source(body: SourceInput):
    repo = db.one("SELECT kind FROM repos WHERE id = %s", body.repo_id)
    if repo is None or repo["kind"] not in ("github", "gitlab") or (repo["kind"] == "gitlab" and body.kind == "github_issues"):
        raise HTTPException(400, "A fonte precisa de um repositório conectado pelo GitHub ou pelo GitLab (as issues do GitHub, só no "
                                 "GitHub): é onde o código muda e o PR ou o merge request abre.")
    config: dict = {"label": body.label, **({"agent": body.agent} if body.agent else {})}
    if body.kind != "github_issues":
        conn = db.one("SELECT kind FROM connections WHERE id = %s", body.connection_id) if body.connection_id else None
        if conn is None or trackers.KINDS.get(conn["kind"]) != body.kind:
            raise HTTPException(400, f"A fonte {body.kind} precisa de uma conexão do mesmo tipo (aba Conexões).")
        if body.kind == "jira" and not (body.project or body.jql):
            raise HTTPException(400, "Jira: informe a chave do projeto (ex.: APP) ou uma JQL.")
        if body.kind == "linear" and not body.team:
            raise HTTPException(400, "Linear: informe a chave do time (ex.: ENG).")
        if body.kind == "gitlab_issues" and not body.project:
            raise HTTPException(400, "GitLab: informe o projeto (grupo/projeto).")
        config |= {k: v for k, v in (("project", body.project), ("team", body.team), ("jql", body.jql)) if v}
    row = db.one("INSERT INTO ticket_sources (kind, repo_id, config, connection_id) VALUES (%s, %s, %s, %s) RETURNING id", body.kind, body.repo_id,
                 db.j(config), body.connection_id if body.kind != "github_issues" else None)
    return row


class SourcePatch(BaseModel):
    enabled: bool | None = None
    label: str | None = Field(default=None, max_length=50)
    agent: str | None = None


@router.patch("/api/sources/{source_id}")
def patch_source(source_id: int, body: SourcePatch):
    if body.enabled is not None:
        db.q("UPDATE ticket_sources SET enabled = %s WHERE id = %s", body.enabled, source_id)
    patch = {k: v for k, v in (("label", body.label), ("agent", body.agent)) if v is not None}
    if patch:
        db.q("UPDATE ticket_sources SET config = config || %s WHERE id = %s", db.j(patch), source_id)
    return {"ok": True}


@router.delete("/api/sources/{source_id}")
def delete_source(source_id: int):
    db.q("DELETE FROM ticket_sources WHERE id = %s", source_id)
    return {"ok": True}


@router.post("/api/sources/poll")
def poll_now():
    tickets.poll_once(lambda job_id: conducao.start(job_id, None), force=True)
    return {"ok": True}


@router.get("/api/tickets")
def list_tickets():
    return db.q("""SELECT t.*, j.status AS job_status, r.name AS repo FROM tickets t
                   JOIN ticket_sources s ON s.id = t.source_id JOIN repos r ON r.id = s.repo_id
                   LEFT JOIN jobs j ON j.id = t.job_id ORDER BY t.id DESC LIMIT 200""")


# O teto das conversas em paralelo (o worker segue o mesmo em vagas_conversa.TETO).
CONVERSAS_TETO = 20


class SettingsInput(BaseModel):
    default_agent: str | None = None
    max_fixes: int | None = Field(default=None, ge=0, le=5)
    require_approval: bool | None = None
    auto_approve_score: int | None = Field(default=None, ge=0, le=101)
    # Tetos dos agentes (budget.py): 0 tira o teto por job. O botão de parar é o POST /api/agents/pause.
    job_budget_usd: float | None = Field(default=None, ge=0)
    agent_max_turns: int | None = Field(default=None, ge=1, le=500)
    # Revisor independente: "auto", "off" ou a CLI (claude-code, codex, gemini, opencode).
    reviewer_agent: str | None = Field(default=None, pattern="^(auto|off|claude-code|codex|gemini|opencode)$")
    # O modelo do Revisor com a CLI acima (graph.reviewer_for); "" volta ao padrão da CLI. No benchmark de 07/11 (Revisor
    # cruzado entre modelos grátis), o painel não tinha como gravá-lo.
    reviewer_model: str | None = Field(default=None, max_length=120)
    # Passo de plano antes do Coder: "sempre" ou "nunca" (graph.plan_step).
    plan_step: str | None = Field(default=None, pattern="^(sempre|nunca)$")
    # Níveis do agente "auto" (roteador.py): {niveis: {simples, media, complexa, maxima: ["cli:modelo"]}, teto}.
    roteador: dict | None = None
    # Mecanismos (mecanismos.py): {"ferramentas", "mapa", "fatos", "guarda", "investigacao"} ligados ou desligados; o que falta fica no padrão
    # (ligado, menos a investigação).
    mecanismos: dict[str, bool] | None = None
    # Job parado (alerta_parado.py): minutos de job rodando sem evento novo até contar como parado (0 desliga essa
    # checagem); tentativas automáticas por job e tipo de parada antes de chamar o dono (0: chama direto); minutos entre elas.
    alerta_sem_evento_min: int | None = Field(default=None, ge=0, le=1440)
    alerta_tentativas_max: int | None = Field(default=None, ge=0, le=5)
    alerta_espaco_min: int | None = Field(default=None, ge=1, le=1440)
    # Sem worker no ar (recuperacao_worker.py): minutos esperando o sinal voltar e pedidos de reinício ao vigia local.
    alerta_worker_espera_min: int | None = Field(default=None, ge=0, le=1440)
    alerta_worker_reinicios_max: int | None = Field(default=None, ge=0, le=5)
    # Conversas do painel respondendo ao mesmo tempo (no total e por máquina); vale no próximo turno, sem reiniciar.
    conversas_em_paralelo: int | None = Field(default=None, ge=1, le=CONVERSAS_TETO)
    # Só o relay opera (relay_modo.py): auto, ligado ou desligado. Também pelo POST /api/relay/modo.
    relay_modo: str | None = Field(default=None, pattern="^(auto|ligado|desligado)$")


@router.get("/api/settings")
def get_settings():
    return db.settings()


@router.put("/api/settings")
def put_settings(body: SettingsInput):
    if body.roteador is not None:
        try:
            body.roteador = roteador.validar(body.roteador)
        except ValueError as e:
            raise HTTPException(400, str(e))
    if body.mecanismos is not None and (unknown := [k for k in body.mecanismos if k not in mecanismos.NOMES]):
        raise HTTPException(400, f"Mecanismo(s) desconhecido(s): {', '.join(unknown)} (use {', '.join(mecanismos.NOMES)})")
    for k, v in body.model_dump().items():
        if v is not None:
            db.q("INSERT INTO settings (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", k, db.j(v))
    db.log("orchestrator", f"regras atualizadas: {db.settings()}")
    return db.settings()


@router.get("/api/logs")
def service_logs(source: str | None = None, level: str | None = None, after: int = 0, limit: int = 500):
    where, args = ["id > %s"], [after]
    if source:
        where.append("source = %s")
        args.append(source)
    if level:
        where.append("level = %s")
        args.append(level)
    rows = db.q(f"SELECT id, at, source, level, text FROM service_logs WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT %s", *args, min(limit, 2000))
    return {"logs": rows[::-1], "sources": [r["source"] for r in db.q("SELECT DISTINCT source FROM service_logs ORDER BY source")]}
