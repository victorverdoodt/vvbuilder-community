"""O Cancelar que chega enquanto o passo se monta vale (db.job_rodando): o _dispatch checava o cancelamento só no começo e
depois punha o job em running sem condição. DW3, 09/11: o job 521, aberto 10 s antes de o Retomar do 498 adotar o item,
foi cancelado pela adoção enquanto o prompt do plano levava 59 s; voltou a running e o plano entrou na fila.

    cd orchestrator && VVBUILDER_TEST_DB=... python3 -m unittest tests.test_cancelar_corrida
"""

import os
import unittest
from unittest import mock

from app import graph

JOB = {"id": 5, "title": "t", "issue": "i", "repo": "r", "agent": "opencode"}


class CancelarNaMontagem(unittest.TestCase):
    def test_cancelado_durante_a_montagem_tira_o_passo_da_fila(self):
        qs = []
        with mock.patch.object(graph.db, "one", return_value={"status": "running", "ticket": {}}), \
             mock.patch.object(graph.db, "q", side_effect=lambda sql, *a: qs.append(sql) or []), \
             mock.patch.object(graph.db, "job_rodando", return_value=False) as rodando, \
             mock.patch.object(graph.db, "event") as evento, \
             mock.patch.object(graph, "extra_do_passo", return_value=({}, {})):
            with self.assertRaises(graph.Cancelled):
                graph._dispatch(JOB, "plan", "plan", {}, 600)
        rodando.assert_called_once_with(5, current_step="plan")
        self.assertTrue(any("INSERT INTO tasks" in s for s in qs))
        self.assertTrue(any("status = 'cancelled'" in s and "UPDATE tasks" in s for s in qs))
        self.assertFalse(evento.called)  # nem o "na fila do execution plane"


@unittest.skipUnless(os.environ.get("VVBUILDER_TEST_DB"), "precisa do Postgres (VVBUILDER_TEST_DB)")
class JobRodando(unittest.TestCase):
    def setUp(self):
        from app import db
        from tests.test_cache_por_cli import CachePorCli
        CachePorCli.setUp(self)  # o Postgres de teste, do zero
        self.db = db
        self.id = db.one("INSERT INTO jobs (title, issue, repo, agent, status) VALUES ('t', 'i', 'r', 'opencode', 'queued') "
                         "RETURNING id")["id"]

    def test_nao_desfaz_o_cancelar(self):
        self.assertTrue(self.db.job_rodando(self.id, current_step="plan"))
        self.assertEqual(self.db.one("SELECT status, current_step FROM jobs WHERE id = %s", self.id),
                         {"status": "running", "current_step": "plan"})
        self.db.set_job(self.id, status="cancelled", current_step=None)
        self.assertFalse(self.db.job_rodando(self.id, current_step="code"))
        self.assertEqual(self.db.one("SELECT status FROM jobs WHERE id = %s", self.id)["status"], "cancelled")


if __name__ == "__main__":
    unittest.main()
