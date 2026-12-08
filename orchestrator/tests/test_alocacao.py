"""A camada global (alocacao.py) e o simulador dela (alocacao_replay.py): as contas puras e os cenários em que a
proposta tem de ganhar da fila de hoje. Sem banco:

    cd orchestrator && python3 -m unittest tests.test_alocacao
"""

import unittest

from app import alocacao as al
from app import alocacao_replay as rp


class Contas(unittest.TestCase):
    def test_piso(self):
        self.assertEqual(al.piso(2), 0.15)
        self.assertAlmostEqual(al.piso(10), 0.06)
        self.assertEqual(al.piso(0), 0.15)

    def test_desbloqueio_pesa_a_distancia(self):
        dependentes = {"x": ["a", "b"], "a": ["c"]}
        cod = {"a": 1.0, "b": 1.0, "c": 2.0}
        self.assertEqual(al.desbloqueio("x", dependentes, cod), 1 + 1 + 0.5 * 2)
        self.assertEqual(al.desbloqueio("b", dependentes, cod), 0.0)

    def test_prioridade_envelhece_e_vence(self):
        p = al.Params()
        _, novo = al.prioridade(1.0, 0.0, 1.0, 0.0, 24, p)
        _, velho = al.prioridade(1.0, 0.0, 1.0, 24.0, 24, p)
        self.assertEqual(velho, 2 * novo)  # a = 1 dobra na espera máxima
        self.assertTrue(al.prioridade(1.0, 0.0, 1.0, 24.0, 24, p)[0])
        self.assertFalse(al.prioridade(1.0, 0.0, 1.0, 23.9, 24, p)[0])

    def test_esforco_nao_e_sjf_puro(self):
        # γ = 0,5: o item 4× maior perde só pela metade (raiz de 4), não 4×.
        _, pequeno = al.prioridade(1.0, 0.0, 1.0, 0.0, 24)
        _, grande = al.prioridade(1.0, 0.0, 4.0, 0.0, 24)
        self.assertAlmostEqual(pequeno / grande, 2.0)

    def test_amdahl(self):
        self.assertEqual(al.tempo(10, 20, 1), 30)
        self.assertEqual(al.tempo(10, 20, 4), 15)
        self.assertEqual(al.tempo(10, 20, 8, c_eff=2), 20)  # acima do c_eff não ganha

    def test_nucleos_concentra_com_a_fila_vazia_e_espalha_com_ela_cheia(self):
        self.assertEqual(al.nucleos(13.0, 9.47, 1.0, 0.0, 12, c_eff=12), 12)  # o DW3: fila vazia sobe até o teto
        self.assertEqual(al.nucleos(13.0, 9.47, 1.0, 0.0, 12, c_eff=4), 4)
        self.assertEqual(al.nucleos(5, 120, 1.0, 50.0, 12), 1)  # outra task rende muito mais: espalha
        meio = al.nucleos(5, 120, 3.0, 1.0, 12)
        self.assertTrue(1 < meio < 12, meio)  # o ganho marginal cai com Amdahl e para no meio

    def test_share_dominante(self):
        cap = {"cpu": 10.0, "mem": 100.0}
        self.assertEqual(al.share({"cpu": 2, "mem": 50}, cap), 0.5)
        self.assertEqual(al.share({"cpu": 2, "mem": 50}, cap, peso=2), 0.25)

    def test_alocar_da_o_piso_a_todos_e_respeita_a_capacidade(self):
        cap = {"cpu": 8.0}
        clientes = [al.Cliente("a"), al.Cliente("b"), al.Cliente("c")]
        pedidos = [al.Pedido(f"{k}{n}", k, 1, rho=1.0) for k in "abc" for n in range(10)]
        livre = {"cpu": 8.0}
        entrou = al.alocar(clientes, pedidos, cap, livre)
        self.assertEqual(len(entrou), 8)
        self.assertEqual(livre["cpu"], 0)
        por = {k: sum(1 for q in entrou if q.cliente == k) for k in "abc"}
        self.assertTrue(all(n >= 2 for n in por.values()), por)  # 0,15·8 = 1,2: cada um com pelo menos 2

    def test_vencido_entra_antes(self):
        cap = {"cpu": 1.0}
        pedidos = [al.Pedido("bom", "a", 1, rho=100.0), al.Pedido("velho", "a", 1, rho=0.1, vencido=True)]
        self.assertEqual([q.id for q in al.alocar([al.Cliente("a")], pedidos, cap, {"cpu": 1.0})], ["velho"])

    def test_valor_compra_no_maximo_um_fator(self):
        cap = {"cpu": 8.0}
        pedidos = [al.Pedido(f"v{n}", "alto", 1, valor=100.0) for n in range(10)] + [al.Pedido(f"n{n}", "normal", 1, valor=1.0) for n in range(10)]
        entrou = al.alocar([al.Cliente("alto"), al.Cliente("normal")], pedidos, cap, {"cpu": 8.0})
        alto = sum(1 for q in entrou if q.cliente == "alto")
        self.assertGreater(alto, 4)
        self.assertLessEqual(alto, 5)  # 1+β = 1,5: 5 contra 3, nunca os 8

    def test_divida_esquece(self):
        c = al.Cliente("a", uso={"cpu": 4.0})
        al.envelhecer([c], {"cpu": 4.0}, 1.0)
        self.assertAlmostEqual(c.divida, 1.0)
        c.uso = {}
        al.envelhecer([c], {"cpu": 4.0}, 24.0)
        self.assertAlmostEqual(c.divida, 0.5)


