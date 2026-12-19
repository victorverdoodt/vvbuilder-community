"""Repositório que vem do VVPost (repo_vvpost.py): cadastro, o histórico em partes de bundle, a corrente do since, o que o
worker lê e a branch do job que volta em partes. Contra Postgres (VVBUILDER_TEST_DB) e com o git de verdade:

    cd orchestrator && python3 -m unittest discover tests
"""

import base64
import hashlib
import os
import subprocess
import tempfile
import unittest
from unittest import mock

DB = os.environ.get("VVBUILDER_TEST_DB")
if DB:
    os.environ["DATABASE_URL"] = DB

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import db, extensoes, repo_vvpost  # noqa: E402


def git(cwd, *args):
    # Sem a manutenção automática em segundo plano: depois do fetch no bare, o git podia seguir gravando nele enquanto
    # o tearDown apagava a pasta ("Directory not empty: .../bare.git" no CI de 09/12/2026).
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "gc.autoDetach=false",
                           "-c", "maintenance.autoDetach=false", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class RepoDoVvpost(unittest.TestCase):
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
        app = FastAPI()
        app.include_router(repo_vvpost.router)
        token = mock.patch.object(extensoes, "TOKEN", "segredo")
        token.start()
        self.addCleanup(token.stop)
        self.sem_token = TestClient(app)
        self.api = TestClient(app, headers={"Authorization": "Bearer segredo"})
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = os.path.join(self.tmp.name, "repo")
        os.makedirs(self.repo)
        git(self.repo, "init", "-q", "-b", "main")
        with open(os.path.join(self.repo, "a.txt"), "w") as f:
            f.write("um\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "um")

    def tearDown(self):
        self.tmp.cleanup()

    def bundle(self, *revs):
        arquivo = os.path.join(self.tmp.name, "x.bundle")
        git(self.repo, "bundle", "create", "-q", arquivo, *revs)
        with open(arquivo, "rb") as f:
            return f.read()

    def mandar(self, dados, head, since=None, partes=2):
        tam = -(-len(dados) // partes)
        respostas = []
        for i in range(partes):
            corpo = {"ref": "main", "head": head, "since": since, "part": i, "parts": partes,
                     "data": base64.b64encode(dados[i * tam:(i + 1) * tam]).decode()}
            respostas.append(self.api.post("/api/repos/projeto/vvpost", json=corpo))
        return respostas

    def test_cadastro_historico_em_partes_e_a_corrente_do_since(self):
        r = self.api.post("/api/repos/vvpost", json={"name": "projeto", "remote": "https://github.com/dono/projeto.git"})
        self.assertEqual((r.status_code, r.json()["criado"]), (201, True))
        self.assertEqual(self.api.post("/api/repos/vvpost", json={"name": "projeto"}).status_code, 200)
        self.assertIsNone(self.api.get("/api/repos/projeto/vvpost").json()["head"])

        head1 = git(self.repo, "rev-parse", "HEAD")
        primeira, ultima = self.mandar(self.bundle("refs/heads/main"), head1)
        self.assertEqual(primeira.json(), {"recebido": 0, "faltam": 1})
        self.assertEqual(ultima.status_code, 200, ultima.text)
        self.assertEqual(self.api.get("/api/repos/projeto/vvpost").json()["head"], head1)

        with open(os.path.join(self.repo, "a.txt"), "w") as f:
            f.write("dois\n")
        git(self.repo, "commit", "-q", "-am", "dois")
        head2 = git(self.repo, "rev-parse", "HEAD")
        # O since que não é o último recebido quebra a corrente: 409, a página manda tudo.
        r = self.mandar(self.bundle("refs/heads/main", f"^{head1}"), head2, since="f" * 40, partes=1)[0]
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.mandar(self.bundle("refs/heads/main", f"^{head1}"), head2, since=head1, partes=1)[0].status_code, 200)
        self.assertEqual(self.api.get("/api/repos/projeto/vvpost").json()["bundles"], 2)

        # O worker lê os bundles depois do último que aplicou e aplica num bare: o histórico chega inteiro.
        self.assertEqual(self.sem_token.get("/api/worker/repos/projeto/bundles").status_code, 401)
        lista = self.api.get("/api/worker/repos/projeto/bundles?after=0").json()["bundles"]
        self.assertEqual([b["head"] for b in lista], [head1, head2])
        self.assertEqual(len(self.api.get(f"/api/worker/repos/projeto/bundles?after={lista[0]['id']}").json()["bundles"]), 1)
        bare = os.path.join(self.tmp.name, "bare.git")
        git(self.tmp.name, "init", "-q", "--bare", "-b", "main", bare)
        for b in lista:
            arquivo = os.path.join(self.tmp.name, f"{b['id']}.bundle")
            with open(arquivo, "wb") as f:
                f.write(self.api.get(f"/api/worker/repos/projeto/bundles/{b['id']}").content)
            git(bare, "fetch", "-q", arquivo, "+refs/heads/main:refs/heads/main")
        self.assertEqual(git(bare, "rev-parse", "main"), head2)

    def test_envios_interrompidos_nao_misturam_partes_do_mesmo_commit(self):
        self.api.post("/api/repos/vvpost", json={"name": "projeto"})
        head = git(self.repo, "rev-parse", "HEAD")
        data = self.bundle("refs/heads/main")
        url = "/api/repos/projeto/vvpost"
        body = {"head": head, "ref": "main", "parts": 2, "transfer": hashlib.sha256(data).hexdigest()}
        def send(n, transfer):
            chunk = data[:30] if not n else data[30:]
            return self.api.post(url, json={**body, "part": n, "transfer": transfer, "data": base64.b64encode(chunk).decode()})
        self.assertEqual(send(0, "0" * 64).json()["faltam"], 1)
        self.assertEqual(send(1, body["transfer"]).json()["faltam"], 1)
        self.assertEqual(send(0, body["transfer"]).json()["head"], head)
        self.assertEqual(self.mandar(data, "f" * 40, partes=1)[0].status_code, 400)

    def test_recusa_outra_branch_base64_ruim_e_repositorio_que_nao_e_do_vvpost(self):
        self.api.post("/api/repos/vvpost", json={"name": "projeto"})
        corpo = {"ref": "outra", "head": "a" * 40, "part": 0, "parts": 1, "data": "AA=="}
        self.assertEqual(self.api.post("/api/repos/projeto/vvpost", json=corpo).status_code, 400)
        self.assertEqual(self.api.post("/api/repos/projeto/vvpost", json={**corpo, "ref": "main", "data": "não é"}).status_code, 400)
        db.q("INSERT INTO repos (name, kind) VALUES ('local1', 'local')")
        self.assertEqual(self.api.get("/api/repos/local1/vvpost").status_code, 409)
        self.assertEqual(self.api.get("/api/repos/nada/vvpost").status_code, 404)

    def test_a_branch_do_job_volta_em_partes(self):
        job = db.one("INSERT INTO jobs (title, issue, repo, agent) VALUES ('t', 'i', 'projeto', 'auto') RETURNING id")["id"]
        self.assertEqual(self.api.get(f"/api/jobs/{job}/vvpost").status_code, 404)
        git(self.repo, "switch", "-q", "-c", "vvbuilder/job-1")
        with open(os.path.join(self.repo, "b.txt"), "w") as f:
            f.write("job\n" * 5000)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "job")
        dados = self.bundle("refs/heads/vvbuilder/job-1", "^refs/heads/main")
        head = git(self.repo, "rev-parse", "HEAD")
        r = self.api.put(f"/api/worker/jobs/{job}/vvpost?branch=vvbuilder/job-1&head={head}", content=dados)
        self.assertEqual(r.json(), {"job": job, "bytes": len(dados)})
        antes, repo_vvpost.PARTE = repo_vvpost.PARTE, 100
        try:
            partes = []
            primeira = self.api.get(f"/api/jobs/{job}/vvpost?part=0").json()
            for i in range(primeira["parts"]):
                partes.append(base64.b64decode(self.api.get(f"/api/jobs/{job}/vvpost?part={i}").json()["data"]))
            self.assertGreater(primeira["parts"], 1)
            self.assertEqual((primeira["branch"], primeira["head"]), ("vvbuilder/job-1", head))
            self.assertEqual(b"".join(partes), dados)
            self.assertEqual(self.api.get(f"/api/jobs/{job}/vvpost?part={primeira['parts']}").status_code, 400)
        finally:
            repo_vvpost.PARTE = antes

    def test_a_previa_antes_da_aprovacao_volta_em_partes_e_marca_o_job(self):
        job = db.one("INSERT INTO jobs (title, issue, repo, agent) VALUES ('t', 'i', 'projeto', 'auto') RETURNING id")["id"]
        self.assertEqual(self.api.get(f"/api/jobs/{job}/vvpost/previa").status_code, 404)
        with open(os.path.join(self.repo, "b.txt"), "w") as f:
            f.write("prévia\n" * 3000)
        git(self.repo, "add", "-A")
        arvore = git(self.repo, "write-tree")
        head = git(self.repo, "commit-tree", arvore, "-p", "HEAD", "-m", "prévia")
        git(self.repo, "update-ref", "refs/vvbuilder/previa", head)
        dados = self.bundle("refs/vvbuilder/previa", "^refs/heads/main")
        self.assertEqual(self.sem_token.put(f"/api/worker/jobs/{job}/vvpost/previa?head={head}&base=main", content=dados).status_code, 401)
        self.assertEqual(self.api.put(f"/api/worker/jobs/{job}/vvpost/previa?head=xyz&base=main", content=dados).status_code, 400)
        self.assertEqual(self.api.put(f"/api/worker/jobs/99999/vvpost/previa?head={head}&base=main", content=dados).status_code, 404)
        r = self.api.put(f"/api/worker/jobs/{job}/vvpost/previa?head={head}&base=main", content=dados)
        self.assertEqual(r.json(), {"job": job, "head": head, "bytes": len(dados)})
        self.assertEqual(db.one("SELECT result FROM jobs WHERE id = %s", job)["result"]["previa_vvpost"],
                         {"head": head, "base": "main", "bytes": len(dados)})
        self.assertEqual(self.api.get(f"/api/jobs/{job}/vvpost/previa?expected={head}").status_code, 200)
        self.assertEqual(self.api.get(f"/api/jobs/{job}/vvpost/previa?expected=antigo").status_code, 409)
        antes, repo_vvpost.PARTE = repo_vvpost.PARTE, 100
        try:
            primeira = self.api.get(f"/api/jobs/{job}/vvpost/previa?part=0").json()
            self.assertGreater(primeira["parts"], 1)
            self.assertEqual((primeira["head"], primeira["base"]), (head, "main"))
            partes = [base64.b64decode(self.api.get(f"/api/jobs/{job}/vvpost/previa?part={i}").json()["data"]) for i in range(primeira["parts"])]
            self.assertEqual(b"".join(partes), dados)
            self.assertEqual(self.api.get(f"/api/jobs/{job}/vvpost/previa?part=-1").status_code, 400)
        finally:
            repo_vvpost.PARTE = antes
        # A prévia nova (gates de novo, depois do Fixer) troca a anterior.
        self.api.put(f"/api/worker/jobs/{job}/vvpost/previa?head={'b' * 40}&base=main", content=b"x")
        self.assertEqual(self.api.get(f"/api/jobs/{job}/vvpost/previa").json()["head"], "b" * 40)


if __name__ == "__main__":
    unittest.main()
