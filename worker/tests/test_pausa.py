"""Pausa para atualizar o worker (drenagem.py, util.run, agents.run_agent, main.execute): o aviso na pasta do job para o
processo do passo, o agente devolve a sessão, o passo volta para a fila sem gastar tentativa e, na volta, continua da
mesma sessão. Sem Docker e sem rede:

    cd worker && python3 -m unittest discover tests
"""

import os
import tempfile
import threading
import time
import unittest
from unittest import mock

from vvbuilder_worker import agents, drenagem, main, steps, util


class Pausa(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        env = mock.patch.dict(os.environ, {"WORKER_DATA": self.dir.name})
        env.start()
        self.addCleanup(env.stop)
        drenagem.definir_remota(False)
        self.addCleanup(drenagem.definir_remota, False)
        self.addCleanup(util.watch_pause, None)
        self.addCleanup(util.use_retomada, None)
        os.makedirs(os.path.join(self.dir.name, "work", "job-7"))
        self.aviso = util.arquivo_de_pausa(7)

    def test_avisa_so_pausando_e_uma_vez(self):
        self.assertEqual(drenagem.avisar_pausa({7}), [])
        drenagem.definir_remota(True)  # drenar sem pausa: os passos terminam
        self.assertFalse(drenagem.pausando())
        self.assertEqual(drenagem.avisar_pausa({7}), [])
        drenagem.definir_remota(True, True)
        self.assertTrue(drenagem.ativa())
        self.assertEqual(drenagem.avisar_pausa({7, 8}), [7])  # o job 8 não tem pasta nesta máquina
        self.assertEqual(drenagem.avisar_pausa({7}), [])
        self.assertTrue(os.path.exists(self.aviso))

    def test_arquivo_pausar_na_maquina(self):
        open(os.path.join(self.dir.name, "PAUSAR"), "w").close()
        self.assertTrue(drenagem.pausando() and drenagem.ativa())
        drenagem.limpar_no_boot()
        self.assertFalse(drenagem.pausando())

    def test_run_para_o_processo_com_o_aviso(self):
        util.watch_pause(self.aviso)
        threading.Timer(0.5, lambda: open(self.aviso, "w").close()).start()
        inicio = time.monotonic()
        with self.assertRaises(util.Pausado):
            util.run(["sleep", "30"], self.dir.name, lambda _: None, timeout=60)
        self.assertLess(time.monotonic() - inicio, 10)
        # Com o aviso já lá, nem começa.
        with self.assertRaises(util.Pausado):
            util.run(["true"], self.dir.name, lambda _: None)

    def test_agente_devolve_a_sessao_e_volta_nela(self):
        chamadas = []
        stream = mock.Mock(session="ses-1")

        def attempt(agent_id, prompt, repo_dir, mcp, log, timeout, model, limits, resume, *a):
            chamadas.append((prompt, resume))
            if len(chamadas) == 1:
                e = util.Pausado("o worker vai ser atualizado")
                e.session = "ses-1"
                raise e
            return 0, "pronto", "", stream
        with mock.patch.object(agents, "_attempt", side_effect=attempt):
            with self.assertRaises(util.Pausado) as ctx:
                agents.run_agent("claude-code", "faça o item", self.dir.name, None, lambda _: None)
            self.assertEqual(ctx.exception.session, "ses-1")
            # O worker novo: o passo volta com a sessão, e a primeira execução continua dela, uma vez só.
            util.use_retomada("ses-1")
            agents.run_agent("claude-code", "faça o item", self.dir.name, None, lambda _: None)
            agents.run_agent("claude-code", "outra execução", self.dir.name, None, lambda _: None)
        self.assertEqual(chamadas[1], (agents.RETOMADA_PAUSA, "ses-1"))
        self.assertEqual(chamadas[2], ("outra execução", None))

    def test_execute_devolve_o_passo_a_fila(self):
        pedidos = []

        def api(method, path, body=None):
            pedidos.append((method, path, body))
            return {}

        def dispatch(task, log, upload):
            e = util.Pausado("o worker vai ser atualizado")
            e.session = "ses-9"
            raise e
        task = {"id": 41, "key": "code", "step": "code", "job": {"id": 7, "agent": "claude-code"}, "repo": {"name": "d/r"}}
        with mock.patch.object(main, "api", side_effect=api), mock.patch.object(steps, "dispatch", side_effect=dispatch), \
                mock.patch.object(main.sandbox, "isolated", return_value=False), \
                mock.patch.object(steps, "tenant", return_value=None), mock.patch.object(main, "restore_checkpoint"), \
                mock.patch.object(main, "save_checkpoint") as cp, mock.patch.object(main.visao, "relatar"):
            main.execute(task)
        self.assertIn(("POST", "/tasks/41/pausar", {"worker": main.NAME, "sessao": "ses-9"}), pedidos)
        self.assertFalse(any(p[1].endswith("/complete") for p in pedidos))
        cp.assert_called_once()
        self.assertEqual(main._jobs_rodando, {})


if __name__ == "__main__":
    unittest.main()
