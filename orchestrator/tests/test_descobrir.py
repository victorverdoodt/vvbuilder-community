"""O passo discover antes do código (esteira nova descobrir, seção 3.14 do artigo do DW3: 23 mensagens do dono de
orientação técnica, "consulte o oráculo", "o overlay está no Ghidra"). Sem banco:

    cd orchestrator && python3 -m unittest tests.test_descobrir
"""

import json
import unittest
from unittest import mock

from app import esteira_nova, graph, projetos

JOB = {"id": 7, "repo": "r", "title": "t", "issue": "i", "agent": "opencode"}
PLANO = "Confirmação: o m7 passa.\n\nmudar src/m7.c\n\nTurnos: 30\nComplexidade: média"


def backlog(**extra):
    return json.dumps({"itens": [{"id": "62", "titulo": "t", "descricao": "d", "criterio": "c", **extra}]})


class Backlog(unittest.TestCase):
    def test_o_item_marca_descobrir(self):
        self.assertTrue(projetos.ler_backlog(backlog(descobrir=True), 10)[0]["descobrir"])
        self.assertNotIn("descobrir", projetos.ler_backlog(backlog(descobrir="sim"), 10)[0])

    def test_nomes_conhecidos(self):
        self.assertEqual(esteira_nova.normalizar(["documentar", "descobrir"]), ["descobrir", "documentar"])


class Descobrir(unittest.TestCase):
    def rodar(self, ticket, ligada=True, resposta=None, erro=None):
        disp = mock.Mock(return_value=resposta or {"plan": "- src/m7.c:40 confirmada (oráculo: 0x8001)"}, side_effect=erro)
        with mock.patch.object(graph.db, "one", return_value={"ticket": ticket}), \
             mock.patch.object(graph.esteira_nova, "ligada", return_value=ligada), \
             mock.patch.object(graph, "dispatch", disp), mock.patch.object(graph.db, "merge_result") as merge, \
             mock.patch.object(graph.db, "event"):
            return graph.descobrir(JOB, PLANO), disp, merge

    def test_item_marcado_ganha_as_descobertas_no_fim_do_plano(self):
        texto, disp, merge = self.rodar({"kind": "projeto", "projeto": 1, "descobrir": True})
        self.assertEqual(disp.call_args.args[1:3], ("discover", "plan"))
        self.assertIn("src/m7.c", disp.call_args.args[3]["prompt"])  # o plano vai no prompt
        self.assertTrue(texto.startswith(PLANO))
        self.assertIn("## Descobertas (passo discover)", texto)
        self.assertIn("0x8001", merge.call_args.args[1]["descobertas"])

    def test_desligada_ou_item_sem_marca_nao_roda(self):
        for ticket, ligada in (({"kind": "projeto", "projeto": 1, "descobrir": True}, False), ({"kind": "projeto", "projeto": 1}, True)):
            texto, disp, _ = self.rodar(ticket, ligada)
            self.assertEqual(texto, PLANO)
            disp.assert_not_called()

    def test_passo_que_falha_segue_com_o_plano(self):
        texto, _, _ = self.rodar({"kind": "projeto", "projeto": 1, "descobrir": True}, erro=graph.StepFailed("discover: caiu"))
        self.assertEqual(texto, PLANO)

    def test_o_roteador_ainda_le_a_complexidade(self):
        texto, _, _ = self.rodar({"kind": "projeto", "projeto": 1, "descobrir": True})
        self.assertEqual(graph.turnos_do_plano(texto), 30)
        self.assertTrue(graph.roteador.PLANO.search(texto))


if __name__ == "__main__":
    unittest.main()
