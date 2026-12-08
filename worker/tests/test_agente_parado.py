"""A CLI presa num comando que não devolve o shell (job 530: um servidor com `&` segurou o OpenCode 23 min): sem evento
por PARADO_S, a execução para e retoma a sessão com RETOMADA_PARADO, dentro das continuações por tempo."""
import unittest
from unittest import mock

from vvbuilder_worker import agente_parado, agents, steps  # noqa: F401
from vvbuilder_worker.util import LimitReached


class Parado(unittest.TestCase):
    def test_motivo_so_depois_do_teto(self):
        with mock.patch.object(agente_parado, "PARADO_S", 900):
            self.assertIsNone(agente_parado.parado(0, 899))
            self.assertTrue(agente_parado.parado(0, 960).startswith(agente_parado.MOTIVO_PARADO))
        with mock.patch.object(agente_parado, "PARADO_S", 0):
            self.assertIsNone(agente_parado.parado(0, 10_000))

    def test_parado_retoma_a_sessao_com_a_nota(self):
        prompts = []

        def tentativa(agent_id, prompt, *a, **k):
            prompts.append((prompt, a[6]))
            if len(prompts) == 1:
                e = LimitReached("parado: 15 min sem nenhum evento da CLI")
                e.session, e.custo = "ses-1", None
                raise e
            stream = mock.Mock(session="ses-1", tool_calls=3, turns=3, events=[], cost=None)
            return 0, "feito", "", stream

        with mock.patch.object(agents, "_attempt", side_effect=tentativa), \
             mock.patch.object(agents.notas_gerente, "notas_novas", return_value=""), \
             mock.patch.object(agents.notas_gerente, "viva", return_value=False), \
             mock.patch.object(agents, "tomar_retomada", return_value=None), \
             mock.patch.object(agents.passagem, "comandos_ok", return_value=[]):
            info = {}
            agents._executar("opencode", "faça", "/tmp", None, lambda _: None, 1800, model="m", info=info)
        self.assertEqual(len(prompts), 2)
        self.assertIn("sem nenhum evento", prompts[1][0])
        self.assertEqual(prompts[1][1], "ses-1")
        self.assertEqual(info["continuacoes_tempo"], 1)


if __name__ == "__main__":
    unittest.main()
