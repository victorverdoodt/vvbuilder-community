"""O passo spec antes do código (esteira nova especificar, auditoria de 09/12: o Planner não gravava nada e o Coder
escrevia o contrato junto com o código, então a documentação spec driven nunca vinha antes). Sem banco:

    cd orchestrator && python3 -m unittest tests.test_especificar
"""

import unittest
from unittest import mock

from app import esteira_nova, graph, grafo

JOB = {"id": 7, "repo": "r", "title": "t", "issue": "i", "agent": "opencode"}
PLANO = "Confirmação: o endpoint de pedidos passa a aceitar cupom.\n\nmudar src/pedidos.js\n\nTurnos: 30\nComplexidade: média"
RESUMO = "Proposta docs/propostas/cupom.md; requisito REQ-CUPOM; cenário loja/criarPedido/cupom-invalido-400."


class Especificar(unittest.TestCase):
    def rodar(self, ticket=None, ligada=True, resumo=RESUMO, erro=None, result=None):
        disp = mock.Mock(return_value={"summary": resumo}, side_effect=erro)
        with mock.patch.object(graph.db, "one", return_value={"ticket": ticket or {}, "result": result or {}}), \
             mock.patch.object(graph.esteira_nova, "ligada", return_value=ligada), \
             mock.patch.object(graph, "dispatch", disp), mock.patch.object(graph.db, "merge_result") as merge, \
             mock.patch.object(graph.db, "event"):
            return graph.especificar(JOB, PLANO), disp, merge

    def test_grava_a_spec_como_passo_de_codigo_antes_do_coder(self):
        texto, disp, merge = self.rodar()
        self.assertEqual(disp.call_args.args[1:3], ("spec", "code"))  # passo de código: o que ele grava fica na pasta
        prompt = disp.call_args.args[3]["prompt"]
        self.assertIn("src/pedidos.js", prompt)  # o plano vai no prompt
        for ferramenta in ("write_docs_page", "type: proposal", "type: requirement", "edit_project", "upsertScenario", "lint_project"):
            self.assertIn(ferramenta, prompt)
        self.assertTrue(texto.startswith(PLANO))
        self.assertIn("## Especificação gravada no VVPost (passo spec)", texto)
        self.assertIn("REQ-CUPOM", texto)
        self.assertEqual(merge.call_args.args[1], {"spec": RESUMO})

    def test_nada_a_especificar_segue_com_o_plano(self):
        texto, _, merge = self.rodar(resumo="Olhei o pedido.\nNada a especificar: só a cor do botão.")
        self.assertEqual(texto, PLANO)
        merge.assert_not_called()

    def test_desligada_ou_conflito_nao_roda(self):
        for ticket, ligada in (({}, False), ({"resolver_conflito": True}, True)):
            texto, disp, _ = self.rodar(ticket, ligada)
            self.assertEqual(texto, PLANO)
            disp.assert_not_called()

    def test_passo_que_falha_segue_com_o_plano(self):
        texto, _, _ = self.rodar(erro=graph.StepFailed("spec: caiu"))
        self.assertEqual(texto, PLANO)

    def test_retomada_reaproveita_a_spec_sem_rodar_de_novo(self):
        texto, disp, _ = self.rodar(result={"spec": RESUMO})
        disp.assert_not_called()
        self.assertIn(RESUMO, texto)

    def test_o_roteador_ainda_le_a_complexidade(self):
        texto, _, _ = self.rodar()
        self.assertEqual(graph.turnos_do_plano(texto), 30)

    def test_nome_conhecido(self):
        self.assertIn("especificar", esteira_nova.MUDANCAS)


class Desenho(unittest.TestCase):
    def test_especificar_fica_entre_o_plano_e_o_codigo(self):
        g = grafo.resolver({"ticket": {}, "flags": {"especificar"}, "vvcloud": False, "triagem": False, "revisor_paralelo": False})
        self.assertEqual(g["linha"][:3], ["plan", "spec", "code"])

    def test_desligada_nao_desenha(self):
        g = grafo.resolver({"ticket": {}, "flags": set(), "vvcloud": False, "triagem": False, "revisor_paralelo": False})
        self.assertNotIn("spec", [n["id"] for n in g["nos"]])


if __name__ == "__main__":
    unittest.main()
