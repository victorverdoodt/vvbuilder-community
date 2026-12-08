"""A CLI ACP do worker (acp-<nome>, worker acp.py) vale onde uma CLI vale: no esteira.yaml e nos candidatos do roteador.

    cd orchestrator && python3 -m unittest tests.test_acp_cli
"""

import unittest

from app import esteira, roteador


class CliAcp(unittest.TestCase):
    def test_acp_e_uma_cli(self):
        self.assertTrue(esteira.e_cli("acp-qwen") and esteira.e_cli("codex"))
        self.assertFalse(esteira.e_cli("acp-") or esteira.e_cli("qwen") or esteira.e_cli(None))
        self.assertEqual(roteador.CANDIDATO.match("acp-qwen:qwen3-coder").groups(), ("acp-qwen", "qwen3-coder"))


if __name__ == "__main__":
    unittest.main()
