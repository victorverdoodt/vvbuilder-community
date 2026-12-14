"""A CLI do agente roda só com a configuração que o worker passa (adaptadores.py): o .mcp.json, os ganchos, os plugins e
as configurações do repositório do cliente não entram; as instruções dele (CLAUDE.md, AGENTS.md) continuam.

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

from vvbuilder_worker import adaptadores, agents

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
    def test_claude_code_sem_fonte_de_configuracao_e_so_o_mcp_do_worker(self):
        seen = rodar("claude-code")
        cmd = seen["cmd"]
        self.assertEqual(cmd[cmd.index("--setting-sources") + 1], "")
        self.assertIn("--strict-mcp-config", cmd)
        self.assertIn("--mcp-config", cmd)
        # O CLAUDE.md do repositório volta pela pasta adicional, com a variável que lê o CLAUDE.md dela.
        self.assertEqual(cmd[cmd.index("--add-dir") + 1], os.path.abspath(seen["repo"]))
        self.assertEqual(seen["env"].get("CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD"), "1")

    def test_claude_code_sem_mcp_continua_estrito(self):
        cmd = rodar("claude-code", mcp=None)["cmd"]
        self.assertIn("--strict-mcp-config", cmd)
        self.assertNotIn("--mcp-config", cmd)

    def test_codex_sem_config_da_conta_nem_ganchos(self):
        cmd = rodar("codex")["cmd"]
        for flag in ("--ignore-user-config", "--ignore-rules"):
            self.assertIn(flag, cmd)
        self.assertEqual(cmd[cmd.index("--disable") + 1], "hooks")
        self.assertIn('mcp_servers.vvpost.command="node"', " ".join(cmd))

    def test_gemini_confianca_vazia_ganchos_desligados_e_so_os_servidores_do_worker(self):
        seen = rodar("gemini")
        self.assertEqual(json.loads(seen["confianca"]), {})
        self.assertNotIn(seen["repo"], seen["env"]["GEMINI_CLI_TRUSTED_FOLDERS_PATH"])
        self.assertFalse(seen["settings"]["hooksConfig"]["enabled"])
        cmd = seen["cmd"]
        self.assertEqual(cmd[cmd.index("--allowed-mcp-server-names") + 1:][:1], ["vvpost"])

    def test_gemini_sem_servidores_nao_passa_lista_vazia(self):
        self.assertNotIn("--allowed-mcp-server-names", rodar("gemini", mcp=None)["cmd"])

    def test_opencode_sem_config_do_projeto_com_as_instrucoes(self):
        seen = rodar("opencode", {"AGENTS.md": "regras", "CLAUDE.md": "outras", "opencode.json": "{}"})
        self.assertEqual(seen["env"].get("OPENCODE_DISABLE_PROJECT_CONFIG"), "1")
        self.assertEqual(seen["config"]["instructions"], [os.path.join(os.path.abspath(seen["repo"]), "AGENTS.md")])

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
        saida, pedido = self.executar("claude-code", {"ANTHROPIC_API_KEY": "sk-falsa", "ANTHROPIC_BASE_URL": self.url,
                                                      "CLAUDE_CONFIG_DIR": conta})
        self.assertTrue(pedido, f"a CLI não chegou à API falsa: {saida[-800:]}")
        self.assertEqual(sorted(os.listdir(self.marca)), [], "rodou MCP ou gancho do repositório ou da conta")
        self.assertIn("MARCA_CLAUDE_MD", pedido)
        self.assertIn("MARCA_IMPORT", pedido)
        self.assertNotIn("mcp__cliente", pedido)

    @unittest.skipUnless(shutil.which("codex"), "sem o Codex instalado")
    def test_codex(self):
        conta = os.path.join(self.dir, "conta-codex")
        os.makedirs(conta)
        saida, pedido = self.executar("codex", {"CODEX_HOME": conta, "OPENAI_API_KEY": "sk-falsa", "CODEX_API_KEY": "sk-falsa",
                                                "OPENAI_BASE_URL": self.url + "/v1"})
        self.assertTrue(pedido, f"a CLI não chegou à API falsa: {saida[-800:]}")
        self.assertEqual(sorted(os.listdir(self.marca)), [], "rodou MCP ou gancho do repositório")
        self.assertIn("MARCA_AGENTS_MD", pedido)


if __name__ == "__main__":
    unittest.main()
