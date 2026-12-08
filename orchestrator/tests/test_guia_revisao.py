"""O guia de revisão (guia_revisao.py): vai no pedido do Revisor com o modelo barato, fica no resultado da revisão e
entra recolhido no corpo do PR, sem o código quando não cabe. Sem banco:

    cd orchestrator && python3 -m unittest tests.test_guia_revisao
"""

import unittest  # noqa: I001 (o graph vem antes: ele carrega o grafo_revisao)
from unittest import mock

from app import graph
from app import grafo_revisao, guia_revisao

GUIA = {"arquivos": 2, "faltaram": 0, "paradas": [
    {"titulo": "O limite vem do provedor", "resumo": "Antes fixo, agora lido.", "atencao": {"tipo": "troca", "nota": "mais uma leitura"},
     "trechos": [{"arquivo": "app/l.py", "inicio": 3, "fim": 5, "legenda": "a leitura", "codigo": "a = 1\n```\nb = 2"}],
     "arquivos": [{"arquivo": "README.md", "nota": "doc"}]}]}


class NoPr(unittest.TestCase):
    def test_recolhido_com_o_codigo_e_a_atencao(self):
        md = guia_revisao.markdown(GUIA)
        self.assertIn("<details><summary><b>Guia de revisão</b>: 1 parada", md)
        self.assertIn("#### 1. O limite vem do provedor", md)
        self.assertIn("> **Olhe com atenção (uma troca):** mais uma leitura", md)
        self.assertIn("````python\na = 1\n```\nb = 2\n````", md)  # a cerca maior que a crase do código
        self.assertIn("- `README.md`: doc", md)
        self.assertEqual(guia_revisao.markdown(None), "")
        self.assertEqual(guia_revisao.markdown({"paradas": []}), "")

    def test_grande_vai_sem_o_codigo(self):
        grande = {**GUIA, "paradas": [{**GUIA["paradas"][0], "trechos": [{**GUIA["paradas"][0]["trechos"][0], "codigo": "x" * 30000}]}]}
        md = guia_revisao.markdown(grande)
        self.assertNotIn("xxxx", md)
        self.assertIn("`app/l.py:3-5` a leitura", md)

    def test_corpo_do_pr_leva_o_guia(self):
        with mock.patch.object(graph.db, "one", return_value={"ticket": {}}):
            corpo = graph.pr_body({"id": 3, "agent": "codex"}, {"score": 90, "critique": {"agent": "codex", "verdict": "aprovar", "guia": GUIA}})
        self.assertIn("Guia de revisão", corpo)


class NoPedido(unittest.TestCase):
    def test_pedido_leva_o_modelo_barato(self):
        who = {"agent": "claude-code", "model": "claude-opus-5-5"}
        with mock.patch.object(grafo_revisao.esteira_nova, "ligada", return_value=False), \
             mock.patch.object(grafo_revisao.regua, "contexto", return_value={"issue": "i", "plano": "", "anteriores": ""}), \
             mock.patch.object(grafo_revisao.esteira, "regras", return_value={}), mock.patch.object(graph, "revisor_passadas", return_value=1):
            pedido = grafo_revisao.pedido_da_revisao({"id": 7, "repo": "r", "agent": "claude-code", "title": "t"}, {}, who, {"plan": ""}, 0)
            self.assertEqual(pedido["guia"], {"agent": "claude-code", "model": "claude-haiku-5-5"})
            with mock.patch.object(guia_revisao, "LIGADO", False):
                self.assertNotIn("guia", grafo_revisao.pedido_da_revisao({"id": 7, "repo": "r", "agent": "claude-code", "title": "t"}, {}, who, {"plan": ""}, 0))


if __name__ == "__main__":
    unittest.main()
