"""Retomar um job parado (budget.resume) com artefato num passo que falhou: o passo sai, o artefato fica no job.
Regressão do DW3 (job 313): o retomar do projeto parado pelo teto de turnos dava 500 (artifacts_task_id_fkey). Contra
Postgres (VVBUILDER_TEST_DB):

    cd orchestrator && python3 -m unittest discover tests
"""

import os
import unittest
from unittest import mock

DB = os.environ.get("VVBUILDER_TEST_DB")
if DB:
    os.environ["DATABASE_URL"] = DB

from app import budget, db  # noqa: E402


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class Retomar(unittest.TestCase):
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

    def test_passo_falho_com_artefato(self):
        j = db.one("INSERT INTO jobs (title, issue, repo, agent, status) VALUES ('t', 'i', 'd/r', 'simulado', 'budget_exceeded') RETURNING id")["id"]
        t = db.one("INSERT INTO tasks (job_id, key, step, payload, status) VALUES (%s, 'fix-1', 'fix', '{}', 'failed') RETURNING id", j)["id"]
        db.q("INSERT INTO artifacts (job_id, task_id, name, kind, content) VALUES (%s, %s, 'caderno', 'text', 'x')", j, t)
        with mock.patch.object(budget, "_resume") as volta:
            budget.resume(j)
        volta.assert_called_once_with(j)
        self.assertIsNone(db.one("SELECT 1 FROM tasks WHERE id = %s", t))
        self.assertEqual(db.one("SELECT task_id, name FROM artifacts WHERE job_id = %s", j), {"task_id": None, "name": "caderno"})
        self.assertEqual(db.one("SELECT status FROM jobs WHERE id = %s", j)["status"], "running")

    def test_banco_antigo_ganha_a_referencia_nova(self):
        db.q("ALTER TABLE artifacts DROP CONSTRAINT artifacts_task_id_fkey")
        db.q("ALTER TABLE artifacts ADD CONSTRAINT artifacts_task_id_fkey FOREIGN KEY (task_id) REFERENCES tasks(id)")
        db.init()
        self.assertEqual(db.one("SELECT confdeltype FROM pg_constraint WHERE conname = 'artifacts_task_id_fkey'")["confdeltype"], "n")


if __name__ == "__main__":
    unittest.main()
