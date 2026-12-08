"""Os modelos grátis da NVIDIA pelo portão: o provedor, a chave e o ritmo que não estoura o limite do plano grátis.

    cd worker && python3 -m unittest tests.test_nvidia
"""

from __future__ import annotations

import os
import unittest
from unittest import mock

from vvbuilder_worker import agent_keys, agents, gateway, machine


class Provedor(unittest.TestCase):
    def test_chave_vira_token_e_o_opencode_vai_pelo_portao(self):
        with mock.patch.dict(os.environ, {"NVIDIA_API_KEY": "nvapi-x"}, clear=False):
            env = gateway.sandbox_env(7, "http://portao:8399")
            self.assertNotEqual(env["NVIDIA_API_KEY"], "nvapi-x")
            self.assertEqual(gateway.job_of(env["NVIDIA_API_KEY"]), 7)
            self.assertEqual(gateway.real_key("nvidia"), "nvapi-x")
            gateway.revoke(7)
        cfg = gateway.opencode_providers("http://portao:8399")
        self.assertEqual(cfg["nvidia"]["options"]["baseURL"], "http://portao:8399/nvidia/v1")
        self.assertEqual(gateway.origin("nvidia"), "https://integrate.api.nvidia.com")

    def test_chave_listada_em_todo_lugar(self):
        self.assertIn("NVIDIA_API_KEY", agent_keys.VARS)
        self.assertIn("NVIDIA_API_KEY", machine.SHARED)
        self.assertIn("NVIDIA_API_KEY", agents.AGENTS["opencode"].keys)


class Ritmo(unittest.TestCase):
    def setUp(self):
        gateway._janela.clear()

    def relogio(self):
        t = [0.0]
        return (lambda: t[0]), (lambda s: t.__setitem__(0, t[0] + s)), t

    def test_segura_o_pedido_que_passa_do_limite(self):
        agora, dormir, t = self.relogio()
        with mock.patch.dict(os.environ, {"VVBUILDER_RPM_NVIDIA": "3"}):
            self.assertEqual([gateway.esperar_vez("nvidia", agora, dormir) for _ in range(3)], [0.0, 0.0, 0.0])
            esperou = gateway.esperar_vez("nvidia", agora, dormir)
        self.assertAlmostEqual(esperou, 60.05, places=2)
        self.assertAlmostEqual(t[0], 60.05, places=2)

    def test_padrao_so_na_nvidia_e_zero_desliga(self):
        self.assertEqual(gateway.ritmo("nvidia"), 35)
        self.assertEqual(gateway.ritmo("deepseek"), 0)
        agora, dormir, _ = self.relogio()
        with mock.patch.dict(os.environ, {"VVBUILDER_RPM_NVIDIA": "0"}):
            self.assertEqual(sum(gateway.esperar_vez("nvidia", agora, dormir) for _ in range(100)), 0.0)


if __name__ == "__main__":
    unittest.main()
