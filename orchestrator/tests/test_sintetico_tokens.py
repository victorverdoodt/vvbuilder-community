"""O modelo de tokens e cache do benchmark sintético (sintetico_tokens.py) e a receita que o usa (sintetico.Receita.tokens).

    cd orchestrator && python3 -m unittest tests.test_sintetico_tokens
"""

from __future__ import annotations

import unittest
from dataclasses import replace

from app import sintetico as sn
from app import sintetico_tokens as st


class Modelo(unittest.TestCase):
    def test_classes_de_um_passo(self):
        t = st.classes(3, 1000, 100, 50, "forte")
        # Contexto 1000, 1100, 1200: 3300 processados, 1300 novos (o prefixo e 3 leituras), o resto do cache.
        self.assertEqual(t["nova"], 1300)
        self.assertEqual(t["cache_lido"], 2000)
        self.assertEqual(t["cache_gravado"], 1300)
        self.assertEqual(t["saida"], 150)
        self.assertEqual(st.classes(3, 1000, 100, 50, "barato")["cache_gravado"], 0)

    def test_prior_reproduz_as_medianas_de_hoje(self):
        for (nome, modelo), p in st.prior(sn.CUSTO_USD).items():
            alvo = sn.CUSTO_USD[nome][modelo]
            with self.subTest(passo=nome, modelo=modelo):
                self.assertAlmostEqual(st.mediana_sintetica(p, modelo), alvo, delta=max(0.002, alvo * 0.02))

    def test_fix_cresce_por_rodada_e_compactar_zera(self):
        p = st.prior(sn.CUSTO_USD)[("fix", "forte")]
        um, tres, comp = st.passo(p, "forte", 1.0, 1), st.passo(p, "forte", 1.0, 3), st.passo(p, "forte", 1.0, 3, compactar=True)
        self.assertGreater(tres["usd"], um["usd"])
        self.assertEqual(comp["usd"], um["usd"])

    def test_ajustar_recupera_prefixo_e_leitura(self):
        t = st.classes(20, 30000, 1500, 300, "forte")
        p, l = st.ajustar(20, t["nova"], t["cache_lido"])
        self.assertAlmostEqual(p, 30000, delta=1)
        self.assertAlmostEqual(l, 1500, delta=0.1)
        self.assertEqual(st.ajustar(1, 5000, 0), (5000, 0.0))

    def test_calibrar_e_o_erro_nas_execucoes(self):
        # Execuções reais "fabricadas" do modelo: a calibração tem de devolver o mesmo US$ mediano.
        linhas = []
        for i, fator in enumerate((0.6, 0.8, 1.0, 1.25, 1.6)):
            for step, modelo, preco in (("fix-2", "claude-sonnet-5-5", 2.0), ("code", "deepseek-v4-pro", 1.32)):
                t = st.classes(round(20 * fator), 25000, 1200, 300, "forte" if preco >= 1.5 else "barato")
                linhas.append({"step": step, "model": modelo, "preco_entrada": preco, "turns": t["turnos"], "input_tokens": t["nova"],
                               "cache_read_tokens": t["cache_lido"], "output_tokens": t["saida"],
                               "cost_usd": st.usd(t, "forte" if preco >= 1.5 else "barato")})
        cal = st.calibrar(linhas, lambda s: s.split("-")[0])
        self.assertEqual(set(cal), {("fix", "forte"), ("code", "barato")})
        r = st.erro(cal)
        self.assertTrue(r["ok"], r)
        self.assertTrue(all(x["erro"] <= st.ERRO_MAX for x in r["linhas"]))

    def test_erro_reprova_o_sintetico_longe_do_real(self):
        cal = {("fix", "forte"): {"n": 5, "real": {"usd": 5.0}, "param": {"turnos": 10, "prefixo": 1000, "leitura": 10, "saida": 10}}}
        self.assertFalse(st.erro(cal)["ok"])

    def test_classe_do_modelo(self):
        self.assertEqual(st.classe_do_modelo("x", 2.0), "forte")
        self.assertEqual(st.classe_do_modelo("x", 0.3), "barato")
        self.assertEqual(st.classe_do_modelo("claude-sonnet-5-5", None), "forte")
        self.assertEqual(st.classe_do_modelo("deepseek-v4-pro", None), "barato")


class Receita(unittest.TestCase):
    def test_desligado_e_o_de_antes(self):
        t = sn.tarefas("dw3", 5, 1)
        for tarefa in t:
            a = sn.simular_tarefa(tarefa, sn.HOJE, sn.regra, 1)
            self.assertTrue(all("tokens" not in p for p in a["passos"]))

    def test_ligado_da_tokens_por_passo_e_e_deterministico(self):
        r = replace(sn.HOJE, tokens=True)
        t = sn.tarefas("dw3", 20, 2)
        a = [sn.simular_tarefa(x, r, sn.regra, 2) for x in t]
        b = [sn.simular_tarefa(x, r, sn.regra, 2) for x in t]
        self.assertEqual(a, b)
        com = [p for x in a for p in x["passos"] if p.get("tokens")]
        self.assertTrue(com)
        for p in com:
            self.assertAlmostEqual(p["usd"], p["tokens"]["usd"], places=3)
            self.assertGreater(p["tokens"]["cache_lido"], 0)
        # Mesma sorte: o resultado (acertou, rodadas) é o mesmo com e sem tokens; só o US$ muda.
        sem = [sn.simular_tarefa(x, sn.HOJE, sn.regra, 2) for x in t]
        self.assertEqual([(x["resultado"], x["rodadas"]) for x in a], [(x["resultado"], x["rodadas"]) for x in sem])


if __name__ == "__main__":
    unittest.main()
