"""A saída de um gate no resultado (começo e fim) e a inteira em .vvbuilder/gates, fora do commit.

    cd worker && python3 -m unittest discover tests
"""

import os
import tempfile
import unittest

from vvbuilder_worker import steps


class SaidaGate(unittest.TestCase):
    def test_curta_volta_igual_sem_arquivo(self):
        with tempfile.TemporaryDirectory() as repo:
            self.assertEqual(steps.saida_gate(repo, "tests", "ok"), {"output": "ok"})
            self.assertFalse(os.path.exists(os.path.join(repo, steps.GATE_LOGS)))

    def test_longa_guarda_a_inteira_e_mantem_comeco_e_fim(self):
        out = "\n".join(f"linha {i}" for i in range(3000))
        with tempfile.TemporaryDirectory() as repo:
            g = steps.saida_gate(repo, "tests", out)
            self.assertEqual(g["log"], ".vvbuilder/gates/tests.log")
            self.assertEqual(open(os.path.join(repo, g["log"]), encoding="utf-8").read(), out)
            self.assertTrue(g["output"].startswith("linha 0\n"))
            self.assertTrue(g["output"].endswith("linha 2999"))
            self.assertIn("a saída inteira está em .vvbuilder/gates/tests.log", g["output"])
            self.assertLess(len(g["output"]), steps.SAIDA_MAX + 200)


if __name__ == "__main__":
    unittest.main()
