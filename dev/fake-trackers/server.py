"""Jira Cloud, Linear e GitLab simulados, só para testar as fontes de tickets do VVBuilder (trackers.py) sem conta.

Um servidor, três prefixos, com as mesmas rotas e formatos que o VVBuilder usa:

- /jira:   GET /rest/api/3/myself, POST /rest/api/3/search/jql (JQL simplificada: projeto, etiqueta, fora de Done),
           POST /rest/api/3/issue/{chave}/comment. Basic com dev@acme.test e o token "jira-token".
- /linear: POST /graphql com viewer, issues (time, etiqueta, fora de completed/canceled), issue(id) e commentCreate.
           Authorization: "linear-token".
- /gitlab: GET /api/v4/user, GET /api/v4/projects/{p}/issues, POST /api/v4/projects/{p}/issues/{iid}/notes.
           PRIVATE-TOKEN: "gitlab-token".

POST /_dev/{jira,linear,gitlab} cria um ticket; GET /_dev/comments lista os comentários recebidos. Estado em memória.
"""

from __future__ import annotations

import base64
import json
import os
import re
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("PORT", "8096"))
WEB = os.environ.get("FAKE_TRACKERS_WEB", f"http://localhost:{PORT}").rstrip("/")
lock = threading.Lock()
jira: list[dict] = [{"key": "APP-1", "project": "APP", "summary": "Listar pedidos por cliente", "labels": ["vvbuilder"], "done": False,
                     "description": {"type": "doc", "version": 1, "content": [{"type": "paragraph", "content": [{"type": "text", "text": "GET /pedidos?cliente=X"}]}]}}]
linear: list[dict] = [{"id": "uuid-eng-1", "identifier": "ENG-1", "team": "ENG", "title": "Paginar pedidos", "description": "Limite de 50.",
                       "labels": ["VVBuilder"], "state": "unstarted"}]
gitlab: list[dict] = [{"iid": 1, "project": "acme/backlog", "title": "Busca por número", "description": "Pedido por número.", "labels": ["vvbuilder"], "state": "opened"}]
comments: list[dict] = []


