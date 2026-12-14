"""O login da própria CLI (login_cli.py): a pasta de login do usuário vai montada no sandbox, o portão só deixa passar os
hosts do fornecedor e nunca lê o que está na pasta, a CLI roda sem as chaves do portão e o plano pessoal tem poucas vagas.

    cd worker && python3 -m unittest discover tests
"""

import os
import tempfile
import threading
import time
import unittest
from unittest import mock

from vvbuilder_worker import agents, clis, gateway, login_cli, sandbox
from vvbuilder_worker.util import run

SEGREDO = "sk-ant-oat01-sessao-de-teste-nao-pode-vazar"


class Login(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        os.makedirs(os.path.join(self.home.name, ".claude"))
        with open(os.path.join(self.home.name, ".claude", ".credentials.json"), "w") as f:
            f.write('{"claudeAiOauth": {"accessToken": "%s"}}' % SEGREDO)
        self.env = mock.patch.dict(os.environ, {"WORKER_LOGIN_CLI": "claude-code, codex", "WORKER_LOGIN_HOME": self.home.name})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.home.cleanup()

    def test_so_os_agentes_ligados_e_os_hosts_deles(self):
        self.assertEqual(login_cli.ligados(), ["claude-code", "codex"])
        self.assertIn("api.anthropic.com", login_cli.hosts())
        self.assertIn("chatgpt.com", login_cli.hosts())
        self.assertNotIn("api.githubcopilot.com", login_cli.hosts())
        self.assertTrue(gateway.host_allowed("api.anthropic.com"))
        with mock.patch.dict(os.environ, {"WORKER_LOGIN_CLI": ""}):
            self.assertEqual(login_cli.montagens("/job/.home"), [])
            self.assertNotIn("chatgpt.com", gateway.allowed_hosts())

    def test_a_pasta_vai_montada_para_leitura_e_escrita_no_home_do_sandbox(self):
        args = login_cli.montagens("/work/job-7/.home")
        self.assertIn(f"type=bind,src={self.home.name}/.claude,dst=/work/job-7/.home/.claude", args)
        self.assertIn(f"type=bind,src={self.home.name}/.codex,dst=/work/job-7/.home/.codex", args)
        self.assertFalse(any("readonly" in a for a in args), "a CLI renova o token na pasta: só leitura derrubaria a sessão")
        self.assertTrue(any(".claude" in a for a in sandbox._mount_args(7)))

    def test_o_portao_nunca_le_o_arquivo_de_login(self):
        env = gateway.sandbox_env(7, "http://portao:8399")
        self.assertFalse(any(SEGREDO in v for v in env.values()))
        self.assertNotIn(SEGREDO, gateway.segredos(7))
        for provedor in gateway.PROVIDERS:
            self.assertNotEqual(gateway.real_key(provedor), SEGREDO)
        gateway.revoke(7)

    def test_a_cli_roda_sem_as_chaves_nem_o_endereco_do_portao(self):
        self.assertEqual(login_cli.env("claude-code")["ANTHROPIC_BASE_URL"], None)
        self.assertEqual(login_cli.env("gemini"), {})
        with mock.patch.dict(os.environ, {"VVBUILDER_INSIDE_SANDBOX": "1", "ANTHROPIC_API_KEY": "vvb-token", "ANTHROPIC_BASE_URL": "http://portao"}):
            linhas: list[str] = []
            code, saida = run(["sh", "-c", "echo chave=${ANTHROPIC_API_KEY:-nenhuma} base=${ANTHROPIC_BASE_URL:-nenhuma}"], self.home.name,
                              linhas.append, env=login_cli.env("claude-code"))
        self.assertEqual(code, 0)
        self.assertIn("chave=nenhuma base=nenhuma", saida)

    def test_o_painel_ve_o_login_e_o_comando_para_entrar(self):
        cap = agents.AGENTS["claude-code"].capability()
        self.assertTrue(cap["configured"])
        self.assertTrue(cap["login_cli"])
        self.assertTrue(cap["plano_pessoal"])
        self.assertEqual(cap["keys"], [])
        self.assertIn("/login", cap["entrar"])
        with mock.patch.dict(os.environ, {"WORKER_LOGIN_CLI": "gemini"}):
            self.assertIn("suspende", login_cli.capacidade("gemini")["risco"])
            self.assertEqual(login_cli.capacidade("gemini")["pasta"], False)  # sem a pasta .gemini: falta o login

    def test_copilot_entra_como_agente_acp_no_login(self):
        # O Copilot CLI vem do kit cli-copilot (clis.py), como qualquer outra CLI.
        self.assertEqual(clis.de("acp-copilot")["comando"], ["copilot", "--acp", "--stdio"])
        self.assertEqual(clis.de("acp-copilot")["adaptador"], "acp")

    def test_plano_pessoal_tem_poucas_vagas(self):
        with mock.patch.object(login_cli, "PARALELO", 1):
            login_cli._vagas.clear()
            dentro, maximo = [0], [0]
            trava = threading.Lock()

            def passo():
                with login_cli.vaga("claude-code"):
                    with trava:
                        dentro[0] += 1
                        maximo[0] = max(maximo[0], dentro[0])
                    time.sleep(0.05)
                    with trava:
                        dentro[0] -= 1
            threads = [threading.Thread(target=passo) for _ in range(3)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(maximo[0], 1)
            login_cli._vagas.clear()
        with login_cli.vaga("opencode"):  # fora do login: sem vaga nenhuma
            pass


class PrepararHomeTest(unittest.TestCase):
    def test_cria_o_claude_json_minimo_so_com_o_claude_no_login(self):
        with tempfile.TemporaryDirectory() as h:
            with mock.patch.dict(os.environ, {"WORKER_LOGIN_CLI": "codex"}):
                login_cli.preparar_home(h)
            self.assertFalse(os.path.exists(os.path.join(h, ".claude.json")))
            with mock.patch.dict(os.environ, {"WORKER_LOGIN_CLI": "claude-code"}):
                login_cli.preparar_home(h)
            with open(os.path.join(h, ".claude.json"), encoding="utf-8") as f:
                self.assertIn("hasCompletedOnboarding", f.read())

    def test_nao_sobrescreve_o_que_a_cli_ja_gravou(self):
        with tempfile.TemporaryDirectory() as h:
            arq = os.path.join(h, ".claude.json")
            with open(arq, "w", encoding="utf-8") as f:
                f.write('{"numStartups": 3}')
            with mock.patch.dict(os.environ, {"WORKER_LOGIN_CLI": "claude-code"}):
                login_cli.preparar_home(h)
            with open(arq, encoding="utf-8") as f:
                self.assertEqual(f.read(), '{"numStartups": 3}')


if __name__ == "__main__":
    unittest.main()
