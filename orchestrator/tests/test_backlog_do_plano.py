"""O backlog do planejamento conferido nos gates (grafo_gates.backlog_do_plano): o que o projeto não leria depois do
merge vira um gate que falha e vai para o Fixer. Vídeo, job 530 (10/11): tipos inválidos em recursos_necessarios. Sem banco.

    cd orchestrator && python3 -m unittest discover tests
"""

import json
import unittest
from unittest import mock

from app import graph, grafo_gates, projetos

ITEM = {"id": "1", "titulo": "t", "descricao": "d", "criterio": "c"}


def gates(texto):
    return {"ok": True, "gates": {"tests": {"ok": True}}, "arquivos": {projetos.BACKLOG: texto}}


class BacklogDoPlano(unittest.TestCase):
    def test_backlog_valido_passa_e_o_texto_nao_fica_no_resultado(self):
        r = grafo_gates.backlog_do_plano(gates(json.dumps({"itens": [ITEM]})))
        self.assertTrue(r["ok"])
        self.assertNotIn("arquivos", r)

    def test_tipo_de_recurso_invalido_falha_o_gate(self):
        item = {**ITEM, "recursos_necessarios": [{"tipo": "video", "para": "x"}]}
        r = grafo_gates.backlog_do_plano(gates(json.dumps({"itens": [item]})))
        self.assertFalse(r["ok"])
        self.assertFalse(r["gates"]["backlog"]["ok"])
        self.assertIn("recursos_necessarios", r["gates"]["backlog"]["output"])
        self.assertTrue(r["gates"]["tests"]["ok"])

    def test_sem_backlog_falha(self):
        r = grafo_gates.backlog_do_plano(gates(None))
        self.assertFalse(r["ok"])
        self.assertIn("não deixou", r["gates"]["backlog"]["output"])

    def test_worker_de_antes_fica_como_estava(self):
        self.assertEqual(grafo_gates.backlog_do_plano({"ok": True, "gates": {}}), {"ok": True, "gates": {}})

    def test_so_o_planejamento_pede_o_arquivo(self):
        for ticket, pede in (({"kind": "projeto", "fase": "planejamento"}, True), ({"kind": "projeto", "fase": "execucao"}, False),
                             ({"kind": "github_issues"}, False)):
            with mock.patch.object(graph, "_ticket", return_value=ticket):
                self.assertEqual(bool(grafo_gates.ler_backlog_do_plano({"id": 530})), pede, ticket)


if __name__ == "__main__":
    unittest.main()
