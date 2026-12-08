"""Os trajetos da esteira no benchmark sintético (sintetico_trajetos.py): forma e mecanismos como uma escolha só.

    cd orchestrator && python3 -m unittest tests.test_sintetico_trajetos
"""

from __future__ import annotations

import unittest
from dataclasses import replace

from app import mecanismos, sintetico as sn, sintetico_trajetos as st
from app.contexto import bracos


class Fatores(unittest.TestCase):
    def test_produto_por_passo(self):
        f = dict((p, (a, b, c)) for p, a, b, c in st.fatores(("orcamento", "filtro_saida")))
        self.assertEqual(f["code"], (0.9, 0.9, 1.0))
        self.assertEqual(f["plan"], (0.9, 1.0, 1.0))  # o filtro só no code e no fix
        self.assertEqual(st.fatores(()), ())

    def test_todo_trajeto_tem_fonte_e_mecanismo_conhecido(self):
        for t in st.TRAJETOS:
            self.assertTrue(t.fonte, t.nome)
            self.assertTrue(set(t.mecanismos) <= set(st.EFEITOS), t.nome)
            self.assertTrue(set(t.forma) <= set(sn.Receita.__dataclass_fields__), t.nome)
        self.assertTrue({v for v in st.CHAVE.values() if v} <= set(mecanismos.NOMES))


class Simulacao(unittest.TestCase):
    def test_sem_efeito_e_o_de_hoje(self):
        t = sn.tarefas("dw3", 30, 0)
        hoje = replace(sn.HOJE, tokens=True)
        a = [sn.simular_tarefa(x, hoje, sn.POLITICAS["regra"], 0)["usd"] for x in t]
        b = [sn.simular_tarefa(x, st.receita(st.TRAJETOS[0]), sn.POLITICAS["regra"], 0)["usd"] for x in t]
        self.assertEqual(a, b)

    def test_mecanismo_que_corta_token_gasta_menos_no_mesmo_sorteio(self):
        t = sn.tarefas("dw3", 30, 0)
        so_tokens = st.Trajeto("x", {}, ("orcamento", "filtro_saida"), "teste")
        hoje = sum(sn.simular_tarefa(x, st.receita(st.TRAJETOS[0]), sn.POLITICAS["regra"], 0)["usd"] for x in t)
        menos = sum(sn.simular_tarefa(x, st.receita(so_tokens), sn.POLITICAS["regra"], 0)["usd"] for x in t)
        self.assertLess(menos, hoje)

    def test_ranking_e_bracos(self):
        r = st.rodar("dw3", "regra", 40, 1)
        self.assertEqual(set(r["receitas"]), {t.nome for t in st.TRAJETOS})
        self.assertIn("fonte", r["receitas"]["agentless"])
        self.assertEqual(r["efeitos"]["indice"]["origem"], "prior")
        for nome, b in r["bracos"].items():
            self.assertTrue(r["receitas"][nome]["candidata"])
            self.assertTrue(set(b["mecanismos"]) <= set(mecanismos.NOMES))

    def test_deterministico(self):
        self.assertEqual(st.rodar("operador", "regra", 30, 1)["receitas"]["hoje"]["valor"],
                         st.rodar("operador", "regra", 30, 1)["receitas"]["hoje"]["valor"])


class Campanha(unittest.TestCase):
    def test_trajeto_vira_braco_com_plano(self):
        b = bracos.bracos(["trajeto:agentless", "trajeto:contexto_minimo"])
        self.assertEqual(b["trajeto:agentless"], {"indice": True, "filtro_saida": True, "_plano": "nunca"})
        self.assertEqual(b["trajeto:contexto_minimo"], {"filtro_saida": True, "ferramentas_evidencia": True})
        with self.assertRaises(ValueError):
            bracos.bracos(["trajeto:hoje"])


if __name__ == "__main__":
    unittest.main()
