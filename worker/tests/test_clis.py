"""As CLIs como plugins (clis.py) e as formas de entrar de cada uma (autenticacao.py): os manifestos dos kits kits/cli-*,
uma CLI nova por um kit sem mudar o motor, e a conta do painel (login numa pasta, ou direta com o segredo do cofre).

    cd worker && python3 -m unittest tests.test_clis
"""

import json
import os
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import agent_keys, agents, autenticacao, clis, login_cli, observe


class Manifestos(unittest.TestCase):
    def test_as_cinco_de_sempre_vem_dos_kits(self):
        todas = clis.todas()
        self.assertEqual({k: todas[k]["adaptador"] for k in ("claude-code", "codex", "gemini", "opencode", "acp-copilot")},
                         {"claude-code": "claude-code", "codex": "codex", "gemini": "gemini", "opencode": "opencode", "acp-copilot": "acp"})
        self.assertEqual(list(agents.AGENTS)[:5], ["claude-code", "codex", "gemini", "opencode", "simulado"])
        self.assertEqual(todas["claude-code"]["origem"], "kit cli-claude-code")
        self.assertEqual(login_cli.VARIAVEL_DA_CONTA["gemini"], "GEMINI_CLI_HOME")
        self.assertIn("opencode", login_cli.VARIAVEL_E_RAIZ)

    def test_toda_cli_traz_formas_de_entrar(self):
        for cid, m in clis.todas().items():
            with self.subTest(cli=cid):
                self.assertTrue(m["autenticacao"], f"{cid} sem formas de entrar")
        formas = {m["id"] for m in clis.de("claude-code")["autenticacao"]}
        self.assertTrue({"assinatura", "token-longo", "api", "gateway", "bedrock", "vertex", "foundry"} <= formas)

    def test_uma_cli_nova_entra_por_um_kit(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "cli-glm"))
            with open(os.path.join(d, "cli-glm", "kit.json"), "w") as f:
                json.dump({"id": "cli-glm", "clis": {
                    "claude-glm": {"rotulo": "Claude Code com GLM", "adaptador": "claude-code", "binario": "claude",
                                   "autenticacao": [{"id": "api", "forma": "direto", "segredos": ["ANTHROPIC_AUTH_TOKEN"],
                                                     "fixos": {"ANTHROPIC_BASE_URL": "https://api.z.ai/api/anthropic"}, "hosts": ["api.z.ai"]}]},
                    "ruim": {"adaptador": "nao-existe", "binario": "x"},
                    "acp-sem-comando": {"adaptador": "acp", "binario": "x"}}}, f)
            novas = clis.dos_kits([d])
        self.assertEqual(list(novas), ["claude-glm"])
        self.assertEqual(novas["claude-glm"]["autenticacao"][0]["segredos"], [{"var": "ANTHROPIC_AUTH_TOKEN", "rotulo": "ANTHROPIC_AUTH_TOKEN"}])
        with mock.patch.object(clis, "_cache", {**clis.todas(), **novas}):
            self.assertIsInstance(observe.stream_for("claude-glm"), observe.ClaudeStream)
            self.assertEqual(clis.binario("claude-glm"), "claude")

    def test_formas_ruins_ficam_de_fora(self):
        metodos = autenticacao.validar([{"id": "ok", "forma": "login"}, {"id": "ok", "forma": "login"}, {"id": "x", "forma": "magica"},
                                        {"id": "sem-segredo", "forma": "chave"}, {"id": "Maiuscula", "forma": "login"},
                                        {"id": "env", "forma": "direto", "fixos": {"path": "x", "OK_VAR": "1"}, "segredos": ["nao é var"]}])
        self.assertEqual([m["id"] for m in metodos], ["ok", "env"])
        self.assertEqual(metodos[1]["fixos"], {"OK_VAR": "1"})
        self.assertEqual(metodos[1]["segredos"], [])

    def test_o_heartbeat_leva_o_catalogo(self):
        cat = autenticacao.para_heartbeat(clis.todas())
        self.assertTrue(cat["claude-code"]["varias_contas"])
        self.assertIn("bedrock", [m["id"] for m in cat["claude-code"]["metodos"]])


