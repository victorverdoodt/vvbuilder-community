"""A principal dos repositórios do VVPost no orquestrador (principal_vvpost.py): o repositório que começa vazio, o
backlog lido sem GitHub, o item que entra em squash, o conflito, o envio do workspace que apagaria o que foi juntado e a
principal que volta ao workspace. Contra Postgres (VVBUILDER_TEST_DB) e com o git de verdade:

    cd orchestrator && python3 -m unittest tests.test_principal_vvpost
"""

import base64
import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock

DB = os.environ.get("VVBUILDER_TEST_DB")
if DB:
    os.environ["DATABASE_URL"] = DB

from fastapi import FastAPI, HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import db, extensoes, principal_vvpost, projetos, repo_vvpost  # noqa: E402


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class PrincipalDoVvpost(unittest.TestCase):
    def setUp(self):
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
        repo_vvpost.init()
        db.script(projetos.SCHEMA)
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        pasta = mock.patch.object(principal_vvpost, "PASTA", os.path.join(self.tmp.name, "cache"))
        pasta.start()
        self.addCleanup(pasta.stop)
        app = FastAPI()
        app.include_router(repo_vvpost.router)
        token = mock.patch.object(extensoes, "TOKEN", "segredo")
        token.start()
        self.addCleanup(token.stop)
        self.api = TestClient(app, headers={"Authorization": "Bearer segredo"})

    def tearDown(self):
        self.tmp.cleanup()

    def trazer(self, pasta):
        """O que o workspace faz com GET .../vvpost/principal (vvpost.repo.receive): a principal vira vvbuilder/principal."""
        partes, n = [], 1
        i = 0
        while i < n:
            r = self.api.get(f"/api/repos/projeto/vvpost/principal?part={i}").json()
            n = r["parts"]
            partes.append(base64.b64decode(r["data"]))
            i += 1
        arquivo = os.path.join(self.tmp.name, "principal.bundle")
        with open(arquivo, "wb") as f:
            f.write(b"".join(partes))
        if not os.path.isdir(os.path.join(pasta, ".git")):
            os.makedirs(pasta, exist_ok=True)
            git(pasta, "init", "-q", "-b", "main")
        git(pasta, "fetch", "-q", arquivo, "+refs/heads/main:refs/heads/vvbuilder/principal")
        return r["head"]

    def job(self, job_id, pasta, arquivo, texto, base="vvbuilder/principal"):
        """Um job que mexeu em `arquivo` a partir da principal: o bundle da branch, como o worker manda no deliver."""
        git(pasta, "checkout", "-q", "-B", f"vvbuilder/job-{job_id}", base)
        os.makedirs(os.path.dirname(os.path.join(pasta, arquivo)) or pasta, exist_ok=True)
        with open(os.path.join(pasta, arquivo), "w") as f:
            f.write(texto)
        git(pasta, "add", "-A")
        git(pasta, "commit", "-q", "-m", f"job {job_id}")
        b = os.path.join(self.tmp.name, f"job-{job_id}.bundle")
        git(pasta, "bundle", "create", "-q", b, f"refs/heads/vvbuilder/job-{job_id}", f"^{base}")
        db.q("INSERT INTO jobs (id, title, issue, repo, agent) VALUES (%s, %s, '', 'projeto', 'simulado') ON CONFLICT (id) DO NOTHING", job_id, f"Item {job_id}")
        with open(b, "rb") as f:
            self.api.put(f"/api/worker/jobs/{job_id}/vvpost?branch=vvbuilder/job-{job_id}&head={git(pasta, 'rev-parse', 'HEAD')}",
                         content=f.read())

    def test_repositorio_vazio_ganha_o_commit_inicial_e_volta_ao_workspace(self):
        r = self.api.post("/api/repos/vvpost", json={"name": "projeto", "vazio": True})
        self.assertEqual(r.status_code, 201)
        inicial = r.json()["inicial"]
        estado = self.api.get("/api/repos/projeto/vvpost").json()
        self.assertEqual((estado["head"], estado["origem"]), (inicial, "vvbuilder"))
        self.assertIn("projeto", principal_vvpost.ler({"name": "projeto"}, "README.md"))
        # De novo, com a principal já lá, nada muda.
        self.assertNotIn("inicial", self.api.post("/api/repos/vvpost", json={"name": "projeto", "vazio": True}).json())
        ws = os.path.join(self.tmp.name, "ws")
        self.assertEqual(self.trazer(ws), inicial)
        self.assertEqual(git(ws, "rev-parse", "vvbuilder/principal"), inicial)

    def test_o_item_entra_em_squash_e_o_backlog_e_lido_sem_github(self):
        self.api.post("/api/repos/vvpost", json={"name": "projeto", "vazio": True})
        ws = os.path.join(self.tmp.name, "ws")
        inicial = self.trazer(ws)
        self.job(1, ws, "projeto/backlog.json", json.dumps({"itens": [{"id": "1", "titulo": "Um", "criterio": "c"}]}))
        m = principal_vvpost.juntar({"name": "projeto"}, 1, "Planejar")
        self.assertFalse(m["ja_estava"])
        repo = db.one("SELECT id, name, kind, connection_id, full_name, default_branch FROM repos WHERE name = 'projeto'")
        self.assertEqual(json.loads(projetos.backlog_do_repo(repo))["itens"][0]["id"], "1")
        # O mesmo de novo não junta outra vez.
        self.assertTrue(principal_vvpost.juntar({"name": "projeto"}, 1, "Planejar")["ja_estava"])
        # A corrente que os workers aplicam leva ao mesmo commit, com a principal como único pai (squash).
        self.assertEqual(self.api.get("/api/repos/projeto/vvpost").json()["head"], m["commit"])
        self.trazer(ws)
        self.assertEqual(git(ws, "rev-parse", "vvbuilder/principal^"), inicial)
        self.assertEqual(git(ws, "log", "-1", "--format=%s", "vvbuilder/principal"), "Planejar (job #1)")

    def test_dois_itens_no_mesmo_trecho_o_segundo_conflita(self):
        self.api.post("/api/repos/vvpost", json={"name": "projeto", "vazio": True})
        ws = os.path.join(self.tmp.name, "ws")
        self.trazer(ws)
        self.job(1, ws, "a.txt", "um\n")
        self.job(2, ws, "a.txt", "dois\n")
        self.job(3, ws, "b.txt", "tres\n")
        principal_vvpost.juntar({"name": "projeto"}, 1, "Um")
        with self.assertRaises(principal_vvpost.ErroPrincipal) as e:
            principal_vvpost.juntar({"name": "projeto"}, 2, "Dois")
        self.assertEqual(e.exception.status, 409)
        self.assertIn("a.txt", str(e.exception))
        principal_vvpost.juntar({"name": "projeto"}, 3, "Tres")  # outro arquivo entra sobre a principal nova
        self.assertEqual(principal_vvpost.ler({"name": "projeto"}, "a.txt"), "um\n")
        self.assertEqual(principal_vvpost.ler({"name": "projeto"}, "b.txt"), "tres\n")

    def test_deliver_do_item_junta_e_o_conflito_volta_como_no_github(self):
        from app import graph
        self.api.post("/api/repos/vvpost", json={"name": "projeto", "vazio": True})
        ws = os.path.join(self.tmp.name, "ws")
        self.trazer(ws)
        self.job(1, ws, "a.txt", "um\n")
        self.job(2, ws, "a.txt", "dois\n")
        repo = {"name": "projeto", "kind": "vvpost", "default_branch": "main"}
        r1, r2 = {"branch": "vvbuilder/job-1"}, {"branch": "vvbuilder/job-2"}
        graph.juntar_vvpost({"id": 1, "repo": "projeto", "title": "Um"}, repo, {"projeto": 1}, r1)
        graph.juntar_vvpost({"id": 2, "repo": "projeto", "title": "Dois"}, repo, {"projeto": 1}, r2)
        self.assertTrue(r1["merged"])
        self.assertEqual((r2.get("merged"), r2.get("conflito")), (None, True))
        self.assertTrue(projetos.entrou({"status": "delivered", "delivery": r1}))

    def mandar(self, pasta, since=None):
        b = os.path.join(self.tmp.name, "ws.bundle")
        git(pasta, "bundle", "create", "-q", b, "refs/heads/main", *([f"^{since}"] if since else []))
        with open(b, "rb") as f:
            dados = f.read()
        return self.api.post("/api/repos/projeto/vvpost", json={"ref": "main", "head": git(pasta, "rev-parse", "main"), "since": since,
                                                              "part": 0, "parts": 1, "data": base64.b64encode(dados).decode()})

    def test_envio_do_workspace_sem_o_que_foi_juntado_e_recusado(self):
        ws = os.path.join(self.tmp.name, "ws")
        os.makedirs(ws)
        git(ws, "init", "-q", "-b", "main")
        git(ws, "commit", "-q", "--allow-empty", "-m", "um")
        self.api.post("/api/repos/vvpost", json={"name": "projeto"})
        self.assertEqual(self.mandar(ws).status_code, 200)
        self.trazer(ws)
        self.job(1, ws, "a.txt", "um\n")
        principal_vvpost.juntar({"name": "projeto"}, 1, "Um")
        git(ws, "checkout", "-q", "main")
        git(ws, "commit", "-q", "--allow-empty", "-m", "dois")
        r = self.mandar(ws)  # o since não está no workspace: vai tudo, sem o que o VVBuilder juntou
        self.assertEqual(r.status_code, 409)
        self.assertIn("vvbuilder/principal", r.json()["detail"])
        # Trazida e juntada a principal, o envio passa.
        self.trazer(ws)
        git(ws, "merge", "-q", "--no-edit", "vvbuilder/principal")
        self.assertEqual(self.mandar(ws, since=self.api.get("/api/repos/projeto/vvpost").json()["head"]).status_code, 200)
        self.assertEqual(principal_vvpost.ler({"name": "projeto"}, "a.txt"), "um\n")

    def test_cache_refeito_quando_nao_confere_com_o_banco(self):
        self.api.post("/api/repos/vvpost", json={"name": "projeto", "vazio": True})
        primeira = principal_vvpost.head({"name": "projeto"})
        # A marca de um banco que não existe mais: o bare se refaz a partir da corrente.
        bare = principal_vvpost.caminho(db.one("SELECT id, name FROM repos WHERE name = 'projeto'"))
        with open(os.path.join(bare, principal_vvpost.MARCA), "w") as f:
            f.write("999")
        self.assertEqual(principal_vvpost.head({"name": "projeto"}), primeira)

    def test_projeto_no_workspace_do_vvpost(self):
        from app import projetos_api
        self.api.post("/api/repos/vvpost", json={"name": "projeto"})
        corpo = projetos_api.ProjetoInput(repo="projeto", objetivo="Uma API de tarefas do zero", teto_usd=5)
        with self.assertRaises(HTTPException) as e:
            projetos_api.criar(corpo)  # sem a principal ainda
        self.assertEqual(e.exception.status_code, 409)
        self.api.post("/api/repos/vvpost", json={"name": "projeto", "vazio": True})
        with mock.patch.object(projetos, "_criar_job", return_value=None), \
             mock.patch("app.esteira.regras", return_value={"default_agent": "simulado"}):
            r = projetos_api.criar(corpo)
        self.assertTrue(r["id"])
        self.assertEqual(self.api.get("/api/repos/projeto/vvpost").json()["projetos"], [r["id"]])


    def baixar_job(self, job_id, completo=False):
        """O que o workspace faz com GET /api/jobs/{id}/vvpost (o Trazer a branch): o bundle inteiro, juntado das partes."""
        partes, n, i = [], 1, 0
        while i < n:
            r = self.api.get(f"/api/jobs/{job_id}/vvpost?part={i}{'&completo=1' if completo else ''}")
            self.assertEqual(r.status_code, 200, r.text)
            n = r.json()["parts"]
            partes.append(base64.b64decode(r.json()["data"]))
            i += 1
        arquivo = os.path.join(self.tmp.name, f"trazer-{job_id}-{int(completo)}.bundle")
        with open(arquivo, "wb") as f:
            f.write(b"".join(partes))
        return arquivo, r.json()

    def test_trazer_a_branch_sem_a_base_no_workspace_vem_com_o_historico(self):
        # O projeto começou vazio: o "Estado inicial" foi o VVBuilder que fez, e a pasta do VVPost nunca o trouxe.
        self.api.post("/api/repos/vvpost", json={"name": "projeto", "vazio": True})
        worker = os.path.join(self.tmp.name, "worker")
        self.trazer(worker)
        self.job(6, worker, "docs/README.md", "o que o job fez\n")
        head = git(worker, "rev-parse", "vvbuilder/job-6")
        ws = os.path.join(self.tmp.name, "ws")
        os.makedirs(ws)
        git(ws, "init", "-q", "-b", "main")
        git(ws, "commit", "-q", "--allow-empty", "-m", "outro começo")
        # O bundle só com o job pede a base, que a pasta não tem: o erro que o Trazer a branch mostrava.
        so_o_job, _ = self.baixar_job(6)
        r = subprocess.run(["git", "bundle", "verify", so_o_job], cwd=ws, capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("prerequisite", r.stderr)
        # Com completo=1 vem todo o histórico e a branch chega com o mesmo commit.
        completo, info = self.baixar_job(6, completo=True)
        self.assertEqual((info["branch"], info["head"]), ("vvbuilder/job-6", head))
        git(ws, "fetch", "-q", completo, "+refs/heads/vvbuilder/job-6:refs/heads/vvbuilder/job-6")
        self.assertEqual(git(ws, "rev-parse", "vvbuilder/job-6"), head)
        self.assertEqual(git(ws, "show", "vvbuilder/job-6:docs/README.md"), "o que o job fez")
        # Fica guardado; uma entrega nova do mesmo job o refaz.
        self.assertIsNotNone(db.one("SELECT completo FROM job_bundles WHERE job_id = 6")["completo"])
        self.job(6, worker, "docs/README.md", "de novo\n")
        self.assertIsNone(db.one("SELECT completo FROM job_bundles WHERE job_id = 6")["completo"])
        completo, info = self.baixar_job(6, completo=True)
        self.assertEqual(info["head"], git(worker, "rev-parse", "vvbuilder/job-6"))
        # A ref da branch não fica no cache da principal.
        bare = principal_vvpost.caminho(principal_vvpost._repo({"name": "projeto"}))
        self.assertEqual(git(bare, "for-each-ref", "refs/heads/vvbuilder"), "")


if __name__ == "__main__":
    unittest.main()
