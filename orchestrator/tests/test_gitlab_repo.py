"""Repositório de código no GitLab (gitlab_repo.py): o cadastro do projeto, a fonte das issues, o token que vai ao worker
com o usuário oauth2, o merge request da entrega (e o reaproveitado no job retomado), o "Closes #N" e as capturas pelo
endereço do GitLab. O GitLab é um servidor HTTP falso em memória. A parte do banco precisa de VVBUILDER_TEST_DB:

    cd orchestrator && python3 -m unittest tests.test_gitlab_repo
"""

import json
import os
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from fastapi import HTTPException

from app import api_cliente, api_worker, db, github, gitlab_repo, graph, trackers

DB = os.environ.get("VVBUILDER_TEST_DB")
TOKEN = "glpat-de-teste-000000"


class GitlabFalso:
    def __init__(self):
        self.mrs = []
        self.nivel = 40
        self.pedidos = []
        falso = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _responder(self, status, corpo):
                dados = json.dumps(corpo).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(dados)))
                self.end_headers()
                self.wfile.write(dados)

            def do_GET(self):
                falso.pedidos.append(("GET", self.path, self.headers.get("PRIVATE-TOKEN")))
                if self.headers.get("PRIVATE-TOKEN") != TOKEN:
                    return self._responder(401, {"message": "401 Unauthorized"})
                if self.path == "/api/v4/user":
                    return self._responder(200, {"username": "robo"})
                if self.path == "/api/v4/projects/acme%2Fweb%2Fapi":
                    return self._responder(200, {"path_with_namespace": "acme/web/api", "default_branch": "develop",
                                                 "http_url_to_repo": f"{falso.url}/acme/web/api.git", "web_url": f"{falso.url}/acme/web/api",
                                                 "permissions": {"project_access": {"access_level": falso.nivel}, "group_access": None}})
                if self.path.startswith("/api/v4/projects/acme%2Fweb%2Fapi/merge_requests?"):
                    q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                    return self._responder(200, [m for m in falso.mrs if m["source_branch"] == q["source_branch"][0]])
                return self._responder(404, {"message": "404 Project Not Found"})

            def do_POST(self):
                corpo = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
                falso.pedidos.append(("POST", self.path, corpo))
                if self.path == "/api/v4/projects/acme%2Fweb%2Fapi/merge_requests":
                    if any(m["source_branch"] == corpo["source_branch"] for m in falso.mrs):
                        return self._responder(409, {"message": ["Another open merge request already exists for this source branch"]})
                    mr = {**corpo, "iid": len(falso.mrs) + 1, "web_url": f"{falso.url}/acme/web/api/-/merge_requests/{len(falso.mrs) + 1}"}
                    falso.mrs.append(mr)
                    return self._responder(201, mr)
                return self._responder(404, {"message": "404"})

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_port}"

    def parar(self):
        self.srv.shutdown()
        self.srv.server_close()


REPO = {"kind": "gitlab", "connection_id": 1, "full_name": "acme/web/api", "default_branch": "develop", "html_url": "https://gl/acme/web/api"}


