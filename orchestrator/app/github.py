"""Conexão com o GitHub por botão: um GitHub App do próprio cliente, criado e instalado no navegador.

1. "Conectar GitHub" manda um manifesto para o GitHub (fluxo de manifesto de GitHub App). O cliente
   confirma lá; o GitHub volta para /api/connections/github/created com um código, que esta API
   troca pela chave privada do app. Ninguém copia token nem segredo.
2. "Instalar" abre a página de instalação do app, onde o cliente escolhe os repositórios. O GitHub
   volta para /api/connections/github/installed com o installation_id.
3. O VVBuilder pede tokens de instalação de 1 hora, só do repositório do passo, quando precisa:
   listar repositórios e issues, comentar, abrir o PR, e o clone/push do worker (o token vai na
   resposta do claim e nunca é gravado).

4. Webhooks (hooks.py): com endereço público, o app nasce com o webhook ligado (eventos Issues e Push) e a issue com a
   etiqueta vira job no mesmo segundo, sem esperar a consulta periódica, que passa a ser só a rede de segurança. Num app
   criado antes, sem webhook, "Ligar webhooks" em Conexões grava o endereço e um segredo novo no app pela API
   (PATCH /app/hook/config); falta marcar Active e os eventos na página do app, que a API do GitHub não muda.

GITHUB_URL e GITHUB_API_URL apontam para o GitHub Enterprise Server ou para o GitHub simulado
de desenvolvimento; GITHUB_BROWSER_URL é o endereço que o navegador usa, quando diferente.
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
import re
import secrets as _secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

import jwt
from cryptography.fernet import Fernet

from . import db

GITHUB_URL = os.environ.get("GITHUB_URL", "https://github.com").rstrip("/")
GITHUB_BROWSER_URL = os.environ.get("GITHUB_BROWSER_URL", GITHUB_URL).rstrip("/")
GITHUB_API_URL = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
PUBLIC_URL = os.environ.get("VVBUILDER_PUBLIC_URL", "http://localhost:8090").rstrip("/")

# Webhooks do app: "auto" liga quando o VVBUILDER_PUBLIC_URL é público (o GitHub não chega em localhost nem em rede
# privada); "on" e "off" forçam.
WEBHOOKS = os.environ.get("VVBUILDER_GITHUB_WEBHOOKS", "auto").strip().lower()
# issue_comment e as revisões do PR: a conversa na issue e no PR do job chega ao job (conversa.py).
EVENTS = ["issues", "push", "issue_comment", "pull_request_review", "pull_request_review_comment"]
HOOK_URL = f"{PUBLIC_URL}/api/hooks/github"

# actions: disparar o workflow do repositório no deploy pelo GitHub Actions (deploy_actions.py).
PERMISSIONS = {"contents": "write", "pull_requests": "write", "issues": "write", "actions": "write", "metadata": "read"}

_key = os.environ.get("VVBUILDER_SECRET_KEY", "")
_fernet = Fernet(base64.urlsafe_b64encode(hashlib.sha256(_key.encode()).digest())) if _key else None


class GitHubError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def seal(value: dict) -> bytes:
    if _fernet is None:
        raise GitHubError("Defina VVBUILDER_SECRET_KEY no .env: é a chave que cifra as credenciais das conexões no banco.")
    return _fernet.encrypt(json.dumps(value).encode())


def unseal(blob: bytes | memoryview | None) -> dict:
    if not blob:
        return {}
    if _fernet is None:
        raise GitHubError("VVBUILDER_SECRET_KEY não está definida.")
    return json.loads(_fernet.decrypt(bytes(blob)))


def call(method: str, path: str, token: str | None = None, body: Any = None, bearer_kind: str = "token") -> Any:
    url = path if path.startswith("http") else f"{GITHUB_API_URL}{path}"
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "vvbuilder"}
    if token:
        headers["Authorization"] = f"{'Bearer' if bearer_kind == 'jwt' else 'token'} {token}"
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            raw = res.read().decode()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:400]
        raise GitHubError(f"GitHub respondeu {e.code} em {method} {path}: {detail}", e.code) from None
    except urllib.error.URLError as e:
        raise GitHubError(f"GitHub inacessível ({url}): {e.reason}") from None


# ---------------------------------------------------------------- criação do app (manifesto)

def public_url_reachable(url: str = PUBLIC_URL) -> bool:
    """O GitHub consegue entregar um webhook neste endereço? Não em localhost, .local, nome sem ponto nem IP privado."""
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    if not host or host == "localhost" or host.endswith((".localhost", ".local", ".internal")) or "." not in host and ":" not in host:
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return True
    return not (ip.is_private or ip.is_loopback or ip.is_link_local)


def webhooks_on() -> bool:
    return WEBHOOKS == "on" or (WEBHOOKS == "auto" and public_url_reachable())


def manifest(connection_id: int, name: str) -> dict:
    return {
        "name": name,
        "url": PUBLIC_URL,
        "redirect_url": f"{PUBLIC_URL}/api/connections/github/created",
        "setup_url": f"{PUBLIC_URL}/api/connections/github/installed?connection={connection_id}",
        "setup_on_update": True,
        "public": False,
        "default_permissions": PERMISSIONS,
        # Sem endereço público os eventos não chegam; o VVBuilder lê as issues e as branches por consulta periódica.
        "default_events": EVENTS if webhooks_on() else [],
        "hook_attributes": {"url": HOOK_URL, "active": webhooks_on()},
    }


ROLE_HINT = ("Só quem é owner ou GitHub App manager da organização cria um app nela; um membro comum acaba criando o app "
             "na conta pessoal. Confira o seu papel em {people} ou peça a um owner o papel de GitHub App manager "
             "(Settings, Developer settings, GitHub Apps, Management, na organização).")


def check_org(org: str) -> str:
    """Confere a organização antes de criar o app: devolve o login com a grafia do GitHub. Erro para nome que não existe
    ou que é conta pessoal; GitHub fora do ar ou sem cota de consulta não impede (o dono é conferido na volta)."""
    q = urllib.parse.quote(org)
    try:
        found = call("GET", f"/orgs/{q}")
    except GitHubError as e:
        if e.status != 404:
            return org
        try:
            call("GET", f"/users/{q}")
        except GitHubError as u:
            if u.status == 404:
                raise GitHubError(f"A organização {org} não existe no GitHub. Confira o nome (o que aparece em github.com/<nome>).") from None
            return org
        raise GitHubError(f"{org} é uma conta pessoal, não uma organização. Para criar o app nessa conta, deixe Organização "
                          "vazio e entre no GitHub com ela.") from None
    return found.get("login") or org


def people_url(org: str) -> str:
    return f"{GITHUB_BROWSER_URL}/orgs/{urllib.parse.quote(org)}/people"


def wrong_owner(config: dict, org: str) -> str | None:
    """O app criado ficou fora da organização pedida? Devolve o que fazer (o GitHub cria na conta pessoal de quem não tem
    o papel na organização, sem avisar)."""
    owner = config.get("owner") or ""
    if not org or owner.lower() == org.lower():
        return None
    settings = f"{GITHUB_BROWSER_URL}/settings/apps/{urllib.parse.quote(config.get('slug') or '')}/advanced"
    return (f"O app {config.get('slug')} nasceu na conta {owner or '?'}, não na organização {org}. "
            + ROLE_HINT.format(people=people_url(org))
            + f" Depois, apague este app em {settings} (ou transfira para {org} na mesma página) e conecte de novo.")


def create_url(org: str | None, state: str) -> str:
    base = f"{GITHUB_BROWSER_URL}/organizations/{urllib.parse.quote(org)}/settings/apps/new" if org else f"{GITHUB_BROWSER_URL}/settings/apps/new"
    return f"{base}?state={urllib.parse.quote(state)}"


def convert(code: str) -> tuple[dict, dict]:
    """Troca o código do manifesto pelo app criado: (config pública, segredos)."""
    app = call("POST", f"/app-manifests/{urllib.parse.quote(code)}/conversions")
    config = {"app_id": app["id"], "slug": app["slug"], "html_url": app.get("html_url"), "owner": (app.get("owner") or {}).get("login"),
              "client_id": app.get("client_id")}
    secrets = {"pem": app["pem"], "client_secret": app.get("client_secret"), "webhook_secret": app.get("webhook_secret")}
    return config, secrets


def install_url(config: dict) -> str:
    html = config.get("html_url") or f"{GITHUB_URL}/apps/{config['slug']}"
    # O html_url vem do GitHub com o endereço que ele conhece; o navegador usa o dele.
    if GITHUB_BROWSER_URL != GITHUB_URL and html.startswith(GITHUB_URL):
        html = GITHUB_BROWSER_URL + html[len(GITHUB_URL):]
    return f"{html}/installations/new"


def settings_url(config: dict) -> str:
    """Página do app no GitHub (onde se marca o webhook como ativo e os eventos)."""
    slug = urllib.parse.quote(config.get("slug") or "")
    owner = config.get("org")
    return f"{GITHUB_BROWSER_URL}/organizations/{urllib.parse.quote(owner)}/settings/apps/{slug}" if owner else f"{GITHUB_BROWSER_URL}/settings/apps/{slug}"


def set_hook(connection_id: int, rotate: bool = False) -> dict:
    """Grava no app o endereço do webhook e o segredo (gera um se não houver, ou com rotate). Devolve a config do hook."""
    row = db.one("SELECT config, secret FROM connections WHERE id = %s AND kind = 'github'", connection_id)
    if row is None:
        raise GitHubError(f"Conexão {connection_id} não existe.")
    config, secrets = row["config"], unseal(row["secret"])
    if not config.get("app_id") or not secrets.get("pem"):
        raise GitHubError("O app ainda não foi criado: conecte o GitHub primeiro.")
    if rotate or not secrets.get("webhook_secret"):
        secrets["webhook_secret"] = _secrets.token_hex(32)
    hook = call("PATCH", "/app/hook/config", app_jwt(config, secrets),
                {"url": HOOK_URL, "content_type": "json", "secret": secrets["webhook_secret"], "insecure_ssl": "0"}, bearer_kind="jwt")
    db.q("UPDATE connections SET secret = %s, config = config || %s WHERE id = %s", seal(secrets),
         db.j({"webhook_url": HOOK_URL, "webhook_set_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}), connection_id)
    return hook or {}


# ---------------------------------------------------------------- tokens

_cache: dict[tuple[int, str], tuple[float, str]] = {}


def app_jwt(config: dict, secrets: dict) -> str:
    now = int(time.time())
    return jwt.encode({"iat": now - 60, "exp": now + 540, "iss": str(config["app_id"])}, secrets["pem"], algorithm="RS256")


def connection(connection_id: int) -> tuple[dict, dict]:
    row = db.one("SELECT config, secret FROM connections WHERE id = %s AND kind = 'github'", connection_id)
    if row is None:
        raise GitHubError(f"Conexão {connection_id} não existe.")
    return row["config"], unseal(row["secret"])


TOKEN_FOLGA_S = 2400


def installation_token(connection_id: int, repo: str | None = None) -> str:
    """Token de instalação de 1 hora; com repo, só daquele repositório (owner/nome)."""
    key = (connection_id, repo or "*")
    hit = _cache.get(key)
    # O token vai no claim e serve ao passo inteiro, inclusive depois de esperar o preparo do repositório (o plan do job
    # 420 do DW3 esperou 12 min o Ghidra e o fetch da principal caiu com o token de 5 min de vida que o cache deu).
    if hit and hit[0] - TOKEN_FOLGA_S > time.time():
        return hit[1]
    config, secrets = connection(connection_id)
    if not config.get("installation_id"):
        raise GitHubError("O app ainda não foi instalado: use Instalar no GitHub na aba Conexões.")
    body = {"repositories": [repo.split("/", 1)[1]]} if repo else None
    r = call("POST", f"/app/installations/{config['installation_id']}/access_tokens", app_jwt(config, secrets), body, bearer_kind="jwt")
    expires = time.time() + 3600
    try:
        from datetime import datetime

        expires = datetime.fromisoformat(r["expires_at"].replace("Z", "+00:00")).timestamp()
    except Exception:
        pass
    _cache[key] = (expires, r["token"])
    return r["token"]


def installation(connection_id: int) -> dict:
    config, secrets = connection(connection_id)
    return call("GET", f"/app/installations/{config['installation_id']}", app_jwt(config, secrets), bearer_kind="jwt")


# ---------------------------------------------------------------- API usada pelo VVBuilder

def repositories(connection_id: int) -> list[dict]:
    token = installation_token(connection_id)
    out: list[dict] = []
    for page in range(1, 11):
        r = call("GET", f"/installation/repositories?per_page=100&page={page}", token)
        repos = r.get("repositories", [])
        out += [{"full_name": x["full_name"], "clone_url": x["clone_url"], "html_url": x.get("html_url"), "default_branch": x.get("default_branch") or "main",
                 "private": x.get("private", True)} for x in repos]
        if len(repos) < 100:
            break
    return out


def open_issues(connection_id: int, repo: str, label: str | None) -> list[dict]:
    token = installation_token(connection_id, repo)
    qs = "state=open&per_page=50" + (f"&labels={urllib.parse.quote(label)}" if label else "")
    return [i for i in call("GET", f"/repos/{repo}/issues?{qs}", token) if "pull_request" not in i]


def comment(connection_id: int, repo: str, number: int, text: str) -> None:
    call("POST", f"/repos/{repo}/issues/{number}/comments", installation_token(connection_id, repo), {"body": text})


def close_issue(connection_id: int, repo: str, number: int) -> None:
    call("PATCH", f"/repos/{repo}/issues/{number}", installation_token(connection_id, repo), {"state": "closed", "state_reason": "completed"})


# "Closes #12", "fixes #12", "resolved #12": as palavras com que o GitHub liga um PR à issue que ele fecha.
_FECHA = r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s+#{}\b"


def pr_que_fecha(connection_id: int, repo: str, number: int) -> dict | None:
    """O PR aberto por uma pessoa (não bot, não o app) que fecha a issue `number`, pelo título ou corpo; ou None."""
    token = installation_token(connection_id, repo)
    pattern = re.compile(_FECHA.format(number), re.IGNORECASE)
    for pr in call("GET", f"/repos/{repo}/pulls?state=open&per_page=100", token) or []:
        user = pr.get("user") or {}
        login = str(user.get("login") or "")
        if user.get("type") == "Bot" or login.endswith("[bot]"):
            continue
        if pattern.search(f"{pr.get('title') or ''}\n{pr.get('body') or ''}"):
            return {"number": pr.get("number"), "url": pr.get("html_url"), "author": login}
    return None


def pull_request(connection_id: int, repo: str, number: int) -> dict:
    return call("GET", f"/repos/{repo}/pulls/{number}", installation_token(connection_id, repo))


def close_pull_request(connection_id: int, repo: str, number: int) -> None:
    call("PATCH", f"/repos/{repo}/pulls/{number}", installation_token(connection_id, repo), {"state": "closed"})


def open_pull_request(connection_id: int, repo: str, head: str, base: str, title: str, body: str) -> dict:
    token = installation_token(connection_id, repo)
    try:
        return call("POST", f"/repos/{repo}/pulls", token, {"title": title, "head": head, "base": base, "body": body, "draft": False})
    except GitHubError as e:
        if "422" not in str(e):
            raise
        # O PR já existe (job retomado): devolve o aberto para o mesmo branch.
        owner = repo.split("/")[0]
        found = call("GET", f"/repos/{repo}/pulls?head={urllib.parse.quote(f'{owner}:{head}')}&state=open", token)
        if found:
            return found[0]
        raise


def create_issue(connection_id: int, repo: str, title: str, body: str, labels: list[str]) -> dict:
    return call("POST", f"/repos/{repo}/issues", installation_token(connection_id, repo), {"title": title, "body": body, "labels": labels})


def transitorio(e: Exception) -> bool:
    """Erro do GitHub que passa sozinho: 5xx ou sem resposta (timeout, rede). 4xx (conflito, permissão) não."""
    return isinstance(e, GitHubError) and (e.status is None or e.status >= 500)


# Esperas entre as tentativas do merge quando o GitHub responde 5xx ou não responde, em segundos. O merge do DW3 que
# falhou num 502 virava falha do item e um job novo do zero.
ESPERAS_MERGE = [10.0, 30.0, 90.0]
_dormir = time.sleep


def merge_pull_request(connection_id: int, repo: str, number: int, title: str, method: str = "squash",
                       esperas: list[float] | None = None) -> dict:
    """Junta o PR. Um PR que já entrou (job retomado depois da entrega) devolve o commit do merge, sem erro. Num 5xx
    ou sem resposta, tenta de novo depois de cada espera de ESPERAS_MERGE, relendo o PR antes: o merge pode ter entrado
    apesar do 502 (devolve como já juntado) e um PR fechado não se junta (erro 422, que não é transitório). Esgotadas
    as esperas, o último erro sobe (transitorio(e) diz se é da máquina)."""
    esperas = ESPERAS_MERGE if esperas is None else esperas
    token = installation_token(connection_id, repo)
    for i in range(len(esperas) + 1):
        try:
            pr = call("GET", f"/repos/{repo}/pulls/{number}", token)
            if pr.get("merged"):
                return {"sha": pr.get("merge_commit_sha"), "merged": True, "already": True}
            if i and pr.get("state") == "closed":
                raise GitHubError(f"O PR #{number} de {repo} foi fechado sem merge.", 422)
            return call("PUT", f"/repos/{repo}/pulls/{number}/merge", token, {"merge_method": method, "commit_title": title})
        except GitHubError as e:
            if not transitorio(e) or i == len(esperas):
                raise
            _dormir(esperas[i])
    raise AssertionError("inalcançável")
