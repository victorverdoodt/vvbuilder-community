"""O ponto de extensão da decisão na revisão do código (extensoes.decisao): a regra de aprovação por cliente do painel do
cliente (na nuvem) recusa antes de o job andar. Com VVBUILDER_TEST_DB:

    cd orchestrator && python3 -m unittest tests.test_decisao_extensao
"""

import os
import unittest
from unittest import mock

from fastapi import HTTPException

from app import api_jobs, conducao, db, extensoes

DB = os.environ.get("VVBUILDER_TEST_DB")


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class Decisao(unittest.TestCase):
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
        self.job = db.one("""INSERT INTO jobs (title, issue, repo, agent, max_fixes, require_approval, status)
                             VALUES ('t', 'i', 'app', 'claude', 0, true, 'awaiting_approval') RETURNING id""")["id"]
        self.vistas = []
        extensoes.pronto()
        self.antes = list(extensoes.decisao)

    def tearDown(self):
        extensoes.decisao[:] = self.antes

    def regra(self, job_id, d, quem):
        self.vistas.append((job_id, d["approved"], quem))
        if d["approved"]:
            raise HTTPException(403, "só o cliente aprova")

    def test_a_regra_recusa_a_aprovacao_e_o_job_nao_anda(self):
        extensoes.decisao.append(self.regra)
        with mock.patch.object(conducao, "start") as start, mock.patch("app.assumir.exigir_livre"):
            with self.assertRaises(HTTPException) as e:
                api_jobs.decide(self.job, api_jobs.Decision(approved=True))
            self.assertEqual(e.exception.status_code, 403)
            start.assert_not_called()
            api_jobs.decide(self.job, api_jobs.Decision(approved=False, changes=True, note="mude o teste"))
            start.assert_called_once()
        self.assertEqual(self.vistas, [(self.job, True, "operador"), (self.job, False, "operador")])

    def test_sem_regra_a_decisao_segue(self):
        with mock.patch.object(conducao, "start") as start, mock.patch("app.assumir.exigir_livre"):
            api_jobs.decide(self.job, api_jobs.Decision(approved=True))
        start.assert_called_once()


if __name__ == "__main__":
    unittest.main()