class Corpo(unittest.TestCase):
    def test_fecha_so_a_issue_do_mesmo_projeto(self):
        self.assertEqual(gitlab_repo.fecha({"kind": "gitlab_issues", "external_id": "acme/web/api#12"}, REPO), "\n\nCloses #12")
        self.assertEqual(gitlab_repo.fecha({"kind": "gitlab_issues", "external_id": "acme/outro#12"}, REPO), "")
        self.assertEqual(gitlab_repo.fecha({"kind": "jira", "external_id": "APP-3"}, REPO), "")

    def test_capturas_pelo_endereco_do_gitlab(self):
        shots = {"commit": "abc", "files": [{"nome": "inicio", "path": "evidencias/inicio.png"}]}
        texto = gitlab_repo.corpo("x", {"screenshots": shots}, {}, REPO)
        self.assertIn("![inicio](https://gl/acme/web/api/-/raw/abc/evidencias/inicio.png)", texto)

    def test_entrega_abre_o_merge_request(self):
        ticket = {"kind": "gitlab_issues", "external_id": "acme/web/api#7", "source_id": 3}

        def one(sql, *a):
            return REPO if "FROM repos" in sql else {"ticket": ticket}
        job = {"id": 40, "title": "Corrige o login", "repo": "acme/web/api", "agent": "auto"}
        with mock.patch.object(graph, "job_of", return_value=job), mock.patch.object(graph.db, "one", side_effect=one), \
                mock.patch.object(graph, "continuacao_sem_pr", return_value=None), \
                mock.patch.object(graph, "dispatch", return_value={"branch": "vvbuilder/job-40"}), \
                mock.patch.object(graph.github, "open_pull_request") as pr_github, \
                mock.patch.object(gitlab_repo, "abrir_mr", return_value={"web_url": "https://gl/mr/5", "iid": 5}) as abrir, \
                mock.patch.object(graph, "pr_body", return_value="corpo"), mock.patch.object(graph.tickets, "notify") as notify, \
                mock.patch.object(graph.db, "event"), mock.patch.object(graph.db, "merge_result"), mock.patch.object(graph.db, "set_job"), \
                mock.patch.object(graph, "app_of", return_value=None):
            out = graph.deliver({"job_id": 40, "approval": {"by": "auto"}})
        pr_github.assert_not_called()
        self.assertEqual(abrir.call_args.args[1:4], ("vvbuilder/job-40", "develop", "Corrige o login"))
        self.assertTrue(abrir.call_args.args[4].endswith("Closes #7"))
        self.assertEqual((out["delivery"]["pr_url"], out["delivery"]["pr_number"]), ("https://gl/mr/5", 5))
        self.assertIn("merge request !5", notify.call_args.args[1])


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class NoBanco(unittest.TestCase):
    def setUp(self):
        from cryptography.fernet import Fernet
        if db.DATABASE_URL != DB or db.pool.closed:
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool
            db.DATABASE_URL = DB
            db.pool = ConnectionPool(DB, min_size=1, max_size=5, open=False,
                                     kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row})
        if db.pool.closed:
            db.pool.open(wait=True)
        with db.pool.connection() as c:
            c.execute("DROP SCHEMA public CASCADE")
            c.execute("CREATE SCHEMA public")
        db.init()
        self.gl = GitlabFalso()
        self.addCleanup(self.gl.parar)
        p = mock.patch.object(github, "_fernet", Fernet(Fernet.generate_key()))
        p.start()
        self.addCleanup(p.stop)
        self.conn = trackers.connect("gitlab", trackers.TrackerConnect(base_url=self.gl.url, token=TOKEN))["id"]

    def cadastrar(self, **kw):
        return gitlab_repo.cadastrar_gitlab(gitlab_repo.RepoGitlab(connection_id=self.conn, projeto="acme/web/api", **kw))

    def test_cadastro_fonte_e_token_do_worker(self):
        r = self.cadastrar()
        self.assertEqual((r["name"], r["default_branch"]), ("acme/web/api", "develop"))
        repo = db.one("SELECT * FROM repos WHERE id = %s", r["id"])
        self.assertEqual((repo["kind"], repo["clone_url"], repo["vvpost_project"]), ("gitlab", f"{self.gl.url}/acme/web/api.git", "api"))
        fonte = db.one("SELECT kind, config, connection_id FROM ticket_sources WHERE repo_id = %s", r["id"])
        self.assertEqual((fonte["kind"], fonte["config"], fonte["connection_id"]),
                         ("gitlab_issues", {"label": "vvbuilder", "project": "acme/web/api"}, self.conn))
        w = api_worker.repo_for_worker("acme/web/api")
        self.assertEqual((w["kind"], w["token"], w["auth_user"]), ("gitlab", TOKEN, "oauth2"))
        with self.assertRaises(HTTPException) as e:
            self.cadastrar()
        self.assertEqual(e.exception.status_code, 409)
        # A fonte do Jira ou do Linear cabe no repositório do GitLab; a das issues do GitHub, não.
        with self.assertRaises(HTTPException):
            api_cliente.add_source(api_cliente.SourceInput(kind="github_issues", repo_id=r["id"]))
        api_cliente.add_source(api_cliente.SourceInput(kind="gitlab_issues", repo_id=r["id"], connection_id=self.conn, project="acme/web/api"))

    def test_recusa_projeto_invisivel_ou_so_leitura(self):
        with self.assertRaises(HTTPException):
            gitlab_repo.cadastrar_gitlab(gitlab_repo.RepoGitlab(connection_id=self.conn, projeto="acme/outro"))
        self.gl.nivel = 20
        with self.assertRaises(HTTPException) as e:
            self.cadastrar(issues_label=None)
        self.assertIn("Developer", e.exception.detail)
        self.assertIsNone(db.one("SELECT 1 FROM repos"))

    def test_merge_request_e_o_reaproveitado(self):
        self.cadastrar(issues_label=None)
        repo = db.one("SELECT * FROM repos WHERE name = 'acme/web/api'")
        mr = gitlab_repo.abrir_mr(repo, "vvbuilder/job-1", "develop", "Título", "Corpo")
        self.assertEqual(mr["iid"], 1)
        self.assertEqual(self.gl.pedidos[-1][2], {"source_branch": "vvbuilder/job-1", "target_branch": "develop", "title": "Título",
                                                   "description": "Corpo", "remove_source_branch": True})
        de_novo = gitlab_repo.abrir_mr(repo, "vvbuilder/job-1", "develop", "Título", "Corpo")
        self.assertEqual(de_novo["iid"], 1)
        self.assertEqual(len(self.gl.mrs), 1)


if __name__ == "__main__":
    unittest.main()
