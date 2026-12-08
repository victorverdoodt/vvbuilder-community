"""O braço puro do SWE-bench no worker (passo_codigo.puro): o mesmo modelo, no mesmo sandbox e pelo mesmo portão, com o
prompt pronto do orquestrador e só o MCP ambiente, sem nada da esteira (gates, mapa, trechos, passagem, teto de turnos,
continuações).

    cd worker && python3 -m unittest tests.test_puro
"""

import signal
import unittest
from unittest import mock

from vvbuilder_worker import steps
from tests.test_tempo_esgotado import PlanoNoTempo, grava, le

AMBIENTE = {"command": "python3", "args": ["-m", "vvbuilder_worker.ambiente_mcp"], "todos": True}


class Puro(unittest.TestCase):
    setUp, tearDown = PlanoNoTempo.setUp, PlanoNoTempo.tearDown

    def codigo(self, resposta):
        chamadas = []

        def agente(agent, prompt, repo, mcp, log, **kw):
            chamadas.append({"agent": agent, "prompt": prompt, "mcp": mcp, **kw})
            grava(self.repo, "a.c", "o puro mexeu\n")
            return resposta

        task = {"key": "code", "step": "code", "puro": True, "prompt": "o da esteira", "prompt_puro": "Resolva a issue",
                "limits": {"max_turns": 5}, "_mcps": {"ambiente": AMBIENTE, "codigo": {"todos": True}},
                "job": {"id": 9, "agent": "opencode", "model": "nvidia/m", "issue": "x"}}
        nao = mock.Mock(side_effect=AssertionError("a esteira não entra no braço puro"))
        with mock.patch.object(steps, "workdir", return_value=self.repo), mock.patch.object(steps, "audit"), \
                mock.patch.object(steps, "run_agent", side_effect=agente), mock.patch.object(steps, "base_ref", return_value="main"), \
                mock.patch.object(steps, "with_gates", nao), mock.patch.object(steps, "com_entrada", nao), \
                mock.patch.object(steps.caderno, "receber", nao), mock.patch.object(steps.entrada, "guarda", return_value=[]):
            return steps.step_code(task, lambda _: None, lambda *a: None), chamadas

    def test_so_o_prompt_pronto_e_o_mcp_ambiente_sem_teto_nem_continuacao(self):
        out, chamadas = self.codigo((0, "pronto"))
        (c,) = chamadas
        self.assertEqual((c["agent"], c["prompt"], c["model"], c["mcp"]), ("opencode", "Resolva a issue", "nvidia/m", None))
        self.assertEqual(c["externos"], {"ambiente": AMBIENTE})
        self.assertEqual((c["limits"], c["continuar"], c["puro"]), (None, False, True))
        self.assertEqual(out["roundFiles"], ["a.c"])
        self.assertEqual(le(self.repo, "a.c"), "o puro mexeu\n")

    def test_tempo_esgotado_fica_com_o_que_mudou(self):
        out, _ = self.codigo((-signal.SIGKILL, "parcial"))
        self.assertTrue(out["tempo_esgotado"])

    def test_outra_saida_falha(self):
        with self.assertRaisesRegex(RuntimeError, "saiu com 3"):
            self.codigo((3, ""))


if __name__ == "__main__":
    unittest.main()