BEDROCK = {"id": "aws", "cli": "claude-code", "metodo": "bedrock", "forma": "direto", "config": {"AWS_REGION": "us-east-1"}}


class ContaDoPainel(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"WORKER_LOGIN_CLI": "claude-code", "WORKER_LOGIN_HOME": "/home/v", "WORKER_LOGIN_CONTAS": ""})
        self.env.start()
        os.environ.pop("VVBUILDER_INSIDE_SANDBOX", None)
        login_cli.definir_conta(None)
        login_cli.definir_ambiente(None)

    def tearDown(self):
        self.env.stop()
        login_cli.do_painel([])
        agent_keys._escopadas.clear()
        login_cli.definir_conta(None)
        login_cli.definir_ambiente(None)

    def test_conta_de_login_do_painel_vira_pasta_montada(self):
        self.assertTrue(login_cli.do_painel([{"id": "claude-trabalho", "cli": "claude-code", "metodo": "assinatura", "forma": "login",
                                              "pasta": ".vvbuilder/contas/claude-trabalho"}]))
        self.assertFalse(login_cli.do_painel([{"id": "claude-trabalho", "cli": "claude-code", "metodo": "assinatura", "forma": "login",
                                               "pasta": ".vvbuilder/contas/claude-trabalho"}]))
        self.assertEqual(login_cli.contas()["claude-trabalho"], ("claude-code", "/home/v/.vvbuilder/contas/claude-trabalho"))
        self.assertIn("type=bind,src=/home/v/.vvbuilder/contas/claude-trabalho,dst=/vvbuilder-contas/claude-trabalho", login_cli.montagens("/j/.home"))
        self.assertIn("claude-trabalho", login_cli.capacidade("claude-code")["contas"])

    def test_conta_direta_so_fica_pronta_com_o_segredo(self):
        login_cli.do_painel([BEDROCK])
        self.assertEqual(login_cli.ambiente_da_conta("aws"), (None, []))
        self.assertNotIn("contas", login_cli.capacidade("claude-code"))
        agent_keys._escopadas["AWS_BEARER_TOKEN_BEDROCK@aws"] = "segredo-aws"
        amb, hosts = login_cli.ambiente_da_conta("aws")
        self.assertEqual(amb["env"], {"CLAUDE_CODE_USE_BEDROCK": "1", "AWS_REGION": "us-east-1", "AWS_BEARER_TOKEN_BEDROCK": "segredo-aws"})
        self.assertIn("bedrock-runtime.*.amazonaws.com", hosts)
        self.assertIn("aws", login_cli.capacidade("claude-code")["contas"])

    def test_o_passo_da_conta_direta_roda_sem_o_portao(self):
        login_cli.do_painel([BEDROCK])
        agent_keys._escopadas["AWS_BEARER_TOKEN_BEDROCK@aws"] = "segredo-aws"
        login_cli.definir_conta("aws")
        env = login_cli.env("claude-code")
        self.assertIsNone(env["ANTHROPIC_BASE_URL"])  # o endereço do portão sai
        self.assertIsNone(env["ANTHROPIC_API_KEY"])
        self.assertEqual(env["AWS_BEARER_TOKEN_BEDROCK"], "segredo-aws")
        self.assertEqual(login_cli.env("codex"), {})  # a conta é de outra CLI

    def test_no_sandbox_o_ambiente_vem_no_pedido_e_o_json_vira_arquivo(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"VVBUILDER_INSIDE_SANDBOX": "1"}), \
             mock.patch.object(autenticacao.tempfile, "tempdir", d):
            login_cli.definir_ambiente({"cli": "gemini", "metodo": "vertex", "env": {"GOOGLE_APPLICATION_CREDENTIALS": '{"type": "service_account"}',
                                                                                      "GOOGLE_GENAI_USE_VERTEXAI": "true"},
                                        "arquivos": ["GOOGLE_APPLICATION_CREDENTIALS"]})
            env = login_cli.env("gemini")
            caminho = env["GOOGLE_APPLICATION_CREDENTIALS"]
            self.assertTrue(caminho.startswith(d))
            with open(caminho) as f:
                self.assertEqual(json.load(f), {"type": "service_account"})
            self.assertEqual(oct(os.stat(caminho).st_mode & 0o777), "0o600")
            self.assertEqual(login_cli.env("gemini")["GOOGLE_APPLICATION_CREDENTIALS"], caminho)  # uma vez só

    def test_o_cofre_aceita_o_segredo_das_formas_so_com_a_conta(self):
        self.assertTrue(agent_keys.valido("AWS_BEARER_TOKEN_BEDROCK@aws"))
        self.assertFalse(agent_keys.valido("AWS_BEARER_TOKEN_BEDROCK"))  # nunca no ambiente do worker
        self.assertFalse(agent_keys.valido("AWS_BEARER_TOKEN_BEDROCK@cliente:acme"))
        self.assertFalse(agent_keys.valido("PATH@aws"))
        self.assertTrue(agent_keys.valido("ANTHROPIC_API_KEY"))


