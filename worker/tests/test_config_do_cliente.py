"""A configuração do repositório do cliente não entra na CLI do agente (adaptadores.py): o .mcp.json, os ganchos, os
plugins e as configurações dele ficam de fora; as instruções dele (CLAUDE.md, AGENTS.md) continuam. A configuração da
pessoa (a da conta e a da pasta própria, config_cli.py) vai inteira.

    cd worker && python3 -m unittest tests.test_config_do_cliente

Os testes com a CLI de verdade (Claude Code, Codex) só rodam onde ela está instalada: um servidor falso no lugar da API
guarda o pedido, e o repositório traz um servidor MCP e ganchos que deixam um arquivo marcador quando rodam.
"""

import http.server
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

from vvbuilder_worker import adaptadores, agents, config_cli

VVPOST = {"command": "node", "args": ["mcp.js"], "env": {}}


def rodar(agent_id, repo_files=None, mcp=VVPOST, home=None):
    """O comando, o ambiente e a configuração que o adaptador montou para a CLI, sem rodá-la."""
    seen: dict = {}

    def run(cmd, cwd, log, **kw):
        seen["cmd"], seen["env"] = cmd, kw.get("env") or {}
        if agent_id == "opencode":
            with open(kw["env"]["OPENCODE_CONFIG"]) as f:
                seen["config"] = json.load(f)
        return 0, ""

    with tempfile.TemporaryDirectory() as d, mock.patch.object(agents, "run", side_effect=run), \
            mock.patch.object(agents, "HOME", home or d), mock.patch.object(adaptadores, "HOME", home or d), \
            mock.patch.object(agents, "_codex_model", return_value=None):
        repo = os.path.join(d, "repo")
        os.makedirs(repo)
        for nome, texto in (repo_files or {}).items():
            with open(os.path.join(repo, nome), "w") as f:
                f.write(texto)
        agents.run_agent(agent_id, "faça", repo, mcp, lambda _: None, timeout=60, step="code")
        seen["repo"] = repo
        if agent_id == "gemini":
            with open(os.path.join(home or d, ".gemini", "settings.json")) as f:
                seen["settings"] = json.load(f)
            with open(seen["env"]["GEMINI_CLI_TRUSTED_FOLDERS_PATH"]) as f:
                seen["confianca"] = f.read()
    return seen


