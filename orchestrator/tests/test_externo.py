"""A entrada da rodada externa (externo.ExternoInput) e o preço dos modelos que o juiz do ReviewBench usa. Sem banco:

    cd orchestrator && python3 -m unittest discover tests
"""

import unittest

from pydantic import ValidationError

from app import externo, observability


class Entrada(unittest.TestCase):
    def test_padroes(self):
        body = externo.ExternoInput(titulo="juiz", imagem="reviewbench-judge:228f2a8", arquivos={"findings/a.json": "{}"})
        self.assertEqual((body.saidas, body.timeout_s, body.comando), (["*"], 3600, []))

    def test_caminho_de_entrada_nao_sai_da_pasta(self):
        for bad in ("/etc/x", "findings/../../x", ".."):
            with self.assertRaises(ValidationError):
                externo.ExternoInput(titulo="juiz", imagem="img:1", arquivos={bad: "x"})

    def test_limites(self):
        with self.assertRaises(ValidationError):
            externo.ExternoInput(titulo="juiz", imagem="img:1", timeout_s=7 * 3600)
        with self.assertRaises(ValidationError):
            externo.ExternoInput(titulo="juiz", imagem="img:1", teto_usd=0)


class Preco(unittest.TestCase):
    def test_modelos_do_juiz(self):
        self.assertEqual(observability.price("anthropic/claude-sonnet-5"), (2, 0.2, 2.5, 10))
        models = {"claude-sonnet-5": {"input": 1_000_000, "cache_read": 1_000_000, "output": 100_000}}
        self.assertEqual(observability.estimate(models), 3.2)
        self.assertEqual(observability.price("deepseek/deepseek-flash"), (0.3, 0.006, 0, 1.2))


if __name__ == "__main__":
    unittest.main()
