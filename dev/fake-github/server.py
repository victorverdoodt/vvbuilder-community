"""GitHub simulado, só para desenvolvimento e teste do VVBuilder de ponta a ponta sem conta no GitHub.

Faz o mínimo que o VVBuilder usa, com as mesmas URLs e formatos do GitHub (estilo GitHub Enterprise
Server, com a API em /api/v3):

- criação de GitHub App por manifesto (página de confirmação + conversão do código em app e chave);
- instalação do app (página + redirecionamento para o setup_url com installation_id);
- tokens de instalação, repositórios da instalação, issues, comentários e pull requests;
- Git por HTTP (git http-backend) com o token de instalação no Basic auth, como no github.com;
- páginas simples de issue e PR para ver o que o VVBuilder fez;
- webhook do app (manifesto ou PATCH /app/hook/config): ping ao ligar e issues "opened" assinados com o segredo;
  FAKE_GITHUB_HOOK_BASE troca o começo do endereço (o localhost do navegador vira o nome do orquestrador na rede).

Não verifica a assinatura do JWT do app (só o emissor); o resto é verificado como no GitHub.
Estado em memória, com o repositório acme/demo-api e duas issues de exemplo semeados na subida.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("PORT", "8095"))
WEB = os.environ.get("FAKE_GITHUB_WEB", f"http://localhost:{PORT}").rstrip("/")
INTERNAL = os.environ.get("FAKE_GITHUB_INTERNAL", f"http://localhost:{PORT}").rstrip("/")
HOOK_BASE = os.environ.get("FAKE_GITHUB_HOOK_BASE", "").rstrip("/")
ROOT = os.environ.get("FAKE_GITHUB_DATA", "/tmp/fake-github")
SAMPLES = os.environ.get("VVBUILDER_SAMPLES", "/opt/vvbuilder/samples")
OWNER = "acme"
# Organizações e contas pessoais que o GET /orgs e o GET /users conhecem. O app criado é sempre de OWNER, então pedir
# outra organização daqui simula quem não tem o papel nela (o GitHub cria o app na conta pessoal).
ORGS = {OWNER, *os.environ.get("FAKE_GITHUB_ORGS", "").split()}
USERS = {"dev", *os.environ.get("FAKE_GITHUB_USERS", "").split()}

lock = threading.Lock()
pending: dict[str, dict] = {}       # código do manifesto -> manifesto
apps: dict[int, dict] = {}          # id -> app
installations: dict[int, dict] = {}  # id -> {app_id, account}
tokens: dict[str, dict] = {}        # token -> {installation, repos, expires}
repos: dict[str, dict] = {}         # owner/nome -> repo
issues: dict[str, list] = {}        # owner/nome -> [issue]
pulls: dict[str, list] = {}         # owner/nome -> [pr]
counter = {"app": 100, "inst": 500, "repo": 900}


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def git(*args: str, cwd: str | None = None) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
                          env={**os.environ, "GIT_AUTHOR_NAME": "Acme", "GIT_AUTHOR_EMAIL": "dev@acme.test", "GIT_COMMITTER_NAME": "Acme", "GIT_COMMITTER_EMAIL": "dev@acme.test"}).stdout


def seed() -> None:
    shutil.rmtree(ROOT, ignore_errors=True)
    os.makedirs(f"{ROOT}/git/{OWNER}", exist_ok=True)
    src = f"{SAMPLES}/demo-api"
    tmp = f"{ROOT}/seed"
    shutil.copytree(src, tmp, ignore=shutil.ignore_patterns("node_modules", ".vvbuilder"))
    git("init", "-q", "-b", "main", cwd=tmp)
    git("add", "-A", cwd=tmp)
    git("commit", "-q", "-m", "Estado inicial", cwd=tmp)
    bare = f"{ROOT}/git/{OWNER}/demo-api.git"
    git("clone", "-q", "--bare", tmp, bare)
    git("config", "http.receivepack", "true", cwd=bare)
    shutil.rmtree(tmp)
    add_repo(f"{OWNER}/demo-api")
    add_issue(f"{OWNER}/demo-api", "Consultar um pedido pelo id", (
        "Precisamos de `GET /pedidos/{id}` na API de pedidos.\n\n"
        "- Mesmo token das outras rotas (Bearer).\n- 404 com `{ erro }` quando o pedido não existe.\n"
        "- Contrato no VVPost atualizado, com cenários para encontrado, não encontrado e sem token."), ["vvbuilder"])
    add_issue(f"{OWNER}/demo-api", "Revisar a documentação do README", "Sem a etiqueta vvbuilder: o VVBuilder não pega.", ["docs"])


def add_repo(full: str) -> dict:
    counter["repo"] += 1
    owner, name = full.split("/")
    r = {"id": counter["repo"], "name": name, "full_name": full, "private": True, "owner": {"login": owner}, "default_branch": "main",
         "html_url": f"{WEB}/{full}", "clone_url": f"{INTERNAL}/{full}.git"}
    repos[full] = r
    issues.setdefault(full, [])
    pulls.setdefault(full, [])
    return r


def next_number(full: str) -> int:
    return len(issues[full]) + len(pulls[full]) + 1


def add_issue(full: str, title: str, body: str, labels: list[str]) -> dict:
    n = next_number(full)
    i = {"number": n, "title": title, "body": body, "state": "open", "labels": [{"name": l} for l in labels], "html_url": f"{WEB}/{full}/issues/{n}",
         "user": {"login": "dev-acme"}, "created_at": now(), "comments_list": []}
    issues[full].append(i)
    return i


def deliver(app: dict, event: str, payload: dict) -> None:
    """Entrega assinada como no GitHub (X-Hub-Signature-256), fora do lock e sem segurar a requisição."""
    hook = app.get("hook") or {}
    if not hook.get("active") or not hook.get("url"):
        return
    url = hook["url"]
    if HOOK_BASE:
        u = urllib.parse.urlparse(url)
        url = HOOK_BASE + u.path + (f"?{u.query}" if u.query else "")
    raw = json.dumps(payload).encode()
    headers = {"Content-Type": "application/json", "X-GitHub-Event": event, "X-GitHub-Delivery": secrets.token_hex(8), "User-Agent": "GitHub-Hookshot/fake"}
    if hook.get("secret"):
        headers["X-Hub-Signature-256"] = "sha256=" + hmac.new(hook["secret"].encode(), raw, hashlib.sha256).hexdigest()

    def send() -> None:
        import urllib.request

        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=raw, headers=headers, method="POST"), timeout=10) as r:
                print(f"[fake-github] webhook {event} -> {url} {r.status}", flush=True)
        except Exception as e:
            print(f"[fake-github] webhook {event} -> {url} falhou: {e}", flush=True)

    threading.Thread(target=send, daemon=True).start()


def issue_event(full: str, issue: dict) -> None:
    for inst in installations.values():
        app = apps.get(inst["app_id"])
        if app and full.split("/")[0] == inst["account"]:
            deliver(app, "issues", {"action": "opened", "issue": public_issue(issue), "repository": repos[full], "installation": {"id": inst["id"]}})


def public_issue(i: dict) -> dict:
    return {k: v for k, v in i.items() if k != "comments_list"} | {"comments": len(i["comments_list"])}


def keypair() -> str:
    return subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048"], check=True, capture_output=True, text=True).stdout


class H(BaseHTTPRequestHandler):
    server_version = "FakeGitHub/1"

    def log_message(self, fmt: str, *args) -> None:
        print(f"[fake-github] {self.command} {self.path.split('?')[0]} -> {args[1] if len(args) > 1 else ''}", flush=True)

    # ------------------------------------------------------------ helpers
    def body(self) -> bytes:
        if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
            out = b""
            while True:
                size = int(self.rfile.readline().strip().split(b";")[0], 16)
                if size == 0:
                    self.rfile.readline()
                    return out
                out += self.rfile.read(size)
                self.rfile.readline()
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def send(self, status: int, data, ctype: str = "application/json", headers: dict | None = None) -> None:
        raw = data if isinstance(data, bytes) else (json.dumps(data).encode() if ctype == "application/json" else str(data).encode())
        self.send_response(status)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith("text/") else ""))
        self.send_header("Content-Length", str(len(raw)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def redirect(self, url: str) -> None:
        self.send(302, b"", "text/plain", {"Location": url})

    def page(self, title: str, inner: str) -> None:
        self.send(200, PAGE.replace("{{title}}", html.escape(title)).replace("{{body}}", inner), "text/html")

    def auth(self) -> tuple[str, str] | None:
        h = self.headers.get("Authorization", "")
        if h.startswith("Bearer ") or h.startswith("token "):
            return h.split(" ", 1)[0], h.split(" ", 1)[1].strip()
        if h.startswith("Basic "):
            user, _, pw = base64.b64decode(h[6:]).decode().partition(":")
            return "basic", pw
        return None

    def app_from_jwt(self) -> dict | None:
        a = self.auth()
        if not a or a[0] != "Bearer":
            return None
        try:
            payload = json.loads(base64.urlsafe_b64decode(a[1].split(".")[1] + "=="))
            return apps.get(int(payload["iss"])) if payload.get("exp", 0) > time.time() else None
        except Exception:
            return None

    def token_info(self) -> dict | None:
        a = self.auth()
        if not a:
            return None
        t = tokens.get(a[1])
        return t if t and t["expires"] > time.time() else None

    def can(self, full: str) -> bool:
        t = self.token_info()
        return bool(t) and full in repos and (t["repos"] is None or full in t["repos"])

    # ------------------------------------------------------------ rotas
    def do_GET(self) -> None:
        self.route("GET")

    def do_POST(self) -> None:
        self.route("POST")

    def do_PUT(self) -> None:
        self.route("PUT")

    def do_PATCH(self) -> None:
        self.route("PATCH")

    def route(self, method: str) -> None:
        u = urllib.parse.urlparse(self.path)
        path, qs = u.path, urllib.parse.parse_qs(u.query)
        try:
            with lock:
                if re.match(r"^/[^/]+/[^/]+\.git/", path):
                    return self.git(method, path, u.query)
                if path.startswith("/api/v3/"):
                    return self.api(method, path[len("/api/v3"):], qs)
                return self.web(method, path, qs)
        except Exception as e:
            import traceback

            traceback.print_exc()
            self.send(500, {"message": str(e)})

    def web(self, method: str, path: str, qs: dict) -> None:
        if method == "POST" and re.match(r"^(/organizations/[^/]+)?/settings/apps/new$", path):
            form = urllib.parse.parse_qs(self.body().decode())
            m = json.loads(form["manifest"][0])
            code = secrets.token_hex(10)
            pending[code] = m
            back = f"{m['redirect_url']}?code={code}&state={urllib.parse.quote(qs.get('state', [''])[0])}"
            perms = "".join(f"<li><b>{html.escape(k)}</b>: {html.escape(v)}</li>" for k, v in m.get("default_permissions", {}).items())
            return self.page("Criar GitHub App", f"""<h1>Create GitHub App for <b>{OWNER}</b></h1>
