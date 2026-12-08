"""O aprendiz de cada ponto de decisão (aprendiz.py): Thompson sampling sobre o histórico, avaliação fora da política e
a escada do núcleo:

    cd orchestrator && python3 -m unittest tests.test_aprendiz
"""

import random
import unittest

from app import aprendiz


def decisoes(n, escolha, recompensa, projeto=1, regra="repetir", propensao=1.0, opcoes=("repetir", "parar")):
    return [{"projeto": projeto, "repo": "dono/a", "opcoes": list(opcoes), "escolha": escolha, "escolha_regra": regra,
             "propensao": propensao, "recompensa": recompensa} for _ in range(n)]


class Posterior(unittest.TestCase):
    def test_projeto_novo_parte_da_frota_encolhida_e_o_com_historico_decide_pelo_dele(self):
        hist = decisoes(100, "parar", 1.0, projeto=2) + decisoes(4, "parar", 0.0, projeto=1)
        cont = aprendiz.contagens(hist)
        novo = aprendiz.posterior(cont, ["repetir", "parar"], "p9")
        self.assertAlmostEqual(sum(novo["parar"]), 2 + aprendiz.FROTA_MAX + 0, places=5)  # a frota vale no máximo FROTA_MAX
        self.assertGreater(novo["parar"][0], novo["parar"][1])
        p1 = aprendiz.posterior(cont, ["repetir", "parar"], "p1")
        self.assertEqual(p1["parar"][1], 1 + 4 * 0 + 4)  # o projeto 1 conta inteiro: 4 falhas

    def test_opcao_nunca_vista_fica_com_o_prior_e_e_explorada(self):
        post = aprendiz.posterior(aprendiz.contagens(decisoes(50, "repetir", 0.6)), ["repetir", "parar"], "p1")
        self.assertEqual(post["parar"], (1.0, 1.0))
        _, pi = aprendiz.thompson(post, random.Random(1))
        self.assertGreater(pi["parar"], 0.0)

    def test_recompensa_fora_de_0_a_1_e_lixo_nao_quebram(self):
        cont = aprendiz.contagens([{"escolha": "a", "recompensa": 3}, {"escolha": "a", "recompensa": True},
                                   {"escolha": None, "recompensa": 1}, {"escolha": "b", "recompensa": "x"}])
        self.assertNotIn("a", cont["*"])  # 3 está fora de [0, 1] e True não é número: nada entra
        self.assertEqual(aprendiz.contagens([{"escolha": "a", "recompensa": 0.25}])["*"]["a"], [0.25, 0.75])


class Escolher(unittest.TestCase):
    post = {"repetir": (2.0, 30.0), "parar": (30.0, 2.0)}

    def test_sombra_a_regra_decide_e_o_aprendiz_so_sugere(self):
        self.assertEqual(aprendiz.escolher("repetir", ["repetir", "parar"], self.post, "sombra", random.Random(0)),
                         ("repetir", "regra", 1.0, "parar"))

    def test_guarda_explora_com_a_propensao_da_mistura(self):
        rng = random.Random(3)
        vistos = [aprendiz.escolher("repetir", ["repetir", "parar"], self.post, "guarda", rng) for _ in range(400)]
        exploradas = [v for v in vistos if v[1] == "exploracao"]
        self.assertTrue(0.05 < len(exploradas) / 400 < 0.3)
        regra = next(v for v in vistos if v[1] == "regra")
        self.assertAlmostEqual(regra[2], 1 - aprendiz.EXPLORA, places=2)  # o aprendiz quase nunca escolhe repetir
        self.assertTrue(all(v[2] > 0 for v in vistos))

    def test_aplicado_o_aprendiz_decide(self):
        esc, pol, prob, _ = aprendiz.escolher("repetir", ["repetir", "parar"], self.post, "aplicado", random.Random(0))
        self.assertEqual(esc, "parar")
        self.assertIn(pol, ("modelo", "exploracao"))
        self.assertGreater(prob, 0.9)


class Decidir(unittest.TestCase):
    def test_ponto_caro_nunca_explora_mesmo_em_guarda(self):
        from unittest import mock
        from app import decisoes
        gravadas = []
        with mock.patch.object(aprendiz, "historico", return_value=decisoes_lista(60, "parar", 1.0)), \
                mock.patch.object(aprendiz, "_degrau", return_value="aplicado"), \
                mock.patch.object(decisoes, "registrar", side_effect=lambda *a, **k: gravadas.append((a, k)) or 1):
            for i in range(50):
                esc, _ = aprendiz.decidir("repetir", "repetir", ["repetir", "parar"], random.Random(i), caro=True, projeto=1)
                self.assertEqual(esc, "repetir")
        self.assertTrue(all(k["politica"] == "regra" and k["propensao"] == 1.0 for _, k in gravadas))
        self.assertTrue(any(k["modelo"] == "parar" for _, k in gravadas))