class Simulador(unittest.TestCase):
    """Os cenários obrigatórios do plano: a proposta ganha da fila de hoje onde a fila de hoje perde horas."""

    @classmethod
    def setUpClass(cls):
        cls.r = rp.rodar()

    def test_deterministico(self):
        self.assertEqual(rp.rodar(), self.r)

    def test_rajada_nao_deixa_o_constante_de_fora(self):
        r = self.r["rajada_vs_constante"]
        hoje, prop = r["hoje"]["clientes"]["constante"], r["proposta"]["clientes"]["constante"]
        self.assertLess(hoje["piso_cumprido"], 0.5)
        self.assertEqual(prop["piso_cumprido"], 1.0)
        self.assertLessEqual(prop["espera_p95_min"], 10)
        self.assertGreater(r["proposta"]["jain"], r["hoje"]["jain"])

    def test_grande_no_meio_sem_vencidos(self):
        r = self.r["grande_no_meio"]
        self.assertEqual(r["proposta"]["vencidos"], 0)
        self.assertGreater(r["sjf"]["espera_max_min"], 120)  # o SJF puro deixa o grande parado além da máxima
        self.assertLess(r["proposta"]["espera_max_min"], 120)
        self.assertLess(r["proposta"]["atraso_ponderado"], r["hoje"]["atraso_ponderado"])

    def test_desbloqueador_entrega_antes(self):
        r = self.r["desbloqueador"]
        self.assertLess(r["proposta"]["makespan_min"], r["hoje"]["makespan_min"])
        self.assertLess(r["proposta"]["atraso_ponderado"], r["hoje"]["atraso_ponderado"])

    def test_dw3_sobe_os_nucleos_com_a_maquina_livre(self):
        r = self.r["dw3_j2"]
        self.assertAlmostEqual(r["hoje"]["makespan_min"], 17.7, delta=0.1)  # 1065 s em -j 2
        self.assertLess(r["proposta"]["makespan_min"], 14.0)

    def test_valor_alto_nao_tira_o_piso_do_outro(self):
        r = self.r["valor_alto"]["proposta"]
        self.assertEqual(r["clientes"]["normal"]["piso_cumprido"], 1.0)
        self.assertLess(r["atraso_ponderado"], self.r["valor_alto"]["hoje"]["atraso_ponderado"])

    def test_tabela(self):
        t = rp.tabela(self.r)
        for nome in ("rajada_vs_constante", "grande_no_meio", "desbloqueador", "dw3_j2", "valor_alto"):
            self.assertIn(nome, t)


if __name__ == "__main__":
    unittest.main()