<p class=muted>GitHub simulado do VVBuilder. No github.com esta é a tela de confirmação do manifesto.</p>
<div class=box><h2>{html.escape(m['name'])}</h2><p>Homepage: {html.escape(m['url'])}</p><p>Permissões do repositório:</p><ul>{perms}</ul>
<p>Webhook: {'ativo' if m.get('hook_attributes', {}).get('active') else 'desligado'}</p></div>
<a class=btn id=create href="{html.escape(back)}">Create GitHub App for {OWNER}</a>""")
        m = re.match(r"^/apps/([^/]+)/installations/new$", path)
        if m:
            app = next((a for a in apps.values() if a["slug"] == m.group(1)), None)
            if app is None:
                return self.send(404, "app desconhecido", "text/plain")
            inst = next((i for i in installations.values() if i["app_id"] == app["id"]), None)
            if inst is None:
                counter["inst"] += 1
                inst = {"id": counter["inst"], "app_id": app["id"], "account": OWNER}
            sep = "&" if "?" in app["setup_url"] else "?"
            back = f"{app['setup_url']}{sep}installation_id={inst['id']}&setup_action=install"
            installations[inst["id"]] = inst
            rows = "".join(f"<li>{html.escape(r)}</li>" for r in repos)
            return self.page("Instalar app", f"""<h1>Install <b>{html.escape(app['name'])}</b></h1><p>Conta: <b>{OWNER}</b></p>
