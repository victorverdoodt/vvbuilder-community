"""O critério vira teste já no plano (esteira nova criterio_no_plano; DW3, job 421 do item 62: a prova forçava a jogada por
um hook e comparava o servidor com ele mesmo). Sem banco: o pedido ao Planner, a tabela honesta, a com hook reescrita
uma vez, o plano sem tabela, a flag desligada e a pergunta a mais do Auditor.

    cd orchestrator && python3 -m unittest tests.test_criterio
"""

import unittest
from unittest import mock

from app import graph  # noqa: I001 - o graph primeiro: ele importa os grafo_*
from app import grafo_auditoria, grafo_criterio

ITEM = {"id": "62", "criterio": "A jogada local sai do pad da instância A. As duas instâncias terminam a rodada com o mesmo "
        "resultado, lido da RAM de cada uma."}
JOB = {"id": 421, "repo": "r", "title": "Cartas em rede", "issue": "i", "agent": "opencode", "max_fixes": 2}
TICKET = {"kind": "projeto", "projeto": 1, "item": "62", "fase": "execucao"}
CAB = "## Testes do critério\n\n| # | frase | teste (arquivo e nome) | fonte da medida | confere |\n|---|---|---|---|---|\n"
HONESTA = (CAB + "| 1 | A jogada local sai do pad | tests/m7_test.py::test_jogada_pelo_pad | entrada: o pad de A pela rota do cenário "
           "(press e hold) | a carta sai da mão de A |\n| 2 | mesmo resultado | tests/m7_test.py::test_resultado | RAM de A e RAM de B, "
           "lidas separadas | sets e fase iguais |\n")
COM_HOOK = (CAB + "| 1 | A jogada local sai do pad | tests/m7_test.py::test_jogada | VVBUILDER_CARTAS_PASSAR força a escolha | "
            "a carta sai |\n| 2 | mesmo resultado | tests/m7_test.py::test_resultado | servidor | final.a == final.b |\n")
PLANO = "1. Ler o laço de cartas.\n2. Ligar a rota.\n\n{tabela}\nTurnos: 60\nConfirmação: as duas instâncias jogam pelo pad."


class Tabela(unittest.TestCase):
    def test_o_pedido_numera_as_frases(self):
        p = grafo_criterio.pedido(ITEM)
        self.assertIn("1. A jogada local sai do pad da instância A.", p)
        self.assertIn("2. As duas instâncias terminam", p)
        self.assertIn("Nunca um hook, uma variável de ambiente", p)

    def test_honesta_sem_problemas(self):
        linhas = grafo_criterio.ler(PLANO.format(tabela=HONESTA))
        self.assertEqual([l["n"] for l in linhas], [1, 2])
        self.assertIn("pad", linhas[0]["fonte"])
        self.assertEqual(grafo_criterio.problemas(linhas, 2), [])

    def test_hook_e_frase_faltando(self):
        prob = grafo_criterio.problemas(grafo_criterio.ler(PLANO.format(tabela=COM_HOOK)), 2)
        self.assertEqual(len(prob), 1)
        self.assertIn("controlada pela prova", prob[0])
        prob = grafo_criterio.problemas(grafo_criterio.ler(PLANO.format(tabela=HONESTA.split("| 2 |")[0])), 2)
        self.assertEqual(prob, ["faltam as frases 2"])


