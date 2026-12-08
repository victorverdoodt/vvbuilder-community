"""Scripts antes de MCPs (forja.liquido, estimadores.catalogo_passo): a forma que vira MCP paga o esquema dela em todo
turno do passo, e o catálogo de cada passo que passou de primeira vai para o registro."""

from __future__ import annotations

import unittest
from unittest import mock

from app import estimadores, forja
from app.contexto.orcamento import PRECO_PREFIXO


def forma(nome, v):
    return {"forma": nome, "fonte": "prior", "fracao": 1.0, "v_mes": v, "tokens_mes": 0, "horas_mes": 0.0,
            "capacidade_mes": {}}


class Liquido(unittest.TestCase):
    PASSO = {"execucoes_mes": 1000.0, "turnos_p50": 40.0}

    def test_o_catalogo_tira_o_mcp_da_frente_do_script(self):
        fs = forja.liquido([forma("servico", 10.0), forma("script", 8.0)], self.PASSO, 800)
        custo = forja._v(800 * 40 * 1000 * PRECO_PREFIXO, 0)
        servico = next(f for f in fs if f["forma"] == "servico")
        self.assertEqual(servico["tokens_catalogo_mes"], 32_000_000)
        self.assertAlmostEqual(servico["v_liquido_mes"], round(10.0 - custo, 3))
        self.assertGreater(custo, 2.0)
        self.assertEqual(fs[0]["forma"], "script")
        self.assertEqual(next(f for f in fs if f["forma"] == "script")["v_liquido_mes"], 8.0)

    def test_empate_fica_com_o_que_nao_e_mcp(self):
        fs = forja.liquido([forma("macro", 5.0), forma("cache", 5.0)], None, 800)
        self.assertEqual([f["forma"] for f in fs], ["cache", "macro"])  # sem passo medido, o catálogo custa 0

    def test_cabe_no_catalogo_pelo_teto_do_passo(self):
        dentro = forja.liquido([forma("servico", 1.0)], self.PASSO, 800, {"atual": 5000, "teto": 6000})[0]
        fora = forja.liquido([forma("servico", 1.0)], self.PASSO, 800, {"atual": 5500, "teto": 6000})[0]
        sem = forja.liquido([forma("servico", 1.0)], self.PASSO, 800)[0]
        self.assertEqual(fora["barrada"], "teto_catalogo")
        self.assertNotIn("barrada", dentro)
        self.assertEqual((dentro["cabe_no_catalogo"], fora["cabe_no_catalogo"], sem["cabe_no_catalogo"]),
                         (True, False, None))

    def test_passos(self):
        ex = [{"passo": "code", "chamadas": [1, 2], "turnos": 30}, {"passo": "code", "chamadas": [1], "turnos": None},
              {"passo": "fix", "chamadas": [1, 2, 3]}]
        p = forja.passos(ex, 1.0)
        self.assertEqual(p["code"]["execucoes_mes"], 2)
        self.assertEqual(p["fix"]["turnos_p50"], 3)  # sem turnos medidos, as chamadas


class Escolha(unittest.TestCase):
    def test_turno_na_mesma_base_do_catalogo(self):
        # O contexto relido sai ao preço do cache, como o catálogo; só o novo vai ao preço cheio.
        self.assertAlmostEqual(forja.turno_tokens(40_000), forja.NOVO_TURNO_TOKENS + 40_000 * PRECO_PREFIXO)
        self.assertAlmostEqual(forja.turno_tokens(), forja.NOVO_TURNO_TOKENS + forja.CONTEXTO_TURNO_TOKENS * PRECO_PREFIXO)

    def test_passos_mede_o_contexto_por_turno(self):
        p = forja.passos([{"passo": "code", "chamadas": [1], "turnos": 10, "cache_lido": 300_000},
                          {"passo": "code", "chamadas": [1], "turnos": 20, "cache_lido": 400_000},
                          {"passo": "code", "chamadas": [1], "turnos": 10, "cache_lido": 250_000}], 1.0)
        self.assertEqual(p["code"]["contexto_p50"], 25_000)

    def test_mcp_que_nao_cabe_perde_a_escolha_e_fica_registrado(self):
        a = {"jobs": 20, "chamadas": 400, "passo": "code", "s_p50": 60.0, "medidas": 0, "erro": 0.0, "chars_media": 2000,
             "s_total": 400 * 60.0, "cpu_s": 0.0, "mem_mb_p90": 0.0, "disco_mb": 0.0, "gpu_s": 0.0, "repetidas": 0,
             "sobrepostas": 0}
        with mock.patch.object(forja, "agregar", return_value={"Bash: make build": a}), \
                mock.patch.object(forja, "sequencias", return_value={}), \
                mock.patch.object(forja, "passos", return_value={"code": {"execucoes_mes": 1.0, "turnos_p50": 1.0,
                                                                          "contexto_p50": None}}):
            livre = forja.propor([], 30, 800)
            barrado = forja.propor([], 30, 800, {"code": {"atual": 9_900, "teto": 10_000}})
        servico = next(f for f in livre["propostas"][0]["formas"] if f["forma"] == "servico")
        self.assertNotIn("barrada", servico)
        self.assertEqual(livre["barradas_pelo_teto"], [])
        self.assertEqual(barrado["propostas"][0]["escolhida"], "script")
        self.assertEqual([(b["assinatura"], b["forma"]) for b in barrado["barradas_pelo_teto"]], [("Bash: make build", "servico")])


class Observacao(unittest.TestCase):
    def test_o_catalogo_do_passo_vai_para_o_registro(self):
        linhas = {"mcps_medidos": [{"key": "code", "m": [{"mcp": "kit"}, {"mcp": "vvpost"}, {"mcp": "kit"}]},
                                   {"key": "fix-2", "m": [{"mcp": "sem_medida"}]}]}
        observados = []

        def q(sql, *a):
            return linhas["mcps_medidos"] if "mcps_medidos" in sql else []
        with mock.patch.object(estimadores.db, "q", side_effect=q), \
                mock.patch.object(estimadores, "tokens_catalogo", return_value={"kit": 1200, "vvpost": 3000}), \
                mock.patch.object(estimadores.registro, "observar", side_effect=lambda *a: observados.append(a)):
            estimadores.observar_gates_de_primeira({"id": 7})
        self.assertEqual([a for a in observados if a[0] == "catalogo_passo"], [("catalogo_passo", ["code"], 4200)])


if __name__ == "__main__":
    unittest.main()
