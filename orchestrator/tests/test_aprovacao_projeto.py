"""Aprovação automática do item de projeto (graph.aprovacao_automatica; pedido do DW3, 03/11: os PRs #41, #42 e #44
entraram com o Revisor dizendo "mudar" e achados importantes). Sem banco:

    cd orchestrator && python3 -m unittest tests.test_aprovacao_projeto
"""

import unittest
from unittest import mock

from app import graph

TICKET = {"kind": "projeto", "projeto": 3, "fase": "execucao", "item": "41"}
IMPORTANTE = {"gravidade": "importante", "arquivo": "src/digimon.c", "texto": "duplica o Digimon ao trocar"}
MUDAR = {"verdict": "mudar", "findings": [IMPORTANTE, {"gravidade": "sugestao", "texto": "nome"}]}


def one(regra):
    def f(sql, *a):
        if "FROM projetos" in sql:
            return {"aprovacao_automatica": regra}
        return {"ticket": TICKET}
    return f


class Revisao(unittest.TestCase):
    def review(self, regra, state):
        with mock.patch.object(graph, "job_of", return_value={"id": 7, "repo": "r", "require_approval": False}), \
             mock.patch.object(graph.db, "one", side_effect=one(regra)), \
             mock.patch.object(graph.db, "event"), mock.patch.object(graph.db, "set_job"), \
             mock.patch.object(graph.esteira, "regras", return_value={"auto_approve_score": 90}), \
             mock.patch.object(graph, "interrupt", return_value={"approved": False, "by": "pessoa"}) as humano:
            r = graph.review({"job_id": 7, "score": 80, "gates": {"ok": True}, **state})
        return r["approval"], humano.called

    def test_mudar_com_importante_nao_junta_no_padrao(self):
        aprov, humano = self.review(None, {"critique": MUDAR, "fix_importantes": True})
        self.assertTrue(humano)
        self.assertEqual(aprov["by"], "pessoa")

    def test_sem_bloqueantes_junta_como_antes(self):
        aprov, humano = self.review("sem_bloqueantes", {"critique": MUDAR})
        self.assertFalse(humano)
        self.assertEqual(aprov["by"], "projeto #3")

    def test_aprovar_com_importante_junta(self):
        aprov, humano = self.review(None, {"critique": {**MUDAR, "verdict": "aprovar"}})
        self.assertFalse(humano)

    def test_nunca_sempre_espera_uma_pessoa(self):
        _, humano = self.review("nunca", {"critique": {"verdict": "aprovar", "findings": []}})
        self.assertTrue(humano)


class RodadaDosImportantes(unittest.TestCase):
    def rota(self, regra, state):
        with mock.patch.object(graph, "job_of", return_value={"id": 7, "repo": "r", "max_fixes": 3}), \
             mock.patch.object(graph.db, "one", side_effect=one(regra)), mock.patch.object(graph.db, "event"):
            return graph.after_critique({"job_id": 7, "fixes": 1, **state})

    def test_primeira_resposta_e_uma_rodada_de_fix(self):
        self.assertEqual(self.rota(None, {"critique": MUDAR}), "fix")
        self.assertEqual(self.rota("nunca", {"critique": MUDAR}), "fix")

    def test_uma_rodada_so(self):
        self.assertEqual(self.rota(None, {"critique": MUDAR, "fix_importantes": True}), "score")

    def test_sem_bloqueantes_nao_corrige_importante(self):
        self.assertEqual(self.rota("sem_bloqueantes", {"critique": MUDAR}), "score")

    def test_o_fixer_recebe_os_importantes(self):
        texto = graph.critique_text(MUDAR, importantes=True)
        self.assertIn("duplica o Digimon", texto)
        self.assertNotIn("bloqueantes acima", texto)
        self.assertNotIn("duplica o Digimon", graph.critique_text(MUDAR))


if __name__ == "__main__":
    unittest.main()