def decisoes_lista(*a, **k):
    return decisoes(*a, **k)


class Avaliar(unittest.TestCase):
    def test_com_exploracao_o_aprendiz_que_acha_a_opcao_melhor_vale_mais_que_a_regra(self):
        rng = random.Random(7)
        hist = []
        for _ in range(600):
            explora = rng.random() < 0.2
            esc = rng.choice(["repetir", "parar"]) if explora else "repetir"
            mu = 0.2 * 0.5 + (0.8 if esc == "repetir" else 0.0)
            r = 1.0 if (esc == "parar" and rng.random() < 0.8) or (esc == "repetir" and rng.random() < 0.3) else 0.0
            hist += decisoes(1, esc, r, propensao=mu)
        a = aprendiz.avaliar(hist)
        self.assertGreater(a["aprendiz"], a["regra"] + aprendiz.MARGEM)
        self.assertGreater(a["amostra_efetiva"], aprendiz.AMOSTRA_EFETIVA_MIN)

    def test_o_mesmo_job_sorteia_igual(self):
        from unittest import mock
        from app import decisoes
        post_hist = decisoes_lista(40, "parar", 0.5) + decisoes_lista(40, "repetir", 0.5)
        escolhas = []
        with mock.patch.object(aprendiz, "historico", return_value=post_hist), \
                mock.patch.object(aprendiz, "_degrau", return_value="guarda"), \
                mock.patch.object(decisoes, "registrar", return_value=1):
            for job in (1, 2, 3, 1, 2, 3):
                escolhas.append(aprendiz.decidir("triagem", "fix", ["fix", "parar"], job_id=job, task_key="gates-1")[0])
        self.assertEqual(escolhas[:3], escolhas[3:])

    def test_sem_propensao_nao_entra(self):
        self.assertEqual(aprendiz.avaliar(decisoes(5, "repetir", 1.0, propensao=0))["decisoes"], 0)


class Degrau(unittest.TestCase):
    def test_escada(self):
        d = aprendiz.decidir_degrau
        self.assertIsNone(d({"fechadas": 5}, "sombra"))
        self.assertEqual(d({"fechadas": 40}, "sombra")[0], "guarda")
        bom = {"fechadas": 90, "aprendiz": 0.7, "regra": 0.5, "amostra_efetiva": 40, "erro_padrao": 0.07}
        self.assertEqual(d(bom, "guarda")[0], "aplicado")
        # 0,7 − 1,64 × 0,09 = 0,55 > 0,5 sobe; com o erro de n = 30 numa Bernoulli perto de 0,5 (0,13), não.
        self.assertIsNone(d({**bom, "erro_padrao": 0.13}, "guarda"))
        self.assertIsNone(d({**bom, "erro_padrao": None}, "guarda"))
        ruim = {**bom, "aprendiz": 0.4}
        self.assertEqual(d(ruim, "aplicado")[0], "sombra")
        self.assertIn("voltou sozinho", d(ruim, "guarda")[1])
        self.assertIsNone(d({**bom, "amostra_efetiva": 3}, "guarda"))
        # o que voltou sozinho fica na sombra enquanto a avaliação disser que é pior (sem o vai e volta)
        self.assertIsNone(d(ruim, "sombra"))
        self.assertEqual(d({**ruim, "amostra_efetiva": 3}, "sombra")[0], "guarda")

    def test_tick_no_modo_sombra_so_propoe_e_volta_mesmo_assim(self):
        mud = []
        mudar = lambda *a: mud.append(a)
        est = {"repetir": {"fechadas": 40, "aprendiz": None, "regra": None, "amostra_efetiva": 0}}
        self.assertEqual(aprendiz.tick({}, mudar, "sombra", est), 0)
        self.assertEqual(mud[-1][:2], ("aprendiz:repetir", "sombra"))
        self.assertIn("subiria para guarda", mud[-1][2])
        ruim = {"repetir": {"fechadas": 90, "aprendiz": 0.3, "regra": 0.6, "amostra_efetiva": 50}}
        self.assertEqual(aprendiz.tick({"aprendiz:repetir": {"degrau": "aplicado"}}, mudar, "sombra", ruim), 1)
        self.assertEqual(mud[-1][:2], ("aprendiz:repetir", "sombra"))
        self.assertEqual(aprendiz.tick({"aprendiz:repetir": {"degrau": "recusado"}}, mudar, "auto", est), 0)


if __name__ == "__main__":
    unittest.main()
