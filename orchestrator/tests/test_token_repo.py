"""O token do repositório para o passo que esperou (job 420 do DW3): o cache não dá token perto de vencer, e o worker
pede um novo pela rota do passo rodando. Contra Postgres (VVBUILDER_TEST_DB) para a rota.
"""

import os
import time
import unittest
from unittest import mock

DB = os.environ.get("VVBUILDER_TEST_DB")
if DB:
    os.environ["DATABASE_URL"] = DB

from fastapi import HTTPException  # noqa: E402

from app import api_worker, db, github  # noqa: E402


class Cache(unittest.TestCase):
    def tearDown(self):
        github._cache.clear()

    def test_token_com_menos_de_40_min_nao_sai_do_cache(self):
        github._cache[(1, "o/r")] = (time.time() + 1800, "velho")
        with mock.patch.object(github, "connection", return_value=({"installation_id": 9}, {})), \
                mock.patch.object(github, "app_jwt", return_value="jwt"), \
                mock.patch.object(github, "call", return_value={"token": "novo", "expires_at": "2099-01-01T00:00:00Z"}):
            self.assertEqual(github.installation_token(1, "o/r"), "novo")
        github._cache[(1, "o/r")] = (time.time() + 3500, "fresco")
        self.assertEqual(github.installation_token(1, "o/r"), "fresco")


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class Rota(unittest.TestCase):
    def setUp(self):
        from tests.test_drenagem import Drenagem
        Drenagem.setUp(self)
        self.addCleanup(Drenagem.tearDown, self)

    def test_so_o_passo_rodando_na_maquina(self):
        j = db.one("INSERT INTO jobs (title, issue, repo, agent) VALUES ('t', 'i', 'd/r', 'simulado') RETURNING id")
        t = db.one("INSERT INTO tasks (job_id, key, step, payload, status, worker) VALUES (%s, 'plan', 'plan', '{}', 'running', 'pc') "
                   "RETURNING id", j["id"])["id"]
        with mock.patch.object(api_worker, "repo_for_worker", return_value={"name": "d/r", "token": "tok"}):
            self.assertEqual(api_worker.task_repo_token(t, "pc"), {"token": "tok"})
            self.assertEqual(api_worker.task_repo_token(t, None), {"token": "tok"})  # worker do Compose
            with self.assertRaises(HTTPException) as e:
                api_worker.task_repo_token(t, "outra")
            self.assertEqual(e.exception.status_code, 409)
            db.q("UPDATE tasks SET status = 'done' WHERE id = %s", t)
            with self.assertRaises(HTTPException):
                api_worker.task_repo_token(t, "pc")
            with self.assertRaises(HTTPException) as e:
                api_worker.task_repo_token(t + 99, "pc")
            self.assertEqual(e.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()
