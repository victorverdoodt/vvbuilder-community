"""Chave de IA por conta e por cliente no cofre (agent_keys.py, gateway.py, login_cli.py): "VAR@conta" e
"VAR@cliente:nome" ficam fora do ambiente do processo e o portão escolhe pelo passo (conta, cliente, sem escopo).

    cd worker && python3 -m unittest tests.test_cofre_escopo
"""

import os
import shutil
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import agent_keys, agents, gateway, login_cli, machine


class Escopo(unittest.TestCase):
    def setUp(self):
        self.patches = [mock.patch.object(agent_keys, "_escopadas", {"ANTHROPIC_API_KEY@empresa": "sk-empresa",
                                                                      "ANTHROPIC_API_KEY@cliente:acme": "sk-acme",
                                                                      "DEEPSEEK_API_KEY@cliente:acme": "ds-acme"}),
                        mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-operador"}, clear=False)]
        for p in self.patches:
            p.start()
        for v in ("DEEPSEEK_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "VVBUILDER_INSIDE_SANDBOX", "WORKER_LOGIN_CLI", "WORKER_LOGIN_CONTAS"):
            os.environ.pop(v, None)
        self.job = 9101
        gateway.issue(self.job)

    def tearDown(self):
        gateway.revoke(self.job)
        login_cli.definir_conta(None)
        for p in reversed(self.patches):
            p.stop()

    def test_nomes_com_escopo(self):
        self.assertTrue(agent_keys.valido("ANTHROPIC_API_KEY@empresa"))
        self.assertTrue(agent_keys.valido("OPENAI_API_KEY@cliente:acme"))
        for ruim in ("PATH@empresa", "ANTHROPIC_API_KEY@Empresa", "ANTHROPIC_API_KEY@cliente:", "OPENCODE_MODEL@empresa",
                     "ANTHROPIC_API_KEY@cliente:acme/x"):
            self.assertFalse(agent_keys.valido(ruim), ruim)

    def test_ordem_conta_cliente_sem_escopo(self):
        self.assertEqual(agent_keys.chave("ANTHROPIC_API_KEY", "empresa", "acme"), "sk-empresa")
        self.assertEqual(agent_keys.chave("ANTHROPIC_API_KEY", None, "acme"), "sk-acme")
        self.assertEqual(agent_keys.chave("ANTHROPIC_API_KEY", "outra", "beta"), "sk-operador")
        self.assertIsNone(agent_keys.chave("ANTHROPIC_API_KEY", None, "beta", so_propria=True))
        self.assertEqual(agent_keys.chave("DEEPSEEK_API_KEY", None, "acme", so_propria=True), "ds-acme")

    def test_portao_troca_o_token_pela_chave_do_escopo_do_job(self):
        token = gateway.issue(self.job)
        for escopo, esperada in (((None, None), "sk-operador"), (("empresa", "acme"), "sk-empresa"), ((None, "acme"), "sk-acme")):
            gateway.definir_escopo(self.job, *escopo)
            headers, _, job = gateway._swap_auth("anthropic", {"x-api-key": token}, "")
            self.assertEqual((job, headers["x-api-key"]), (self.job, esperada), escopo)
        # O cliente que só usa a chave dele, sem chave da DeepSeek nem da OpenAI: o portão não cai na do operador.
        gateway.definir_escopo(self.job, None, "beta", True)
        self.assertIsNone(gateway.real_key("anthropic", self.job))
        gateway.definir_escopo(self.job, None, "acme", True)
        self.assertEqual(gateway.real_key("deepseek", self.job), "ds-acme")

    def test_escopo_some_com_o_job(self):
        gateway.definir_escopo(self.job, "empresa")
        gateway.revoke(self.job)
        self.assertEqual(gateway.escopo(self.job), {})

    def test_sandbox_recebe_o_token_na_variavel_que_so_tem_chave_com_escopo(self):
        env = gateway.sandbox_env(self.job, "http://portao:8399")
        self.assertEqual(env["DEEPSEEK_API_KEY"], gateway.issue(self.job))
        self.assertNotIn("ds-acme", env.values())

    def test_valores_com_escopo_entram_nos_segredos(self):
        self.assertTrue({"sk-empresa", "sk-acme", "ds-acme"} <= set(gateway.segredos(self.job)))

    def test_chave_do_escopo_vale_mais_que_o_login_da_cli(self):
        with mock.patch.dict(os.environ, {"WORKER_LOGIN_CLI": "claude-code"}):
            login_cli.definir_conta(None, "beta")
            self.assertIsNone(login_cli.env("claude-code")["ANTHROPIC_API_KEY"])  # sem chave do escopo: o login
            login_cli.definir_conta("empresa", None)
            self.assertEqual(login_cli.env("claude-code"), {})  # a conta com chave no cofre: o token do job e o portão
            login_cli.definir_conta(None, "acme")
            self.assertEqual(login_cli.usa_chave("claude-code"), "cliente:acme")
            self.assertIsNone(login_cli.usa_chave("codex"))  # o acme não tem chave da OpenAI

    def test_dentro_do_sandbox_os_escopos_chegam_pelo_ambiente(self):
        env = login_cli.sandbox_env()
        self.assertEqual(env["WORKER_ESCOPOS_SANDBOX"],
                         "cliente:acme=ANTHROPIC_API_KEY;DEEPSEEK_API_KEY,empresa=ANTHROPIC_API_KEY")
        with mock.patch.dict(os.environ, {"VVBUILDER_INSIDE_SANDBOX": "1", "WORKER_LOGIN_CLI": "claude-code", **env}), \
             mock.patch.object(agent_keys, "_escopadas", {}):
            login_cli.definir_conta("empresa")
            self.assertEqual(login_cli.env("claude-code"), {})

    def test_conta_de_chave_sem_vaga_do_plano_pessoal(self):
        with mock.patch.dict(os.environ, {"WORKER_LOGIN_CLI": "claude-code"}):
            login_cli.definir_conta("empresa")
            with mock.patch.object(login_cli, "_vagas", {}):
                with login_cli.vaga("claude-code", "empresa"):
                    self.assertEqual(login_cli._vagas, {})

    def test_capability_mostra_as_contas_de_chave_e_os_escopos(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": ""}), mock.patch("shutil.which", return_value=None):
            cap = login_cli.capacidade_escopos(agents.AGENTS["claude-code"].capability(), agents.AGENTS["claude-code"].keys)
        self.assertTrue(cap["configured"])
        self.assertFalse(cap["sem_escopo"])
        self.assertEqual(cap["contas"], ["empresa"])
        self.assertEqual(cap["escopos"], {"cliente:acme": ["ANTHROPIC_API_KEY"], "empresa": ["ANTHROPIC_API_KEY"]})
        self.assertNotIn("sk-empresa", repr(cap))


@unittest.skipUnless(shutil.which("node"), "sem Node")
class DoPainel(unittest.TestCase):
    """O envelope "VAR@escopo" que chega no heartbeat abre fora do ambiente do processo e sai quando o painel tira."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.patches = [mock.patch.object(agent_keys, "KEYPAIR", os.path.join(self.dir.name, "agent-keys.json")),
                        mock.patch.object(agent_keys, "_keys", None), mock.patch.object(agent_keys, "_applied", {}),
                        mock.patch.object(agent_keys, "_before", {}), mock.patch.object(agent_keys, "_escopadas", {}),
                        mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "do-env"}, clear=False)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.dir.cleanup()

    def test_chave_da_conta_fica_fora_do_ambiente(self):
        nome = "ANTHROPIC_API_KEY@empresa"
        env = machine.seal("seal", {"publicKey": agent_keys.public_key(), "plain": {nome: "sk-empresa"}})
        self.assertEqual(agent_keys.apply({nome: env}), [nome])
        self.assertEqual(os.environ["ANTHROPIC_API_KEY"], "do-env")
        self.assertEqual(agent_keys.chave("ANTHROPIC_API_KEY", "empresa"), "sk-empresa")
        self.assertEqual(agent_keys.contas_com_chave(), {"empresa": ["ANTHROPIC_API_KEY"]})
        enviados = []
        self.assertEqual(agent_keys.repassar([{"name": "w2", "public_key": agent_keys.public_key(), "vars": [nome]}],
                                             lambda d, v, s: enviados.append((d, v)), log=lambda *_: None), 1)
        self.assertEqual(enviados, [("w2", nome)])
        self.assertEqual(agent_keys.apply({}), [nome])
        self.assertEqual(agent_keys.escopadas(), [])
        self.assertEqual(os.environ["ANTHROPIC_API_KEY"], "do-env")


if __name__ == "__main__":
    unittest.main()
