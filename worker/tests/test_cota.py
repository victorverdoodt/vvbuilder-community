"""A cota do provedor que acaba no meio do passo (DW3, 03/11: "Go usage limit exceeded" e o OpenCode repetindo em
silêncio até o -9): o worker para a CLI na hora, e o modelo com reserva segue nela.

    cd worker && python3 -m unittest discover tests
"""

import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from vvbuilder_worker import agents, util


class Vigia(unittest.TestCase):
    def test_para_nas_recusas_seguidas_sem_ferramenta(self):
        stream = SimpleNamespace(tool_calls=4)
        v = agents.VigiaCota(stream)
        linha = '{"type":"error","error":"Go usage limit exceeded, retrying"}'
        self.assertIsNone(v.ver(linha))
        self.assertIsNone(v.ver("texto qualquer"))
        self.assertIsNone(v.ver(linha))
        self.assertIn("usage limit exceeded", v.ver(linha))

    def test_ferramenta_no_meio_zera(self):
        stream = SimpleNamespace(tool_calls=0)
        v = agents.VigiaCota(stream)
        for _ in range(5):
            stream.tool_calls += 1  # o agente leu um arquivo que cita a frase, e seguiu trabalhando
            self.assertIsNone(v.ver("quota exceeded"))


class Run(unittest.TestCase):
    def test_recusa_para_o_processo_na_hora(self):
        script = "import time\nfor _ in range(5): print('Go usage limit exceeded', flush=True)\ntime.sleep(60)"
        logs = []
        with tempfile.TemporaryDirectory() as d, self.assertRaisesRegex(util.Recusado, "cota"):
            v = agents.VigiaCota(SimpleNamespace(tool_calls=0))
            util.run([sys.executable, "-c", script], d, logs.append, timeout=30, recusa=v.ver)
        self.assertTrue(any("processo parado" in l for l in logs))


class Reserva(unittest.TestCase):
    def test_regra_padrao(self):
        self.assertEqual(agents.reserva("opencode-go/deepseek-v4"), "deepseek/deepseek-v4")
        self.assertIsNone(agents.reserva("opencode-go/kimi-k2"))
        self.assertIsNone(agents.reserva("deepseek/deepseek-v4"))
        self.assertIsNone(agents.reserva(None))

    def test_flash_do_go_vai_para_o_flash_da_api(self):
        # A API direta do DeepSeek não tem deepseek-v4.1-flash: o flash do Go cai no deepseek-flash (DW3, 03/11).
        self.assertEqual(agents.reserva("opencode-go/deepseek-v4.1-flash"), "deepseek/deepseek-flash")
        self.assertEqual(agents.reserva("opencode-go/deepseek-v4-pro"), "deepseek/deepseek-v4-pro")

    def test_troca_uma_vez_e_conta_no_info(self):
        chamadas = []

        def executar(agent_id, prompt, repo, mcp, log, timeout, model=None, info=None, **kw):
            chamadas.append((model, kw.get("resume")))
            if model.startswith("opencode-go/"):
                raise agents.cota_esgotada(agent_id, model, "Go usage limit exceeded")
            return 0, "feito"

        info = {}
        with mock.patch.object(agents, "_executar", side_effect=executar):
            out = agents.run_agent("opencode", "p", "/r", None, lambda _: None, model="opencode-go/deepseek-v4", info=info, resume="s1")
        self.assertEqual(out, (0, "feito"))
        self.assertEqual(chamadas, [("opencode-go/deepseek-v4", "s1"), ("deepseek/deepseek-v4", None)])
        self.assertEqual(info["modelo_reserva"]["para"], "deepseek/deepseek-v4")

    def test_sem_reserva_a_recusa_sobe(self):
        def executar(agent_id, prompt, repo, mcp, log, timeout, model=None, **kw):
            raise agents.cota_esgotada(agent_id, model, "Go usage limit exceeded")

        with mock.patch.object(agents, "_executar", side_effect=executar), self.assertRaisesRegex(agents.ProviderRefused, "cota esgotada"):
            agents.run_agent("opencode", "p", "/r", None, lambda _: None, model="opencode-go/kimi-k2")


if __name__ == "__main__":
    unittest.main()
