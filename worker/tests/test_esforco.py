"""O esforço escolhido numa frente (job.esforco, override.py do orquestrador) chega à CLI: --effort no Claude Code e
model_reasoning_effort no Codex (que vai até xhigh). Sem esforço, nada muda na linha de comando. Sem banco:

    cd worker && python3 -m unittest tests.test_esforco
"""

import unittest

from tests.test_config_do_cliente import rodar
from vvbuilder_worker import agents


def com_esforco(agent_id, effort):
    seen: dict = {}
    original = agents.run_agent

    def run_agent(*a, **kw):
        return original(*a, **{**kw, "effort": effort})

    from unittest import mock
    with mock.patch.object(agents, "run_agent", side_effect=run_agent):
        seen = rodar(agent_id)
    return seen["cmd"]


class Esforco(unittest.TestCase):
    def test_claude_code_recebe_o_effort(self):
        cmd = com_esforco("claude-code", "high")
        self.assertEqual(cmd[cmd.index("--effort") + 1], "high")

    def test_codex_recebe_o_reasoning_e_max_vira_xhigh(self):
        self.assertIn('model_reasoning_effort="low"', com_esforco("codex", "low"))
        self.assertIn('model_reasoning_effort="xhigh"', com_esforco("codex", "max"))

    def test_sem_esforco_a_linha_nao_muda(self):
        self.assertNotIn("--effort", rodar("claude-code")["cmd"])
        self.assertFalse(any("model_reasoning_effort" in a for a in rodar("codex")["cmd"]))

    def test_o_esforco_nao_vaza_para_o_passo_seguinte(self):
        com_esforco("claude-code", "max")
        self.assertIsNone(agents.ESFORCO.get())


if __name__ == "__main__":
    unittest.main()
