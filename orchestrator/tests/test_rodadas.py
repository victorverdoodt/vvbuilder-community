"""Voltar a uma rodada (rodadas.py): o checkpoint de cada Coder e Fixer fica guardado, a lista mostra o tamanho de cada
um, e voltar põe o estado da rodada no checkpoint do job com "forcar", que o próximo passo recebe uma vez. Contra
Postgres (VVBUILDER_TEST_DB):

    cd orchestrator && VVBUILDER_TEST_DB=... python3 -m unittest tests.test_rodadas
"""

import os
import unittest
from unittest import mock

from fastapi import HTTPException

PATCH = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1,2 @@\n-x\n+y\n+z\n"


@unittest.skipUnless(os.environ.get("VVBUILDER_TEST_DB"), "precisa do Postgres (VVBUILDER_TEST_DB)")
class Rodadas(unittest.TestCase):
    def setUp(self):
        from app import api_worker, db, leases, rodadas
        from tests.test_cache_por_cli import CachePorCli
        CachePorCli.setUp(self)
        db.script(leases.SCHEMA)
        self.db, self.api, self.leases, self.rodadas = db, api_worker, leases, rodadas
        self.job = db.one("INSERT INTO jobs (title, issue, repo, agent, status) VALUES ('t', 'i', 'r', 'opencode', 'gates_failed') RETURNING id")["id"]

    def checkpoint(self, key, patch):
        t = self.db.one("INSERT INTO tasks (job_id, key, step, payload, worker) VALUES (%s, %s, 'fix', '{}', 'pc') RETURNING id", self.job, key)["id"]
        self.api.task_checkpoint(t, self.api.Checkpoint(base="b" * 40, patch=patch))

    def test_guarda_as_rodadas_e_volta_com_forcar(self):
        self.checkpoint("code", PATCH)
        self.checkpoint("gates-0", PATCH + "lixo")  # não é rodada
        self.checkpoint("fix-1", PATCH + PATCH.replace("a.py", "b.py"))
        lista = self.rodadas.listar(self.job)
        self.assertEqual([r["task_key"] for r in lista["rodadas"]], ["code", "fix-1"])
        self.assertEqual({k: lista["rodadas"][0][k] for k in ("arquivos", "mais", "menos")}, {"arquivos": 1, "mais": 2, "menos": 1})
        self.assertEqual((lista["pode_voltar"], lista["atual"]), (True, "fix-1"))
        with mock.patch("app.api_jobs.retomar_nos_gates") as retomar:
            self.rodadas.voltar(self.job, "code")
        retomar.assert_called_once_with(self.job)
        cp = self.leases.checkpoint_info(self.job)
        self.assertEqual((cp["task_key"], cp["forcar"]), ("code", True))
        self.assertEqual(self.db.one("SELECT patch FROM job_checkpoints WHERE job_id = %s", self.job)["patch"], PATCH)
        # O passo seguinte manda o próprio checkpoint: o forcar sai.
        self.checkpoint("fix-2", PATCH)
        self.assertFalse(self.leases.checkpoint_info(self.job)["forcar"])

    def test_so_job_parado_volta(self):
        self.checkpoint("code", PATCH)
        self.db.q("UPDATE jobs SET status = 'running' WHERE id = %s", self.job)
        with self.assertRaises(HTTPException) as e:
            self.rodadas.voltar(self.job, "code")
        self.assertEqual(e.exception.status_code, 409)
        self.db.q("UPDATE jobs SET status = 'failed' WHERE id = %s", self.job)
        with self.assertRaises(HTTPException) as e:
            self.rodadas.voltar(self.job, "fix-9")
        self.assertEqual(e.exception.status_code, 404)

    def test_guarda_so_as_mais_novas(self):
        with mock.patch.object(self.rodadas, "GUARDAR", 2):
            for k in ("code", "fix-1", "fix-2"):
                self.checkpoint(k, PATCH)
        self.assertEqual([r["task_key"] for r in self.rodadas.listar(self.job)["rodadas"]], ["fix-1", "fix-2"])


if __name__ == "__main__":
    unittest.main()
