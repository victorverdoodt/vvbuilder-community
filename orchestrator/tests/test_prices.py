"""Preço e estimativa de custo do Codex e do Gemini (observability.price/estimate). Sem banco:

    cd orchestrator && python3 -m unittest discover tests
"""

import os
import unittest

from app import observability


class Price(unittest.TestCase):
    def test_nome_sem_provedor_data_e_preview(self):
        self.assertEqual(observability.price("openai/gpt-5-2025-08-07"), observability.PRICES["gpt-5"])
        self.assertEqual(observability.price("gemini-3-pro-preview"), observability.PRICES["gemini-3-pro"])

    def test_modelo_parecido_nao_herda_o_preco(self):
        self.assertIsNone(observability.price("gpt-5-pro"))
        self.assertIsNone(observability.price(None))

    def test_tabela_do_env(self):
        os.environ["VVBUILDER_PRECOS"] = '{"gpt-9": [1, 0.1, 0, 2]}'
        try:
            self.assertEqual(observability.price("gpt-9"), (1.0, 0.1, 0.0, 2.0))
        finally:
            del os.environ["VVBUILDER_PRECOS"]


class Estimate(unittest.TestCase):
    def test_soma_entrada_cache_e_saida(self):
        models = {"gemini-2.5-pro": {"input": 400, "output": 140, "cache_read": 2000, "cache_creation": 0}}
        # 400 × 1,25 + 2000 × 0,125 + 140 × 10, por milhão
        self.assertEqual(observability.estimate(models), 0.00215)
        self.assertEqual(models["gemini-2.5-pro"]["cost_usd"], 0.00215)

    def test_um_modelo_sem_preco_deixa_tudo_sem_custo(self):
        models = {"gpt-5": {"input": 1}, "gpt-fake": {"input": 1}}
        self.assertIsNone(observability.estimate(models))
        self.assertNotIn("cost_usd", models["gpt-5"])


if __name__ == "__main__":
    unittest.main()