class NoPlano(unittest.TestCase):
    def rodar(self, plano, reescrita=None, ligada=True):
        disp = mock.Mock(return_value={"plan": reescrita or ""})
        with mock.patch.object(graph, "_ticket", return_value=TICKET), \
             mock.patch.object(grafo_criterio.esteira_nova, "ligada", side_effect=lambda t, n: ligada and n == "criterio_no_plano"), \
             mock.patch.object(grafo_criterio.regua, "item_do_job", return_value=ITEM), \
             mock.patch.object(graph, "dispatch", disp), mock.patch.object(graph.db, "event") as ev, \
             mock.patch.object(graph.db, "merge_result") as mr:
            out = grafo_criterio.no_plano(JOB, plano, JOB["issue"])
        self.eventos = " | ".join(str(c.args[2]) for c in ev.call_args_list)
        return out, disp, mr

    def test_honesta_segue_sem_reescrever(self):
        plano = PLANO.format(tabela=HONESTA)
        out, disp, mr = self.rodar(plano)
        self.assertEqual(out, plano)
        disp.assert_not_called()
        self.assertEqual(mr.call_args.args[1]["testes_criterio"]["problemas"], [])

    def test_com_hook_o_planner_reescreve_a_tabela(self):
        out, disp, mr = self.rodar(PLANO.format(tabela=COM_HOOK), reescrita=HONESTA)
        self.assertEqual(disp.call_args.args[1], "plan-criterio-1")
        self.assertIn("controlada pela prova", disp.call_args.args[3]["prompt"])
        self.assertNotIn("VVBUILDER_CARTAS_PASSAR", out)
        self.assertIn("entrada: o pad de A", out)
        self.assertIn("Confirmação: as duas instâncias", out)  # o resto do plano fica
        self.assertEqual(mr.call_args.args[1]["testes_criterio"]["problemas"], [])

    def test_reescrita_que_nao_resolve_segue_com_aviso(self):
        out, disp, mr = self.rodar(PLANO.format(tabela=COM_HOOK), reescrita=COM_HOOK)
        self.assertEqual(disp.call_count, grafo_criterio.REESCRITAS)
        self.assertTrue(mr.call_args.args[1]["testes_criterio"]["problemas"])
        self.assertIn("a auditoria da prova confere o resto", self.eventos)

    def test_plano_sem_tabela_ganha_a_reescrita_no_fim(self):
        out, _, _ = self.rodar("1. Fazer.\nConfirmação: x.", reescrita=HONESTA)
        self.assertTrue(out.rstrip().endswith("sets e fase iguais |"))

    def test_desligada_nao_mexe(self):
        out, disp, mr = self.rodar("1. Fazer.", ligada=False)
        self.assertEqual(out, "1. Fazer.")
        disp.assert_not_called()
        mr.assert_not_called()


class Pedido(unittest.TestCase):
    def test_o_planner_recebe_o_pedido_fora_do_dado_externo(self):
        disp = mock.Mock(return_value={"plan": PLANO.format(tabela=HONESTA)})
        with mock.patch.object(graph, "job_of", return_value={**JOB, "require_approval": False}), \
             mock.patch.object(graph, "_ticket", return_value=TICKET), mock.patch.object(graph, "plan_step", return_value="sempre"), \
             mock.patch.object(grafo_criterio.esteira_nova, "ligada", side_effect=lambda t, n: n == "criterio_no_plano"), \
             mock.patch.object(grafo_criterio.regua, "item_do_job", return_value=ITEM), \
             mock.patch.object(graph, "dispatch", disp), mock.patch.object(graph, "descobrir", side_effect=lambda j, t: t), \
             mock.patch.object(graph, "confirmar"), mock.patch.object(graph, "pode_parar", return_value=False), \
             mock.patch.object(graph.db, "event"), mock.patch.object(graph.db, "merge_result"):
            graph.plan({"job_id": 421})
        prompt = disp.call_args_list[0].args[3]["prompt"]
        fim_externo = prompt.rindex("</dado-externo-")
        self.assertGreater(prompt.index("## Critério como teste"), fim_externo)


class Auditor(unittest.TestCase):
    def test_a_tabela_vira_pergunta_do_auditor(self):
        linhas = grafo_criterio.ler(PLANO.format(tabela=HONESTA))
        q = grafo_auditoria.perguntas({"auditoria": ["a jogada sai do pad?"]}, grafo_criterio.tabela(linhas))
        self.assertIn("6. a jogada sai do pad?", q)
        self.assertIn("7. O plano fixou", q)
        self.assertIn("tests/m7_test.py::test_resultado", q)
        self.assertEqual(grafo_auditoria.perguntas({}, ""), "")


if __name__ == "__main__":
    unittest.main()