<div class=box><p>Repositórios (todos):</p><ul>{rows}</ul></div><a class=btn id=install href="{html.escape(back)}">Install</a>""")
        m = re.match(r"^/([^/]+/[^/]+)/issues/(\d+)$", path)
        if m and m.group(1) in repos:
            i = next((x for x in issues[m.group(1)] if x["number"] == int(m.group(2))), None)
            if i:
                cs = "".join(f"<div class=box><b>{html.escape(c['user']['login'])}</b> <span class=muted>{c['created_at']}</span><p>{linkify(c['body'])}</p></div>" for c in i["comments_list"])
                labels = " ".join(f"<span class=label>{html.escape(l['name'])}</span>" for l in i["labels"])
                return self.page(i["title"], f"<h1>{html.escape(i['title'])} <span class=muted>#{i['number']}</span></h1><p>{labels} <span class=state>{i['state']}</span></p><div class=box><p>{linkify(i['body'])}</p></div>{cs}")
        m = re.match(r"^/([^/]+/[^/]+)/pull/(\d+)$", path)
        if m and m.group(1) in repos:
            p = next((x for x in pulls[m.group(1)] if x["number"] == int(m.group(2))), None)
            if p:
                bare = f"{ROOT}/git/{m.group(1)}.git"
                diff = git("diff", f"{p['base']['ref']}...{p['head']['ref']}", cwd=bare)
                return self.page(p["title"], f"""<h1>{html.escape(p['title'])} <span class=muted>#{p['number']}</span></h1>