class H(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        print(f"[fake-trackers] {self.command} {self.path.split('?')[0]} -> {args[1] if len(args) > 1 else ''}", flush=True)

    def body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def send(self, status: int, data) -> None:
        raw = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        self.route("GET")

    def do_POST(self) -> None:
        self.route("POST")

    def route(self, method: str) -> None:
        u = urllib.parse.urlparse(self.path)
        with lock:
            if u.path == "/_dev/comments":
                return self.send(200, comments)
            m = re.match(r"^/_dev/(jira|linear|gitlab)$", u.path)
            if m and method == "POST":
                return self.send(201, self.dev_add(m.group(1), self.body()))
            if u.path.startswith("/jira/"):
                return self.jira(method, u.path[5:])
            if u.path.startswith("/linear/"):
                return self.linear(method, u.path[7:])
            if u.path.startswith("/gitlab/"):
                return self.gitlab(method, u.path[7:], urllib.parse.parse_qs(u.query))
            self.send(404, {"message": "Not Found"})

    def dev_add(self, kind: str, d: dict) -> dict:
        if kind == "jira":
            n = sum(1 for i in jira if i["project"] == d.get("project", "APP")) + 1
            i = {"key": f"{d.get('project', 'APP')}-{n}", "project": d.get("project", "APP"), "summary": d["title"], "labels": d.get("labels", ["vvbuilder"]),
                 "done": False, "description": None}
            jira.append(i)
        elif kind == "linear":
            n = sum(1 for i in linear if i["team"] == d.get("team", "ENG")) + 1
            i = {"id": f"uuid-{d.get('team', 'ENG').lower()}-{n}", "identifier": f"{d.get('team', 'ENG')}-{n}", "team": d.get("team", "ENG"),
                 "title": d["title"], "description": d.get("body", ""), "labels": d.get("labels", ["vvbuilder"]), "state": "unstarted"}
            linear.append(i)
        else:
            n = sum(1 for i in gitlab if i["project"] == d.get("project", "acme/backlog")) + 1
            i = {"iid": n, "project": d.get("project", "acme/backlog"), "title": d["title"], "description": d.get("body", ""), "labels": d.get("labels", ["vvbuilder"]), "state": "opened"}
            gitlab.append(i)
        return i

    # ------------------------------------------------------------ Jira
    def jira(self, method: str, path: str) -> None:
        auth = self.headers.get("Authorization", "")
        if not auth.startswith("Basic ") or base64.b64decode(auth[6:]).decode() != "dev@acme.test:jira-token":
            return self.send(401, {"errorMessages": ["Client must be authenticated to access this resource."]})
        if path == "/rest/api/3/myself" and method == "GET":
            return self.send(200, {"accountId": "acc-1", "displayName": "Dev Acme", "emailAddress": "dev@acme.test"})
        if path == "/rest/api/3/search/jql" and method == "POST":
            jql = self.body().get("jql", "")
            project = re.search(r'project = "([^"]+)"', jql)
            label = re.search(r'labels = "([^"]+)"', jql)
            out = [i for i in jira if (not project or i["project"] == project.group(1)) and (not label or label.group(1) in i["labels"])
                   and not ("statusCategory != Done" in jql and i["done"])]
            return self.send(200, {"issues": [{"key": i["key"], "fields": {"summary": i["summary"], "description": i["description"], "labels": i["labels"]}} for i in out]})
        m = re.match(r"^/rest/api/3/issue/([A-Z]+-\d+)/comment$", path)
        if m and method == "POST":
            if not any(i["key"] == m.group(1) for i in jira):
                return self.send(404, {"errorMessages": ["Issue does not exist"]})
            b = self.body()["body"]
            assert b["type"] == "doc", "corpo do comentário precisa ser ADF"
            comments.append({"kind": "jira", "id": m.group(1), "body": b["content"][0]["content"][0]["text"]})
            return self.send(201, {"id": str(len(comments))})
        self.send(404, {"errorMessages": ["not found"]})

    # ------------------------------------------------------------ Linear
    def linear(self, method: str, path: str) -> None:
        if self.headers.get("Authorization") != "linear-token":
            return self.send(400, {"errors": [{"message": "Authentication required, not authenticated"}]})
        if path != "/graphql" or method != "POST":
            return self.send(404, {"errors": [{"message": "not found"}]})
        req = self.body()
        q, v = req.get("query", ""), req.get("variables") or {}
        if "viewer" in q:
            return self.send(200, {"data": {"viewer": {"name": "Dev Acme", "email": "dev@acme.test"}}})
        if "commentCreate" in q:
            i = v["input"]
            if not any(x["id"] == i["issueId"] for x in linear):
                return self.send(200, {"errors": [{"message": "Entity not found: Issue"}]})
            comments.append({"kind": "linear", "id": next(x["identifier"] for x in linear if x["id"] == i["issueId"]), "body": i["body"]})
            return self.send(200, {"data": {"commentCreate": {"success": True}}})
        if "issue(id:" in q:
            i = next((x for x in linear if v["id"] in (x["id"], x["identifier"])), None)
            return self.send(200, {"data": {"issue": {"id": i["id"]}}} if i else {"errors": [{"message": "Entity not found: Issue"}], "data": {"issue": None}})
        if "issues(" in q:
            out = [i for i in linear if i["team"] == v["team"] and i["state"] not in ("completed", "canceled")
                   and ("label" not in v or v["label"].lower() in {l.lower() for l in i["labels"]})]
            return self.send(200, {"data": {"issues": {"nodes": [{"id": i["id"], "identifier": i["identifier"], "title": i["title"], "description": i["description"],
                                                                   "url": f"{WEB}/linear/issue/{i['identifier']}"} for i in out]}}})
        self.send(200, {"errors": [{"message": "consulta desconhecida no simulado"}]})

    # ------------------------------------------------------------ GitLab
    def gitlab(self, method: str, path: str, qs: dict) -> None:
        if self.headers.get("PRIVATE-TOKEN") != "gitlab-token":
            return self.send(401, {"message": "401 Unauthorized"})
        if path == "/api/v4/user":
            return self.send(200, {"username": "dev-acme", "name": "Dev Acme"})
        m = re.match(r"^/api/v4/projects/([^/]+)/issues(?:/(\d+)/notes)?$", path)
        if m:
            project = urllib.parse.unquote(m.group(1))
            if m.group(2) and method == "POST":
                if not any(i["project"] == project and i["iid"] == int(m.group(2)) for i in gitlab):
                    return self.send(404, {"message": "404 Not found"})
                comments.append({"kind": "gitlab", "id": f"{project}#{m.group(2)}", "body": self.body()["body"]})
                return self.send(201, {"id": len(comments)})
            label = qs.get("labels", [""])[0]
            out = [i for i in gitlab if i["project"] == project and i["state"] == qs.get("state", ["opened"])[0] and (not label or label in i["labels"])]
            return self.send(200, [{"iid": i["iid"], "title": i["title"], "description": i["description"], "web_url": f"{WEB}/gitlab/{project}/-/issues/{i['iid']}"} for i in out])
        self.send(404, {"message": "404 Not found"})


if __name__ == "__main__":
    print(f"[fake-trackers] em {WEB}: /jira, /linear e /gitlab", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
