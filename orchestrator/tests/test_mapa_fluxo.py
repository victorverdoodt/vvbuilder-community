"""O mapa do fluxo validado antes do plano (esteira nova mapa_fluxo). DW3, 05/11: o item 28 levou ~22 h e 21 rodadas
indo de etapa em etapa, quase tudo por falta de medição antes do fix. Sem banco:

    cd orchestrator && python3 -m unittest tests.test_mapa_fluxo
"""

import unittest
from unittest import mock

from app import graph  # noqa: I001 (o graph carrega o grafo_plano)
from app import esteira_nova, grafo, grafo_plano

JOB = {"id": 7, "repo": "r", "title": "t", "issue": "i", "agent": "opencode"}
MAPA = "Validado: sim\n\n| etapa | ... |\n| troca | 0x80A1 = 2 |"
ITEM = {"kind": "projeto", "projeto": 1, "item": "28"}


class Mapear(unittest.TestCase):
    def rodar(self, ticket, ligada=True, result=None, resposta=None, erro=None):
        disp = mock.Mock(return_value=resposta or {"plan": MAPA}, side_effect=erro)
        with mock.patch.object(grafo_plano.db, "one", return_value={"ticket": ticket, "result": result or {}}), \
             mock.patch.object(grafo_plano.esteira_nova, "ligada", return_value=ligada), \
             mock.patch.object(graph, "dispatch", disp), mock.patch.object(grafo_plano.db, "merge_result") as merge, \
             mock.patch.object(grafo_plano.db, "event"):
            return grafo_plano.mapear_fluxo(JOB), disp, merge

    def test_item_de_projeto_ganha_o_mapa(self):
        mapa, disp, merge = self.rodar(ITEM)
        self.assertEqual(disp.call_args.args[1:3], ("fluxo", "plan"))
        self.assertIn("ponta a ponta", disp.call_args.args[3]["prompt"])
        self.assertEqual(mapa, MAPA)
        self.assertEqual(merge.call_args.args[1], {"fluxo": MAPA})

    def test_desligada_avulso_ou_conflito_nao_roda(self):
        for ticket, ligada in ((ITEM, False), ({"kind": "issue"}, True), ({**ITEM, "resolver_conflito": True}, True)):
            mapa, disp, _ = self.rodar(ticket, ligada)
            self.assertEqual(mapa, "")
            disp.assert_not_called()

    def test_a_pergunta_do_planner_reaproveita_o_mapa(self):
        mapa, disp, _ = self.rodar(ITEM, result={"fluxo": MAPA})
        self.assertEqual(mapa, MAPA)
        disp.assert_not_called()

    def test_passo_que_falha_segue_sem_o_mapa(self):
        mapa, _, _ = self.rodar(ITEM, erro=graph.StepFailed("fluxo: caiu"))
        self.assertEqual(mapa, "")


class NoPlano(unittest.TestCase):
    def test_o_mapa_vai_no_prompt_do_planner_e_no_fim_do_plano(self):
        plano = "Confirmação: o 28 passa.\n\nmudar src/troca.c\n\nTurnos: 30\nComplexidade: média"
        disp = mock.Mock(return_value={"plan": plano})
        with mock.patch.object(graph, "job_of", return_value=JOB), mock.patch.object(graph, "plan_step", return_value="sempre"), \
             mock.patch.object(grafo_plano, "mapear_fluxo", return_value=MAPA), mock.patch.object(graph, "dispatch", disp), \
             mock.patch.object(graph, "_ticket", return_value={}), mock.patch.object(graph, "pode_parar", return_value=False), \
             mock.patch.object(graph, "descobrir", side_effect=lambda job, t: t), mock.patch.object(graph, "confirmar"), \
             mock.patch.object(grafo_plano.db, "merge_result"):
            st = grafo_plano.plan({"job_id": 7})
        self.assertIn("0x80A1", disp.call_args.args[3]["prompt"])
        self.assertTrue(st["plan"].startswith(plano))
        self.assertIn("## Mapa do fluxo validado (passo fluxo)", st["plan"])  # e com o plano, no Coder e no Fixer
        self.assertEqual(graph.turnos_do_plano(st["plan"]), 30)


class Nomes(unittest.TestCase):
    def test_conhecido_e_no_grafo(self):
        self.assertIn("mapa_fluxo", esteira_nova.MUDANCAS)
        self.assertIn("fluxo", {s["id"] for s in grafo.SUBPASSOS})


if __name__ == "__main__":
    unittest.main()
