"""Várias contas da mesma CLI (login_cli.py, WORKER_LOGIN_CONTAS): a pasta de cada conta vai montada no sandbox e o passo
cuja rota escolheu a conta roda a CLI com CLAUDE_CONFIG_DIR ou CODEX_HOME apontando para ela.

    cd worker && python3 -m unittest tests.test_login_contas
"""

import os
import threading
import unittest
from unittest import mock

from vvbuilder_worker import login_cli

CONTAS = "claude-trabalho=claude-code:.vvbuilder/contas/claude-trabalho, codex-2=codex:/srv/codex-2, ruim=simulado:x, X=codex:y"


class Contas(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"WORKER_LOGIN_CLI": "claude-code", "WORKER_LOGIN_HOME": "/home/v", "WORKER_LOGIN_CONTAS": CONTAS})
        self.env.start()
        os.environ.pop("VVBUILDER_INSIDE_SANDBOX", None)
        login_cli.definir_conta(None)

    def tearDown(self):
        self.env.stop()
        login_cli.definir_conta(None)

    def test_le_as_contas_e_ignora_as_ruins(self):
        self.assertEqual(login_cli.contas(), {"claude-trabalho": ("claude-code", "/home/v/.vvbuilder/contas/claude-trabalho"),
                                              "codex-2": ("codex", "/srv/codex-2")})
        self.assertEqual(login_cli.contas_de("codex"), ["codex-2"])
        with mock.patch.dict(os.environ, {"WORKER_LOGIN_CONTAS": "w=claude-code:C:/Users/v/contas/w"}):
            self.assertEqual(login_cli.contas(), {"w": ("claude-code", "C:/Users/v/contas/w")})

    def test_cada_conta_montada_no_sandbox_e_os_ids_no_ambiente(self):
        m = login_cli.montagens("/job/.home")
        self.assertIn("type=bind,src=/home/v/.vvbuilder/contas/claude-trabalho,dst=/vvbuilder-contas/claude-trabalho", m)
        self.assertIn("type=bind,src=/srv/codex-2,dst=/vvbuilder-contas/codex-2", m)
        self.assertEqual(login_cli.sandbox_env(), {"WORKER_LOGIN_CONTAS_SANDBOX": "claude-trabalho=claude-code,codex-2=codex"})

    def test_a_conta_do_passo_aponta_a_cli_para_a_pasta_dela(self):
        self.assertNotIn("CLAUDE_CONFIG_DIR", login_cli.env("claude-code"))
        login_cli.definir_conta("claude-trabalho")
        self.assertEqual(login_cli.env("claude-code")["CLAUDE_CONFIG_DIR"], "/home/v/.vvbuilder/contas/claude-trabalho")
        self.assertIsNone(login_cli.env("claude-code")["ANTHROPIC_API_KEY"])  # o login continua tirando as chaves
        self.assertNotIn("CODEX_HOME", login_cli.env("codex"))  # a conta é de outra CLI
        login_cli.definir_conta("nao-existe")
        self.assertNotIn("CLAUDE_CONFIG_DIR", login_cli.env("claude-code"))

    def test_dentro_do_sandbox_a_pasta_montada(self):
        with mock.patch.dict(os.environ, {"VVBUILDER_INSIDE_SANDBOX": "1", "WORKER_LOGIN_CONTAS": "",
                                          "WORKER_LOGIN_CONTAS_SANDBOX": "codex-2=codex"}):
            login_cli.definir_conta("codex-2")
            self.assertEqual(login_cli.env("codex"), {"CODEX_HOME": "/vvbuilder-contas/codex-2"})

    def test_a_conta_vale_so_na_thread_do_passo(self):
        login_cli.definir_conta("codex-2")
        visto = []
        t = threading.Thread(target=lambda: visto.append(login_cli.env("codex")))
        t.start(); t.join()
        self.assertEqual(visto, [{}])
        self.assertEqual(login_cli.env("codex"), {"CODEX_HOME": "/srv/codex-2"})

    def test_vagas_por_conta(self):
        with mock.patch.object(login_cli, "PARALELO", 1):
            login_cli._vagas.clear()
            with login_cli.vaga("claude-code"):
                # a conta de trabalho tem a vaga dela: não espera a da conta padrão
                ok = threading.Event()
                t = threading.Thread(target=lambda: (login_cli.vaga("claude-code", "claude-trabalho").__enter__(), ok.set()))
                t.start(); t.join(2)
                self.assertTrue(ok.is_set())
            login_cli._vagas.clear()


class ContaDaTarefa(unittest.TestCase):
    def test_revisao_usa_a_conta_do_revisor(self):
        from vvbuilder_worker import login_cli
        t = {"step": "critique", "job": {"conta": "a"}, "reviewer": {"agent": "codex", "conta": "b"}}
        self.assertEqual(login_cli.conta_da_tarefa(t), "b")
        self.assertEqual(login_cli.conta_da_tarefa({**t, "step": "code"}), "a")
        self.assertIsNone(login_cli.conta_da_tarefa({"step": "critique", "job": {}, "reviewer": {}}))


class Capacidade(unittest.TestCase):
    def test_o_heartbeat_leva_as_contas_da_cli(self):
        with mock.patch.dict(os.environ, {"WORKER_LOGIN_CLI": "", "WORKER_LOGIN_HOME": "/home/v", "WORKER_LOGIN_CONTAS": CONTAS}):
            self.assertEqual(login_cli.capacidade("codex"), {"contas": ["codex-2"]})
            self.assertEqual(login_cli.capacidade("gemini"), {})
