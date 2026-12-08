"""O Planner que vê o item pronto num checkpoint herdado não fecha o job: o código da tentativa anterior não entrou na
main (vídeo, 10/11: o 660 fechou como nothing_to_do sobre o código do 648). Sem banco:

    cd orchestrator && python3 -m unittest tests.test_plano_herdado
"""

import unittest
from unittest import mock

from app import graph  # noqa: I001 (o graph carrega o grafo_plano)
from app import grafo_plano

JOB = {"id": 660, "repo": "r", "title": "protótipo", "issue": "i", "agent": "opencode"}
NADA = "Nada a fazer: o protótipo já está implementado e todos os critérios passam."


class PlanoHerdado(unittest.TestCase):
    def _plan(self, herdou: bool):
        with mock.patch.object(graph, "job_of", return_value=JOB), mock.patch.object(graph, "plan_step", return_value="sempre"), \
             mock.patch.object(grafo_plano, "mapear_fluxo", return_value=""), \
             mock.patch.object(graph, "dispatch", return_value={"plan": NADA}), \
             mock.patch.object(graph, "_ticket", return_value={}), mock.patch.object(graph, "pode_parar", return_value=True), \
             mock.patch.object(graph, "parada_do_plano", return_value=("nada", "o protótipo já está implementado")), \
             mock.patch.object(grafo_plano, "_relatado_por_pessoa", return_value=False), \
             mock.patch.object(grafo_plano, "herdou_codigo", return_value=herdou), \
             mock.patch.object(graph, "descobrir", side_effect=lambda job, t: t), mock.patch.object(graph, "confirmar"), \
             mock.patch.object(grafo_plano.db, "merge_result"), mock.patch.object(grafo_plano.db, "event"):
            return grafo_plano.plan({"job_id": 660})

    def test_herdado_segue_para_o_codigo(self):
        st = self._plan(True)
        self.assertEqual(st["nothing"], "")
        self.assertEqual(grafo_plano.after_plan(st), "code")
        self.assertIn(grafo_plano.HERDADO_NOTA, st["plan"])

    def test_sem_herança_fecha_como_antes(self):
        st = self._plan(False)
        self.assertEqual(grafo_plano.after_plan(st), "nothing")


class HerdouCodigo(unittest.TestCase):
    def test_le_o_patch_do_checkpoint_herdado(self):
        with mock.patch.object(grafo_plano.db, "one", return_value={"n": 1200}) as one:
            self.assertTrue(grafo_plano.herdou_codigo(660))
        self.assertIn("herdado:", one.call_args.args[0])
        with mock.patch.object(grafo_plano.db, "one", return_value=None):
            self.assertFalse(grafo_plano.herdou_codigo(660))