class KitsDeCliTests(unittest.TestCase):
    """A imagem base vem sem CLI: cada uma é um kit com o pacote no kit.json e o Dockerfile curto que chama o instalador."""

    RAIZ = os.path.join(os.path.dirname(__file__), "..", "..")

    def test_imagem_base_sem_cli_e_kits_pelo_instalador(self):
        base = open(os.path.join(self.RAIZ, "worker", "Dockerfile"), encoding="utf-8").read()
        for pacote in ("@anthropic-ai/claude-code", "@openai/codex", "@google/gemini-cli", "opencode-ai", "@github/copilot"):
            self.assertNotIn(pacote, base)
        self.assertIn('ARG CLIS=""', base)
        todos = sorted(k for k in os.listdir(os.path.join(self.RAIZ, "kits")) if k.startswith("cli-"))
        # O kit do relay do ChatGPT é de script (instalar.script, sem npm): test_chatgpt_relay.py cobre o resto dele.
        kits = [k for k in todos if json.load(open(os.path.join(self.RAIZ, "kits", k, "kit.json"), encoding="utf-8"))["instalar"].get("npm")]
        self.assertEqual(kits, ["cli-claude-code", "cli-codex", "cli-copilot", "cli-gemini", "cli-opencode"])
        self.assertEqual(sorted(set(todos) - set(kits)), ["cli-chatgpt-relay"])
        relay = open(os.path.join(self.RAIZ, "kits", "cli-chatgpt-relay", "Dockerfile"), encoding="utf-8").read()
        # O Dockerfile do relay não depende do instalar_cli.mjs da imagem de baixo: o plugin do VVPost o monta sobre a
        # imagem fixada, anterior ao "instalar.script". Ele põe o binário e o kit.json onde o worker acha as CLIs.
        self.assertIn("/usr/local/bin/chatgpt-relay", relay)
        self.assertIn("/opt/vvbuilder-kits/cli-chatgpt-relay/kit.json", relay)
        self.assertNotIn("npm install", relay)
        for k in kits:
            with self.subTest(kit=k):
                kit = json.load(open(os.path.join(self.RAIZ, "kits", k, "kit.json"), encoding="utf-8"))
                self.assertTrue(kit["instalar"]["npm"] and kit["instalar"]["versao"])
                docker = open(os.path.join(self.RAIZ, "kits", k, "Dockerfile"), encoding="utf-8").read()
                self.assertIn(f"COPY kits/{k}/kit.json /tmp/kit/kit.json", docker)
                self.assertIn("node /opt/vvbuilder/instalar_cli.mjs /tmp/kit", docker)
                self.assertNotIn("npm install", docker)


if __name__ == "__main__":
    unittest.main()