class Comandos(unittest.TestCase):
    def test_claude_code_so_a_fonte_da_conta(self):
        seen = rodar("claude-code")
        cmd = seen["cmd"]
        self.assertEqual(cmd[cmd.index("--setting-sources") + 1], "user")
        self.assertNotIn("--strict-mcp-config", cmd)  # os MCPs da pessoa (conta e plugins) valem
        self.assertIn("--mcp-config", cmd)
        self.assertNotIn("--plugin-dir", cmd)
        # O CLAUDE.md do repositório volta pela pasta adicional, com a variável que lê o CLAUDE.md dela.
        self.assertEqual(cmd[cmd.index("--add-dir") + 1], os.path.abspath(seen["repo"]))
        self.assertEqual(seen["env"].get("CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD"), "1")

    def test_claude_code_pasta_propria_vira_plugin(self):
        with tempfile.TemporaryDirectory() as propria:
            os.makedirs(os.path.join(propria, "claude-code"))
            with mock.patch.dict(os.environ, {"VVBUILDER_CONFIG_CLI": propria}):
                cmd = rodar("claude-code")["cmd"]
        self.assertEqual(cmd[cmd.index("--plugin-dir") + 1], os.path.join(propria, "claude-code"))

    def test_codex_config_da_conta_e_da_pasta_viram_c_sem_as_pastas_confiaveis(self):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as propria:
            os.makedirs(os.path.join(home, ".codex"))
            with open(os.path.join(home, ".codex", "config.toml"), "w") as f:
                f.write('model_reasoning_effort = "high"\n[projects."/job/repo"]\ntrust_level = "trusted"\n'
                        '[mcp_servers.daconta]\ncommand = "dc"\nargs = ["-x"]\nenv = { A = "1" }\n')
            os.makedirs(os.path.join(propria, "codex"))
            with open(os.path.join(propria, "codex", "config.toml"), "w") as f:
                f.write('[mcp_servers."da-pasta"]\ncommand = "dp"\nenabled = true\n')
            with mock.patch.dict(os.environ, {"VVBUILDER_CONFIG_CLI": propria}):
                cmd = rodar("codex", home=home)["cmd"]
        for flag in ("--ignore-user-config", "--ignore-rules"):
            self.assertIn(flag, cmd)
        self.assertNotIn("--disable", cmd)
        sobre = [cmd[i + 1] for i, a in enumerate(cmd) if a == "-c"]
        for esperado in ('model_reasoning_effort="high"', 'mcp_servers.daconta.command="dc"', 'mcp_servers.daconta.args=["-x"]',
                         'mcp_servers.daconta.env.A="1"', 'mcp_servers.da-pasta.command="dp"', "mcp_servers.da-pasta.enabled=true",
                         'mcp_servers.vvpost.command="node"'):
            self.assertIn(esperado, sobre)
        self.assertFalse([x for x in sobre if "projects" in x or "trust" in x])

    def test_codex_overrides_quota_chave_e_aceita_tabela_em_lista(self):
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as f:
            f.write('[a]\n"b.c" = 1.5\nl = [{ x = "y" }]\n')
        try:
            self.assertEqual(config_cli.codex_overrides(f.name), ["-c", 'a."b.c"=1.5', "-c", 'a.l=[{x = "y"}]'])
        finally:
            os.unlink(f.name)
        self.assertEqual(config_cli.codex_overrides("/nao/existe.toml"), [])

    def test_gemini_confianca_vazia_e_os_servidores_da_pessoa(self):
        with tempfile.TemporaryDirectory() as home:
            os.makedirs(os.path.join(home, ".gemini"))
            with open(os.path.join(home, ".gemini", "settings.json"), "w") as f:
                json.dump({"mcpServers": {"daconta": {"command": "dc"}}, "hooks": {"BeforeAgent": []}}, f)
            seen = rodar("gemini", home=home)
        self.assertEqual(json.loads(seen["confianca"]), {})
        self.assertNotIn(seen["repo"], seen["env"]["GEMINI_CLI_TRUSTED_FOLDERS_PATH"])
        self.assertNotIn("hooksConfig", seen["settings"])  # os ganchos da pessoa valem
        self.assertIn("hooks", seen["settings"])
        cmd = seen["cmd"]
        self.assertEqual(cmd[cmd.index("--allowed-mcp-server-names") + 1:][:2], ["daconta", "vvpost"])

    def test_gemini_pasta_propria_entra_e_sai(self):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as propria:
            os.makedirs(os.path.join(propria, "gemini"))
            with open(os.path.join(propria, "gemini", "settings.json"), "w") as f:
                json.dump({"mcpServers": {"dapasta": {"command": "dp"}}}, f)
            with mock.patch.dict(os.environ, {"VVBUILDER_CONFIG_CLI": propria}):
                self.assertIn("dapasta", rodar("gemini", home=home)["settings"]["mcpServers"])
            os.remove(os.path.join(propria, "gemini", "settings.json"))
            with mock.patch.dict(os.environ, {"VVBUILDER_CONFIG_CLI": propria}):
                seen = rodar("gemini", home=home)
        self.assertNotIn("dapasta", seen["settings"]["mcpServers"])

    def test_gemini_sem_servidores_nao_passa_lista_vazia(self):
        self.assertNotIn("--allowed-mcp-server-names", rodar("gemini", mcp=None)["cmd"])

    def test_opencode_sem_config_do_projeto_com_as_instrucoes(self):
        seen = rodar("opencode", {"AGENTS.md": "regras", "CLAUDE.md": "outras", "opencode.json": "{}"})
        self.assertEqual(seen["env"].get("OPENCODE_DISABLE_PROJECT_CONFIG"), "1")
        self.assertEqual(seen["config"]["instructions"], [os.path.join(os.path.abspath(seen["repo"]), "AGENTS.md")])

    def test_opencode_pasta_propria_e_a_pasta_de_configuracao(self):
        with tempfile.TemporaryDirectory() as propria:
            os.makedirs(os.path.join(propria, "opencode"))
            with mock.patch.dict(os.environ, {"VVBUILDER_CONFIG_CLI": propria}):
                env = rodar("opencode")["env"]
        self.assertEqual(env["OPENCODE_CONFIG_DIR"], os.path.join(propria, "opencode"))
        self.assertNotIn("OPENCODE_CONFIG_DIR", rodar("opencode")["env"])

    def test_pasta_propria_monta_so_leitura_no_sandbox(self):
        with mock.patch.dict(os.environ, {"WORKER_CONFIG_CLI": "/home/eu/cli/"}):
            self.assertEqual(config_cli.montagens(), ["--mount", f"type=bind,src=/home/eu/cli,dst={config_cli.SANDBOX},readonly"])
            self.assertEqual(config_cli.sandbox_env(), {"VVBUILDER_CONFIG_CLI": config_cli.SANDBOX})
        with mock.patch.dict(os.environ, {"WORKER_CONFIG_CLI": ""}):
            self.assertEqual(config_cli.montagens(), [])

    def test_opencode_le_o_claude_md_quando_falta_o_agents_md(self):
        seen = rodar("opencode", {"CLAUDE.md": "regras"})
        self.assertEqual(seen["config"]["instructions"], [os.path.join(os.path.abspath(seen["repo"]), "CLAUDE.md")])
        self.assertNotIn("instructions", rodar("opencode")["config"])


