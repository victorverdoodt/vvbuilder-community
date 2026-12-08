"""O aprendiz hierárquico (aprendiz.beta_hierarquico, normal_hierarquico) e o replay da migração das contas parciais
(aprendiz_migracao.py): a célula de baixo começa na de cima encolhida pelo peso, e o replay só usa o que existia antes."""

from __future__ import annotations

import unittest
from unittest import mock

from app import aprendiz, aprendiz_migracao as am, condutancia as cd

DIA = 86400.0


class Hierarquico(unittest.TestCase):
    def test_sem_dado_proprio_decide_como_a_de_cima_com_menos_confianca(self):
        post = aprendiz.beta_hierarquico([{"x": (90.0, 10.0)}, {}], ["x"], {"x": (1.0, 1.0)})
        a, b = post["x"]
        self.assertAlmostEqual(a / (a + b), 91 / 102, places=6)    # a média da frota
        self.assertAlmostEqual(a + b, aprendiz.FROTA_MAX, places=6)  # o peso, encolhido

    def test_com_dado_proprio_diverge(self):
        post = aprendiz.beta_hierarquico([{"x": (90.0, 10.0)}, {"x": (2.0, 38.0)}], ["x"], {"x": (1.0, 1.0)})
        a, b = post["x"]
        self.assertLess(a / (a + b), 0.3)

    def test_a_raiz_e_prior_e_nao_encolhe(self):
        post = aprendiz.beta_hierarquico([{}], ["p", "o"], {"p": (3.0, 1.0)})
        self.assertEqual(post, {"p": (3.0, 1.0), "o": (1.0, 1.0)})

    def test_normal(self):
        post = aprendiz.normal_hierarquico([{"t": (50.0, 100.0)}, {}], {"t": (0.0, 3.0)})
        m, w = post["t"]
        self.assertAlmostEqual(m, 50 / 103, places=6)
        self.assertAlmostEqual(w, aprendiz.FROTA_MAX, places=6)
        m2, _ = aprendiz.normal_hierarquico([{"t": (50.0, 100.0)}, {"t": (-40.0, 40.0)}], {"t": (0.0, 3.0)})["t"]
        self.assertLess(m2, 0)


def ob(job, braco, r, em, nivel="media", passo="code", origem="roteado", custo=None):
    return {"job": job, "origem": origem, "passo": passo, "braco": braco, "nivel": nivel, "r": r, "peso": 1.0,
            "custo": custo, "em": em}


class Condutancia(unittest.TestCase):
    def setUp(self):
        # Braços abstratos ("a:1"): o roteador não os conhece e nenhuma cota está esgotada.
        for nome, valor in (("candidato", lambda c: tuple(c.split(":", 1))), ("esgotado", lambda *a: False)):
            p = mock.patch.object(cd.roteador, nome, side_effect=valor)
            p.start()
            self.addCleanup(p.stop)

    def test_uma_celula_so_concorda_com_a_conta_antiga(self):
        obs = [ob(i, "a:1", 1.0 if i % 3 else 0.0, i * DIA) for i in range(30)] + \
              [ob(100 + i, "b:2", 1.0, i * DIA) for i in range(30)]
        niveis = {"media": ["a:1", "b:2"]}
        r = am.replay_condutancia(obs, niveis)
        self.assertGreater(r["decisoes"], 0)
        self.assertEqual(r["concordancia"], 1.0)
        self.assertTrue(r["migra"])

    def test_replay_nao_usa_o_resultado_da_propria_decisao(self):
        # Uma decisão só, a primeira: sem nada antes, as duas contas decidem pelo prior (o primeiro da lista).
        obs = [ob(1, "b:2", 1.0, 10 * DIA)]
        r = am.replay_condutancia(obs, {"media": ["a:1", "b:2"]})
        self.assertEqual((r["decisoes"], r["iguais"]), (1, 1))
        velho = cd._contexto("code", "media", ["a:1", "b:2"], [], 10 * DIA)
        self.assertEqual(velho["escolheria"], "a:1")

    def test_replay_corta_na_criacao_do_job(self):
        # O job 1 foi criado no dia 0 e terminou no dia 10; o 2 foi criado no dia 1 e terminou no dia 5. Na decisão do 1
        # (dia 0), o 2 ainda não existia: não entra no "antes", embora tenha terminado antes do 1.
        d1 = {**ob(1, "a:1", 1.0, 10 * DIA), "decidido_em": 0.0}
        d2 = {**ob(2, "b:2", 1.0, 5 * DIA), "decidido_em": 1 * DIA}
        vistos = {}
        real = cd._contexto
        with mock.patch.object(am.cd, "_contexto", side_effect=lambda p, n, c, antes, t, *a: (
                vistos.__setitem__(t, [o["job"] for o in antes]), real(p, n, c, antes, t, *a))[1]):
            am.replay_condutancia([d1, d2], {"media": ["a:1", "b:2"]})
        self.assertEqual(vistos, {0.0: [], 1 * DIA: []})

    def test_frota_do_passo_ajuda_o_nivel_sem_dado(self):
        # Na complexa não há dado; na frota do passo, b é muito melhor: o hierárquico já inclina para b.
        obs = [ob(i, "a:1", 0.0, i * DIA, nivel="simples") for i in range(40)] + \
              [ob(100 + i, "b:2", 1.0, i * DIA, nivel="simples") for i in range(40)]
        novo = am.condutancia_nova("code", "complexa", ["a:1", "b:2"], obs, 41 * DIA, {})
        velho = cd._contexto("code", "complexa", ["a:1", "b:2"], obs, 41 * DIA)["escolheria"]
        self.assertEqual((velho, novo), ("a:1", "b:2"))


class Trajetos(unittest.TestCase):
    def test_sem_dado_do_repositorio_segue_a_frota(self):
        prior = {"hoje": 0.5, "enxuto": 0.5}
        obs = [{"origem": "producao", "trajeto": "enxuto", "nivel": "media", "v": 0.9, "em": 0.0, "job": i, "repo": "outro"}
               for i in range(20)]
        nomes = [t.nome for t in am.ct.st.TRAJETOS]
        if "enxuto" not in nomes:
            prior = {"hoje": 0.5, nomes[1]: 0.5}
            for o in obs:
                o["trajeto"] = nomes[1]
        alvo = [n for n in prior if n != "hoje"][0]
        self.assertEqual(am.trajeto_novo(prior, obs, "media", "novo", 1.0), alvo)
        self.assertEqual(am.trajeto_novo(prior, [], "media", "novo", 1.0), "hoje")  # empate: fica o de hoje


class Mcps(unittest.TestCase):
    def medidas(self, mcp, repo, n, ociosas):
        return [{"mcp": mcp, "repo": repo, "chamadas": 0 if i < ociosas else 3, "bytes_saida": 40_000} for i in range(n)]

    def test_concorda_com_amostra_e_diverge_no_repositorio_novo(self):
        m = self.medidas("kit", "a", 25, 25) + self.medidas("kit", "b", 25, 25) + self.medidas("kit", "novo", 3, 3) + \
            self.medidas("vvpost", "a", 30, 30)  # o fixo nunca entra
        r = am.comparar_mcps(m)
        self.assertEqual(r["decisoes"], 3)
        self.assertEqual(r["iguais"], 2)
        div = r["divergencias"][0]
        self.assertEqual((div["repo"], div["antes"], div["agora"]), ("novo", False, True))
        self.assertAlmostEqual(div["tokens_catalogo_por_execucao"], div["ociosa"] * 10_000, delta=10)


if __name__ == "__main__":
    unittest.main()
