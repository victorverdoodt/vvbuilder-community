"""O bloqueante verificado por um modelo barato e o teto de 3 rodadas do Revisor (esteiras novas verificar_bloqueantes e
teto_revisor), e o seguimento dos bloqueantes de uma revisão para a outra. Do post de code review do time do Claude Code
(média de revisões até passar de 2,08 para 1,32). Sem banco:

    cd orchestrator && python3 -m unittest tests.test_revisor_verificado
"""

import unittest  # noqa: I001 (o graph vem antes: ele carrega o grafo_revisao)
from unittest import mock

from app import graph
from app import grafo_revisao

JOB = {"id": 7, "repo": "dw3", "agent": "opencode", "max_fixes": 10}


class Verificador(unittest.TestCase):
    def quem(self, who, regras=None):
        with mock.patch.object(grafo_revisao.esteira, "regras", return_value=regras or {}):
            return grafo_revisao.verificador(JOB, who)

    def test_irmao_barato_do_modelo_do_revisor(self):
        self.assertEqual(self.quem({"agent": "opencode", "model": "opencode-go/deepseek-v4-pro"}),
                         {"agent": "opencode", "model": "opencode-go/deepseek-v4-flash"})
        self.assertEqual(self.quem({"agent": "claude-code", "model": "claude-opus-5-5"}), {"agent": "claude-code", "model": "claude-haiku-5-5"})

    def test_sem_irmao_o_proprio_revisor_e_a_regra_manda(self):
        self.assertEqual(self.quem({"agent": "codex", "model": "gpt-5"}), {"agent": "codex", "model": "gpt-5"})
        self.assertEqual(self.quem({"agent": "codex"}, {"verificador": {"agent": "opencode", "model": "x/flash"}}),
                         {"agent": "opencode", "model": "x/flash"})

    def test_vai_no_pedido_so_com_a_esteira_nova(self):
        who = {"agent": "opencode", "model": "d/deepseek-v4-pro"}
        for ligada, esperado in ((True, True), (False, None)):
            with mock.patch.object(grafo_revisao.esteira_nova, "ligada", side_effect=lambda t, n, lig=ligada: lig and n == "verificar_bloqueantes"), \
                 mock.patch.object(grafo_revisao.regua, "contexto", return_value={"issue": "i", "plano": "", "anteriores": ""}), \
                 mock.patch.object(grafo_revisao.esteira, "regras", return_value={}), mock.patch.object(graph, "revisor_passadas", return_value=1):
                pedido = grafo_revisao.pedido_da_revisao({**JOB, "title": "t"}, {}, who, {"plan": ""}, 0)
            self.assertEqual(pedido.get("verificar_bloqueantes"), esperado)
        with mock.patch.object(grafo_revisao.esteira, "regras", return_value={}):
            self.assertEqual(grafo_revisao.verificacao(JOB, {}, who)["verificador"]["model"], "d/deepseek-v4-flash")


ANTES = {"findings": [{"gravidade": "bloqueante", "arquivo": "a.c", "linha": 10, "classe": "nulo"},
         {"gravidade": "bloqueante", "arquivo": "b.c", "linha": 5, "classe": "limite"},
         {"gravidade": "importante", "arquivo": "c.c", "linha": 1}]}


class Seguimento(unittest.TestCase):

    def test_resolvido_e_persistiu(self):
        depois = [{"gravidade": "bloqueante", "arquivo": "a.c", "linha": 12, "reaberto": True}, {"gravidade": "menor", "arquivo": "b.c", "linha": 5}]
        self.assertEqual(grafo_revisao.seguimento(ANTES, depois), {"resolvidos": 1, "persistiram": 1, "classes": ["limite", "nulo"]})

    def test_sem_bloqueante_antes_nao_mede(self):
        self.assertIsNone(grafo_revisao.seguimento({"findings": [{"gravidade": "importante"}]}, []))


class Teto(unittest.TestCase):
    def teto(self, revisoes, ligada=True, ja=None):
        result = {"revisoes": revisoes, **({"teto_revisor": ja} if ja else {})}
        with mock.patch.object(grafo_revisao.esteira_nova, "ligada", return_value=ligada), \
             mock.patch.object(graph, "_ticket", return_value={"kind": "projeto"}), \
             mock.patch.object(grafo_revisao.db, "one", return_value={"result": result}), \
             mock.patch.object(grafo_revisao.db, "merge_result") as merge, mock.patch.object(grafo_revisao.db, "event"), \
             mock.patch("app.espera_nota.esperar") as esperar:
            return grafo_revisao.teto_do_revisor(JOB), esperar, merge

    def test_terceira_revisao_com_bloqueante_espera_a_nota(self):
        tres = [{"round": i, "blocking": 1} for i in range(3)]
        parou, esperar, merge = self.teto(tres)
        self.assertTrue(parou)
        self.assertFalse(esperar.call_args.args[1].agora)  # o passo em curso (nenhum) não é cancelado; o próximo fix espera
        self.assertEqual(merge.call_args.args[1], {"teto_revisor": 3})

    def test_abaixo_do_teto_em_paralelo_desligada_ou_ja_avisado(self):
        dois = [{"round": 0, "blocking": 1}, {"round": 1, "blocking": 2}, {"round": 2, "blocking": 1, "paralelo": True}, {"round": 3, "blocking": 0}]
        self.assertFalse(self.teto(dois)[0])
        tres = [{"round": i, "blocking": 1} for i in range(3)]
        self.assertFalse(self.teto(tres, ligada=False)[0])
        self.assertFalse(self.teto(tres, ja=3)[0])  # com a nota do gerente, segue


if __name__ == "__main__":
    unittest.main()