<p><span class=state>{p['state']}</span> {html.escape(p['user']['login'])} quer juntar <code>{html.escape(p['head']['ref'])}</code> em <code>{html.escape(p['base']['ref'])}</code></p>
<div class=box><pre class=md>{html.escape(p['body'] or '')}</pre>{images(p['body'] or '')}</div><h2>Arquivos</h2><pre class=diff>{colorize(diff)}</pre>""")
        m = re.match(r"^/([^/]+/[^/]+)/raw/([0-9a-f]{7,40})/(.+)$", path)
        if m and m.group(1) in repos:
            # As capturas de tela do VVBuilder ficam na branch de evidências; o PR aponta para elas por commit.
            r = subprocess.run(["git", "show", f"{m.group(2)}:{m.group(3)}"], cwd=f"{ROOT}/git/{m.group(1)}.git", capture_output=True)
            if r.returncode == 0:
                return self.send(200, r.stdout, "image/png" if m.group(3).endswith(".png") else "application/octet-stream")
        if path in ("/", f"/{OWNER}/demo-api"):
            lst = "".join(f"<li><a href='/{full}/issues/{i['number']}'>#{i['number']} {html.escape(i['title'])}</a> <span class=muted>{' '.join(l['name'] for l in i['labels'])}</span></li>" for full in repos for i in issues[full])
            prs = "".join(f"<li><a href='/{full}/pull/{p['number']}'>#{p['number']} {html.escape(p['title'])}</a></li>" for full in repos for p in pulls[full])
            return self.page("GitHub simulado", f"<h1>GitHub simulado</h1><h2>Issues</h2><ul>{lst}</ul><h2>Pull requests</h2><ul>{prs or '<li class=muted>nenhum</li>'}</ul>")
        if path == "/_dev/issues" and method == "POST":
            data = json.loads(self.body())
            full = data.get("repo", f"{OWNER}/demo-api")
            i = add_issue(full, data["title"], data.get("body", ""), data.get("labels", ["vvbuilder"]))
            issue_event(full, i)
            return self.send(201, public_issue(i))
        self.send(404, {"message": "Not Found"})

    def api(self, method: str, path: str, qs: dict) -> None:
        m = re.match(r"^/(orgs|users)/([^/]+)$", path)
        if m and method == "GET":
            name, known = m.group(2), (ORGS if m.group(1) == "orgs" else ORGS | USERS)
            if name.lower() not in {k.lower() for k in known}:
                return self.send(404, {"message": "Not Found"})
            login = next(k for k in known if k.lower() == name.lower())
            return self.send(200, {"login": login, "type": "Organization" if login in ORGS else "User"})
        m = re.match(r"^/app-manifests/([^/]+)/conversions$", path)
        if m and method == "POST":
            mf = pending.pop(m.group(1), None)
            if mf is None:
                return self.send(404, {"message": "código inválido ou já usado"})
            counter["app"] += 1
            slug = re.sub(r"[^a-z0-9-]+", "-", mf["name"].lower()).strip("-")
            app = {"id": counter["app"], "slug": slug, "name": mf["name"], "owner": {"login": OWNER}, "html_url": f"{WEB}/apps/{slug}",
                   "client_id": f"Iv1.{secrets.token_hex(8)}", "client_secret": secrets.token_hex(20), "webhook_secret": secrets.token_hex(16),
                   "pem": keypair(), "setup_url": mf.get("setup_url", ""), "permissions": mf.get("default_permissions", {})}
            ha = mf.get("hook_attributes") or {}
            app["hook"] = {"url": ha.get("url"), "active": bool(ha.get("active")), "secret": app["webhook_secret"]}
            apps[app["id"]] = app
            return self.send(201, {k: v for k, v in app.items() if k not in ("setup_url", "hook")})
        if path == "/app/hook/config" and method in ("GET", "PATCH"):
            app = self.app_from_jwt()
            if app is None:
                return self.send(401, {"message": "JWT inválido"})
            hook = app.setdefault("hook", {})
            if method == "PATCH":
                data = json.loads(self.body() or b"{}")
                hook.update({k: data[k] for k in ("url", "secret", "content_type") if k in data})
                # No github.com, Active e os eventos se marcam na página do app; aqui o PATCH já liga, para testar.
                hook["active"] = True
                deliver(app, "ping", {"zen": "Keep it logically awesome.", "hook": {"config": {"url": hook.get("url")}}, "app_id": app["id"]})
            return self.send(200, {"url": hook.get("url"), "content_type": hook.get("content_type", "json"), "insecure_ssl": "0"})
        m = re.match(r"^/app/installations/(\d+)(/access_tokens)?$", path)
        if m:
            app = self.app_from_jwt()
            inst = installations.get(int(m.group(1)))
            if app is None:
                return self.send(401, {"message": "JWT inválido"})
            if inst is None or inst["app_id"] != app["id"]:
                return self.send(404, {"message": "instalação não encontrada"})
            if not m.group(2):
                return self.send(200, {"id": inst["id"], "account": {"login": inst["account"]}, "repository_selection": "all", "app_id": app["id"]})
            data = json.loads(self.body() or b"{}")
            only = [f"{inst['account']}/{n}" for n in data.get("repositories", [])] or None
            if only and any(r not in repos for r in only):
                return self.send(422, {"message": "repositório fora da instalação"})
            tok = "ghs_" + secrets.token_hex(18)
            tokens[tok] = {"installation": inst["id"], "repos": only, "expires": time.time() + 3600}
            exp = (datetime.now(timezone.utc) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
            return self.send(201, {"token": tok, "expires_at": exp, "permissions": app["permissions"], "repository_selection": "selected" if only else "all"})
        if path == "/installation/repositories":
            t = self.token_info()
            if t is None:
                return self.send(401, {"message": "Bad credentials"})
            rs = [r for full, r in repos.items() if t["repos"] is None or full in t["repos"]]
            return self.send(200, {"total_count": len(rs), "repositories": rs})
        m = re.match(r"^/repos/([^/]+/[^/]+)/branches/(.+)$", path)
        if m and method == "GET":
            full, branch = m.group(1), urllib.parse.unquote(m.group(2))
            if not self.can(full):
                return self.send(404, {"message": "Not Found"})
            r = subprocess.run(["git", "rev-parse", "--verify", f"refs/heads/{branch}"], cwd=f"{ROOT}/git/{full}.git", capture_output=True, text=True)
            if r.returncode != 0:
                return self.send(404, {"message": "Branch not found"})
            return self.send(200, {"name": branch, "commit": {"sha": r.stdout.strip()}})
        m = re.match(r"^/repos/([^/]+/[^/]+)/pulls/(\d+)/merge$", path)
        if m and method == "PUT":
            full, num = m.group(1), int(m.group(2))
            if not self.can(full):
                return self.send(404, {"message": "Not Found"})
            p = next((x for x in pulls[full] if x["number"] == num), None)
            if p is None or p["state"] != "open":
                return self.send(405, {"message": "Pull Request is not mergeable"})
            data = json.loads(self.body() or b"{}")
            bare = f"{ROOT}/git/{full}.git"
            tmp = f"{ROOT}/merge-{num}"
            shutil.rmtree(tmp, ignore_errors=True)
            git("clone", "-q", "--branch", p["base"]["ref"], bare, tmp)
            git("fetch", "-q", "origin", p["head"]["ref"], cwd=tmp)
            git("merge", "-q", "--squash", "FETCH_HEAD", cwd=tmp)
            git("commit", "-q", "-m", f"{data.get('commit_title') or p['title']} (#{num})", cwd=tmp)
            git("push", "-q", "origin", f"HEAD:{p['base']['ref']}", cwd=tmp)
            sha = git("rev-parse", "HEAD", cwd=tmp).strip()
            shutil.rmtree(tmp, ignore_errors=True)
            p.update(state="closed", merged=True, merged_at=now())
            # Como no GitHub: o "Closes #N" só fecha a issue quando o PR entra na branch padrão.
            for i in issues[full]:
                if i["number"] == p.get("closes") and p["base"]["ref"] == repos[full]["default_branch"]:
                    i["state"] = "closed"
            return self.send(200, {"sha": sha, "merged": True, "message": "Pull Request successfully merged"})
        m = re.match(r"^/repos/([^/]+/[^/]+)/(issues|pulls)(?:/(\d+)(/comments)?)?$", path)
        if m:
            full, kind, num, sub = m.groups()
            if not self.can(full):
                return self.send(404 if self.token_info() else 401, {"message": "Not Found"})
            if kind == "issues" and not num and method == "GET":
                want = set(qs.get("labels", [""])[0].split(",")) - {""}
                out = [public_issue(i) for i in issues[full] if i["state"] == qs.get("state", ["open"])[0] and want <= {l["name"] for l in i["labels"]}]
                return self.send(200, out)
            if kind == "issues" and not num and method == "POST":
                data = json.loads(self.body())
                i = add_issue(full, data["title"], data.get("body", ""), data.get("labels", []))
                issue_event(full, i)
                return self.send(201, public_issue(i))
            if kind == "issues" and num and not sub and method == "PATCH":
                i = next((x for x in issues[full] if x["number"] == int(num)), None)
                if i is None:
                    return self.send(404, {"message": "Not Found"})
                data = json.loads(self.body() or b"{}")
                if data.get("state") in ("open", "closed"):
                    i["state"] = data["state"]
                    i["state_reason"] = data.get("state_reason")
                return self.send(200, public_issue(i))
            if kind == "issues" and num and sub and method == "POST":
                i = next((x for x in issues[full] if x["number"] == int(num)), None)
                if i is None:
                    return self.send(404, {"message": "Not Found"})
                c = {"id": len(i["comments_list"]) + 1, "body": json.loads(self.body())["body"], "user": {"login": "vvbuilder[bot]"}, "created_at": now()}
                i["comments_list"].append(c)
                return self.send(201, c)
            if kind == "issues" and num and sub and method == "GET":
                i = next((x for x in issues[full] if x["number"] == int(num)), None)
                return self.send(200, i["comments_list"] if i else [])
            if kind == "pulls" and not num and method == "POST":
                data = json.loads(self.body())
                bare = f"{ROOT}/git/{full}.git"
                if subprocess.run(["git", "rev-parse", "--verify", f"refs/heads/{data['head']}"], cwd=bare, capture_output=True).returncode != 0:
                    return self.send(422, {"message": "Validation Failed", "errors": [{"field": "head", "code": "invalid"}]})
                if any(p["head"]["ref"] == data["head"] and p["state"] == "open" for p in pulls[full]):
                    return self.send(422, {"message": "Validation Failed", "errors": [{"message": "A pull request already exists"}]})
                n = next_number(full)
                p = {"number": n, "title": data["title"], "body": data.get("body", ""), "state": "open", "draft": data.get("draft", False), "html_url": f"{WEB}/{full}/pull/{n}",
                     "head": {"ref": data["head"]}, "base": {"ref": data["base"]}, "user": {"login": "vvbuilder[bot]"}, "created_at": now()}
                pulls[full].append(p)
                closes = re.search(r"Closes #(\d+)", p["body"] or "")
                if closes:
                    p["closes"] = int(closes.group(1))
                return self.send(201, p)
            if kind == "pulls" and num and not sub and method == "GET":
                p = next((x for x in pulls[full] if x["number"] == int(num)), None)
                if p is None:
                    return self.send(404, {"message": "Not Found"})
                return self.send(200, {**p, "merged": p.get("merged", False)})
            if kind == "pulls" and num and not sub and method == "PATCH":
                p = next((x for x in pulls[full] if x["number"] == int(num)), None)
                if p is None:
                    return self.send(404, {"message": "Not Found"})
                data = json.loads(self.body() or b"{}")
                if data.get("state") in ("open", "closed") and not p.get("merged"):
                    p["state"] = data["state"]
                return self.send(200, {**p, "merged": p.get("merged", False)})
            if kind == "pulls" and not num and method == "GET":
                head = qs.get("head", [""])[0].split(":")[-1]
                return self.send(200, [p for p in pulls[full] if (not head or p["head"]["ref"] == head) and p["state"] == qs.get("state", ["open"])[0]])
        self.send(404, {"message": "Not Found", "path": path})

    def git(self, method: str, path: str, query: str) -> None:
        full = path.split(".git/")[0].lstrip("/")
        if not self.can(full):
            return self.send(401, b"", "text/plain", {"WWW-Authenticate": 'Basic realm="GitHub"'})
        body = self.body() if method == "POST" else b""
        env = {**os.environ, "GIT_PROJECT_ROOT": f"{ROOT}/git", "GIT_HTTP_EXPORT_ALL": "1", "PATH_INFO": path, "QUERY_STRING": query, "REQUEST_METHOD": method,
               "CONTENT_TYPE": self.headers.get("Content-Type", ""), "CONTENT_LENGTH": str(len(body)), "REMOTE_USER": "x-access-token", "REMOTE_ADDR": "127.0.0.1",
               "HTTP_CONTENT_ENCODING": self.headers.get("Content-Encoding", ""), "GIT_PROTOCOL": self.headers.get("Git-Protocol", "")}
        out = subprocess.run(["git", "http-backend"], input=body, env=env, capture_output=True).stdout
        head, _, rest = out.partition(b"\r\n\r\n")
        status, headers = 200, {}
        for line in head.decode().split("\r\n"):
            k, _, v = line.partition(":")
            if k.lower() == "status":
                status = int(v.strip().split()[0])
            elif k:
                headers[k] = v.strip()
        ctype = headers.pop("Content-Type", "application/octet-stream")
        self.send(status, rest, ctype, headers)


def linkify(text: str) -> str:
    return re.sub(r"(https?://[^\s)]+)", r"<a href='\1'>\1</a>", html.escape(text)).replace("\n", "<br>")


def images(body: str) -> str:
    """As imagens do Markdown do corpo (as capturas do VVBuilder), como o github.com mostraria."""
    return "".join(f"<p><img src='{html.escape(u)}' alt='{html.escape(a)}' style='max-width:100%;border:1px solid #ddd'></p>"
                   for a, u in re.findall(r"!\[([^\]]*)\]\(([^)\s]+)\)", body))


def colorize(diff: str) -> str:
    out = []
    for line in diff.splitlines():
        cls = "add" if line.startswith("+") and not line.startswith("+++") else "del" if line.startswith("-") and not line.startswith("---") else "hdr" if line.startswith(("diff ", "@@")) else ""
        out.append(f"<span class='{cls}'>{html.escape(line)}</span>")
    return "\n".join(out)


PAGE = """<!doctype html><html><head><meta charset=utf-8><title>{{title}} · GitHub simulado</title><style>
body{font:14px -apple-system,Segoe UI,sans-serif;margin:0;background:#f6f8fa;color:#1f2328}
header{background:#24292f;color:#fff;padding:12px 24px;font-weight:600}main{max-width:980px;margin:24px auto;padding:0 16px}
.box{background:#fff;border:1px solid #d0d7de;border-radius:6px;padding:12px 16px;margin:12px 0}.muted{color:#656d76;font-weight:400}
.btn{display:inline-block;background:#1f883d;color:#fff;padding:8px 16px;border-radius:6px;text-decoration:none;font-weight:600}
.label{background:#ddf4ff;color:#0969da;border-radius:12px;padding:2px 8px;font-size:12px}.state{background:#1f883d;color:#fff;border-radius:12px;padding:2px 10px;font-size:12px}
pre{background:#fff;border:1px solid #d0d7de;border-radius:6px;padding:12px;overflow:auto;font-size:12px}.md{white-space:pre-wrap;border:0;padding:0}
.add{color:#116329;background:#dafbe1;display:block}.del{color:#82071e;background:#ffebe9;display:block}.hdr{color:#0550ae;display:block}
</style></head><body><header>GitHub simulado (desenvolvimento do VVBuilder)</header><main>{{body}}</main></body></html>"""


if __name__ == "__main__":
    seed()
    print(f"[fake-github] em {WEB} (interno {INTERNAL}); repositório {OWNER}/demo-api com 2 issues", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
