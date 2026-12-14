"""Fila justa entre clientes (api_worker.ORDEM): um cliente com a fila cheia não segura os outros. A vaga vai primeiro ao
cliente com menos passos rodando; o deploy, a release e a tag do app continuam na frente de tudo. Sem cliente (uma
instalação só), a ordem é a de antes: a prioridade do passo e a chegada. Roda contra Postgres (VVBUILDER_TEST_DB):

    cd orchestrator && python3 -m unittest tests.test_fila_justa
"""

import os
import unittest
from unittest import mock

DB = os.environ.get("VVBUILDER_TEST_DB")
if DB:
    os.environ["DATABASE_URL"] = DB

from app import largada  # noqa: F401
from app import api_worker, clients, db, diagnostico  # noqa: E402


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class FilaJusta(unittest.TestCase):
    def setUp(self):
        # A largada escalonada (largada.py) segura passos iguais de propósito; aqui a fila é a de antes.
        p = mock.patch.object(largada, "LARGADA_S", 0)
        p.start()
        self.addCleanup(p.stop)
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
        from app import esteira, leases
        esteira.init()
        db.script(leases.SCHEMA)
        self.cliente = {}
        for nome in ("grande", "pequeno"):
            self.cliente[nome] = db.one("INSERT INTO clients (name) VALUES (%s) RETURNING id", nome)["id"]
            db.q("INSERT INTO repos (name, kind, client_id) VALUES (%s, 'github', %s)", f"{nome}/r", self.cliente[nome])
        db.q("INSERT INTO repos (name, kind) VALUES ('sem/r', 'github')")
        for i in range(4):
            db.q("INSERT INTO workers (name, last_seen, info) VALUES (%s, now(), '{}')", f"w{i}")
        self.patches = [mock.patch.object(api_worker, "repo_for_worker", side_effect=lambda r: {"name": r, "kind": "github"}),
                        mock.patch.object(clients, "for_worker", return_value=None)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def job(self, repo: str, step: str = "code") -> int:
        j = db.one("INSERT INTO jobs (title, issue, repo, agent, ticket) VALUES ('t', 'i', %s, 'simulado', '{}') RETURNING id", repo)
        db.q("INSERT INTO tasks (job_id, key, step, payload) VALUES (%s, %s, %s, %s)", j["id"], step, step,
             db.j({"step": step, "job": {"id": j["id"], "repo": repo}}))
        return j["id"]

    def claim(self, nome: str) -> int | None:
        r = api_worker.claim(api_worker.Claim(name=nome, requeue=False), None)
        return r["job"]["id"] if isinstance(r, dict) else None

    def test_cliente_com_a_fila_cheia_nao_segura_o_outro(self):
        grande = [self.job("grande/r") for _ in range(5)]
        pequeno = self.job("pequeno/r")
        self.assertEqual(self.claim("w0"), grande[0])
        # O grande já tem um passo rodando; o pequeno, que chegou depois, não espera os outros quatro.
        self.assertEqual(self.claim("w1"), pequeno)
        self.assertEqual(self.claim("w2"), grande[1])

    def test_deploy_continua_na_frente(self):
        primeiro = self.job("grande/r")
        self.assertEqual(self.claim("w0"), primeiro)
        code = self.job("pequeno/r")
        deploy = self.job("grande/r", step="deploy")
        self.assertEqual(self.claim("w1"), deploy)
        self.assertEqual(self.claim("w2"), code)

    def test_sem_cliente_a_ordem_e_a_de_antes(self):
        jobs = [self.job("sem/r") for _ in range(3)]
        fix = self.job("sem/r", step="fix")
        self.assertEqual([self.claim(f"w{i}") for i in range(4)], [fix, *jobs])

    def test_a_fila_do_painel_e_o_diagnostico_seguem_a_mesma_ordem(self):
        primeiro = self.job("grande/r")
        self.assertEqual(self.claim("w0"), primeiro)
        outro = self.job("grande/r")
        pequeno = self.job("pequeno/r")
        fila = [r["job_id"] for r in db.q(f"""SELECT t.job_id FROM tasks t JOIN jobs j ON j.id = t.job_id
                                              WHERE t.status = 'queued' ORDER BY {api_worker.ORDEM}""")]
        self.assertEqual(fila, [pequeno, outro])
        from app.api_jobs import queue
        self.assertEqual([r["job_id"] for r in queue() if r["status"] == "queued"], [pequeno, outro])
        t = db.one("SELECT id FROM tasks WHERE job_id = %s", outro)["id"]
        self.assertEqual(diagnostico.na_frente(t), 1)


if __name__ == "__main__":
    unittest.main()
