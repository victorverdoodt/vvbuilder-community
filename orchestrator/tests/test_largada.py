"""A largada escalonada (largada.py, W5 dos aprendizados do Claude Code): o primeiro passo de um grupo com o mesmo
repositório, passo, CLI e modelo sai, e os outros esperam ele ter LARGADA_S segundos para ler o prefixo em cache.

    VVBUILDER_TEST_DB=postgresql://... python3 -m unittest tests.test_largada
"""

import unittest

from app import db, largada

from tests import test_provedor_worker as pw

DB = pw.DB


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class Largada(unittest.TestCase):
    # O banco, os workers e os passos do teste do provedor (sem herdar os testes dele).
    setUp0, tearDown, passo, claim = pw.ComBanco.setUp, pw.ComBanco.tearDown, pw.ComBanco.passo, pw.ComBanco.claim

    def setUp(self):
        self.setUp0()
        db.q("UPDATE workers SET info = %s", db.j(pw.cap(["NVIDIA_API_KEY", "DEEPSEEK_API_KEY", "OPENCODE_API_KEY"])))

    def test_o_segundo_igual_espera_o_primeiro_e_depois_sai(self):
        self.passo("deepseek/deepseek-v4-pro")
        self.passo("deepseek/deepseek-v4-pro")
        self.assertIsNotNone(self.claim("vm"))
        self.assertIsNone(self.claim("pc"))  # o prefixo do primeiro ainda não está em cache
        db.q("UPDATE tasks SET claimed_at = now() - interval '6 seconds' WHERE status = 'running'")
        self.assertIsNotNone(self.claim("pc"))

    def test_cache_quente_nao_segura(self):
        for _ in range(3):
            self.passo("deepseek/deepseek-v4-pro")
        self.assertIsNotNone(self.claim("vm"))
        db.q("UPDATE tasks SET claimed_at = now() - interval '60 seconds' WHERE status = 'running'")
        self.assertIsNotNone(self.claim("pc"))
        self.assertIsNotNone(self.claim("vm"))  # o mais velho da janela tem 60 s: sai, mesmo com um de agora

    def test_outro_modelo_outro_passo_e_conversa_nao_esperam(self):
        self.passo("deepseek/deepseek-v4-pro")
        self.passo("deepseek/deepseek-flash")
        self.passo("deepseek/deepseek-v4-pro", step="plan")
        self.assertIsNotNone(self.claim("vm"))
        self.assertIsNotNone(self.claim("pc"))
        self.assertIsNotNone(self.claim("vm"))

    def test_desligada(self):
        self.passo("deepseek/deepseek-v4-pro")
        self.passo("deepseek/deepseek-v4-pro")
        antes, largada.LARGADA_S = largada.LARGADA_S, 0
        try:
            self.assertIsNotNone(self.claim("vm"))
            self.assertIsNotNone(self.claim("pc"))
        finally:
            largada.LARGADA_S = antes


if __name__ == "__main__":
    unittest.main()