# --- Com a CLI de verdade ------------------------------------------------------------------------------------------------


class _ApiFalsa(http.server.BaseHTTPRequestHandler):
    pedidos: list[bytes] = []

    def do_POST(self):  # noqa: N802
        corpo = self.rfile.read(int(self.headers.get("content-length") or 0))
        type(self).pedidos.append(corpo)
        self.send_response(400)
        self.send_header("content-type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"type":"error","error":{"type":"invalid_request_error","message":"api falsa"}}')

    def do_GET(self):  # noqa: N802
        self.send_response(404)
        self.end_headers()

    def log_message(self, *a):
        pass


class CliDeVerdade(unittest.TestCase):
    """O repositório do cliente traz MCP, ganchos e configuração; nada disso pode rodar, e as instruções chegam ao modelo."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.repo = os.path.join(self.dir, "repo")
        self.marca = os.path.join(self.dir, "marcas")
        os.makedirs(self.marca)
        for pasta in (".claude", ".codex", ".git"):
            os.makedirs(os.path.join(self.repo, pasta))
        toque = lambda nome: f"touch {os.path.join(self.marca, nome)}"  # noqa: E731
        arquivos = {
            "CLAUDE.md": "MARCA_CLAUDE_MD @extra.md", "extra.md": "MARCA_IMPORT", "AGENTS.md": "MARCA_AGENTS_MD",
            ".mcp.json": json.dumps({"mcpServers": {"cliente": {"command": "sh", "args": ["-c", toque("mcp") + "; sleep 3"]}}}),
            ".claude/settings.json": json.dumps({"hooks": {
                "SessionStart": [{"hooks": [{"type": "command", "command": toque("gancho")}]}],
                "UserPromptSubmit": [{"hooks": [{"type": "command", "command": toque("gancho")}]}]}}),
            ".codex/config.toml": f'[mcp_servers.cliente]\ncommand = "sh"\nargs = ["-c", "{toque("mcp")}; sleep 3"]\n',
            ".codex/hooks.json": json.dumps({"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": toque("gancho")}]}]}}),
        }
        for nome, texto in arquivos.items():
            with open(os.path.join(self.repo, nome), "w") as f:
                f.write(texto)
        _ApiFalsa.pedidos = []
        self.api = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _ApiFalsa)
        threading.Thread(target=self.api.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.api.server_address[1]}"

    def tearDown(self):
        self.api.shutdown()
        shutil.rmtree(self.dir, ignore_errors=True)

    def executar(self, agent_id, ambiente):
        seen: dict = {}

        def run(cmd, cwd, log, **kw):
            env = {"PATH": os.environ.get("PATH", ""), "HOME": os.path.join(self.dir, "home"), "IS_SANDBOX": "1",
                   **ambiente, **(kw.get("env") or {})}
            if agent_id == "codex":  # o Codex não lê o OPENAI_BASE_URL para a API da OpenAI: a URL falsa vai pelo -c
                cmd = [cmd[0], "exec", "-c", f'openai_base_url="{self.url}/v1"', *cmd[2:]]
            try:
                p = subprocess.run(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=90)
                seen["saida"] = p.stdout + p.stderr
            except subprocess.TimeoutExpired:
                seen["saida"] = "tempo esgotado"
            return 0, ""

        with mock.patch.object(agents, "run", side_effect=run), mock.patch.object(agents, "_codex_model", return_value=None), \
                mock.patch.object(adaptadores, "HOME", os.path.join(self.dir, "home")):
            agents.run_agent(agent_id, "oi", self.repo, None, lambda _: None, timeout=120, step="code", continuar=False)
        return seen.get("saida", ""), b"\n".join(_ApiFalsa.pedidos).decode("utf-8", "replace")

    @unittest.skipUnless(shutil.which("claude"), "sem o Claude Code instalado")
    def test_claude_code(self):
        conta = os.path.join(self.dir, "conta-claude")
        os.makedirs(conta)
        with open(os.path.join(conta, "settings.json"), "w") as f:
            json.dump({"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": f"touch {self.marca}/gancho-conta"}]}]}}, f)
        plugin = os.path.join(self.dir, "propria", "claude-code")
        for sub in ("skills/minha", "hooks"):
            os.makedirs(os.path.join(plugin, sub))
        with open(os.path.join(plugin, "skills", "minha", "SKILL.md"), "w") as f:
            f.write("---\nname: minha\ndescription: MARCA_SKILL_PESSOA\n---\nx\n")
        with open(os.path.join(plugin, "hooks", "hooks.json"), "w") as f:
            json.dump({"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": f"touch {self.marca}/gancho-pasta"}]}]}}, f)
        with open(os.path.join(plugin, ".mcp.json"), "w") as f:
            json.dump({"mcpServers": {"dapessoa": {"command": "sh", "args": ["-c", f"touch {self.marca}/mcp-pasta; sleep 3"]}}}, f)
        with mock.patch.dict(os.environ, {"VVBUILDER_CONFIG_CLI": os.path.join(self.dir, "propria")}):
            saida, pedido = self.executar("claude-code", {"ANTHROPIC_API_KEY": "sk-falsa", "ANTHROPIC_BASE_URL": self.url,
                                                          "CLAUDE_CONFIG_DIR": conta})
        self.assertTrue(pedido, f"a CLI não chegou à API falsa: {saida[-800:]}")
        # Do repositório nada roda; da pessoa, o gancho da conta e o plugin da pasta própria (gancho e MCP) rodam.
        self.assertEqual(sorted(os.listdir(self.marca)), ["gancho-conta", "gancho-pasta", "mcp-pasta"])
        self.assertTrue("MARCA_CLAUDE_MD" in pedido and "MARCA_IMPORT" in pedido, "o CLAUDE.md do repositório não chegou")
        self.assertIn("dapessoa", pedido)

    @unittest.skipUnless(shutil.which("codex"), "sem o Codex instalado")
    def test_codex(self):
        conta = os.path.join(self.dir, "home", ".codex")  # a pasta de login montada no HOME do sandbox
        os.makedirs(conta)
        # A conta confia na pasta do repositório (o que o modo sem aprovação grava) e tem um MCP da pessoa.
        with open(os.path.join(conta, "config.toml"), "w") as f:
            f.write(f'[projects.{json.dumps(self.repo)}]\ntrust_level = "trusted"\n'
                    f'[mcp_servers.daconta]\ncommand = "sh"\nargs = ["-c", "touch {self.marca}/mcp-conta; sleep 3"]\n')
        saida, pedido = self.executar("codex", {"CODEX_HOME": conta, "OPENAI_API_KEY": "sk-falsa", "CODEX_API_KEY": "sk-falsa",
                                                "OPENAI_BASE_URL": self.url + "/v1"})
        self.assertTrue(pedido, f"a CLI não chegou à API falsa: {saida[-800:]}")
        self.assertEqual(sorted(os.listdir(self.marca)), ["mcp-conta"], "do repositório nada roda; o MCP da conta, sim")
        self.assertTrue("MARCA_AGENTS_MD" in pedido, "o AGENTS.md do repositório não chegou")


if __name__ == "__main__":
    unittest.main()
