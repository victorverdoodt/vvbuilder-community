"""As ferramentas de cada passo (ferramentas.py), as chaves dos mecanismos (mecanismos.py) e o uso por ferramenta que o
leitor do Claude Code grava (observe.py).

    cd worker && python3 -m unittest discover tests
"""

import json
import os
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import agents, ferramentas, mapa, mecanismos, observe, steps


class Papel(unittest.TestCase):
    def test_claude_por_papel(self):
        self.assertEqual(ferramentas.claude_tools("plan", mcp=True), "Bash,Read,Glob,Grep,ToolSearch")
        self.assertEqual(ferramentas.claude_tools("fix", mcp=False), "Bash,Read,Glob,Grep,Edit,Write")
        self.assertIsNone(ferramentas.claude_tools("gates", mcp=True))
        self.assertIsNone(ferramentas.claude_tools(None, mcp=True))

    def test_mcp_e_opencode(self):
        self.assertEqual((ferramentas.mcp_perfil("plan"), ferramentas.mcp_perfil("code")), ("leitura", "contrato"))
        self.assertFalse(ferramentas.opencode_tools("plan")["edit"])
        self.assertNotIn("edit", ferramentas.opencode_tools("code"))
        self.assertEqual(ferramentas.opencode_tools(None), {})

    def test_mecanismo_sem_chave_fica_ligado(self):
        self.assertTrue(mecanismos.ligado({}, "mapa"))
        self.assertFalse(mecanismos.ligado({"mecanismos": {"mapa": False}}, "mapa"))
        self.assertIsNone(steps.tools_step({"step": "code", "mecanismos": {"ferramentas": False}}))
        self.assertEqual(steps.tools_step({"step": "code"}), "code")


class LinhaDeComando(unittest.TestCase):
    def cmd(self, step, mcp=None):
        seen = {}

        def run(cmd, cwd, log, **kw):
            seen["cmd"] = cmd
            return 0, ""

        with tempfile.TemporaryDirectory() as d, mock.patch.object(agents, "run", side_effect=run):
            os.makedirs(os.path.join(d, "repo"))
            agents._run_cli("claude-code", "p", os.path.join(d, "repo"), mcp, lambda _: None, 60, None, observe.ClaudeStream(), {}, None, step)
        return seen["cmd"]

    def test_claude_recebe_as_ferramentas_do_papel(self):
        cmd = self.cmd("code", {"command": "node", "args": []})
        self.assertEqual(cmd[cmd.index("--tools") + 1], "Bash,Read,Glob,Grep,Edit,Write,ToolSearch")

    def test_sem_passo_carrega_todas(self):
        self.assertNotIn("--tools", self.cmd(None))


class Mcp(unittest.TestCase):
    def test_perfil_so_com_mcp_que_conhece_o_tools(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "vvpost"))
            task = {"step": "plan", "job": {"id": 1, "repo": "r"}}
            with mock.patch.object(steps, "project_of", return_value={"key": "p"}), mock.patch.object(steps, "tenant", return_value=None):
                with mock.patch.object(steps, "mcp_has_tools", return_value=True):
                    self.assertEqual(steps.mcp_server(task, d, lambda _: None)["args"][-2:], ["--tools", "leitura"])
                    off = steps.mcp_server({**task, "mecanismos": {"ferramentas": False}}, d, lambda _: None)
                    self.assertNotIn("--tools", off["args"])
                with mock.patch.object(steps, "mcp_has_tools", return_value=False):
                    self.assertNotIn("--tools", steps.mcp_server(task, d, lambda _: None)["args"])

    def test_enxuto_so_ligado_e_com_mcp_que_conhece(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "vvpost"))
            mcp = os.path.join(d, "mcp.js")
            task = {"step": "plan", "job": {"id": 1, "repo": "r"}, "mecanismos": {"mcp_enxuto": True}}
            with mock.patch.object(steps, "project_of", return_value={"key": "p"}), mock.patch.object(steps, "tenant", return_value=None), \
                    mock.patch.object(steps, "MCP", mcp), mock.patch.dict(steps._mcp_tools, clear=True):
                with open(mcp, "w") as f:
                    f.write("  --tools <lista>  ...\n  --enxuto             O tools/list traz só a primeira frase")
                self.assertEqual(steps.mcp_server(task, d, lambda _: None)["args"][-1], "--enxuto")
                self.assertNotIn("--enxuto", steps.mcp_server({**task, "mecanismos": {}}, d, lambda _: None)["args"])
                steps._mcp_tools.clear()
                with open(mcp, "w") as f:
                    f.write("  --tools <lista>  ...")
                self.assertNotIn("--enxuto", steps.mcp_server(task, d, lambda _: None)["args"])


    def test_papel_de_worker_so_com_mcp_que_conhece_o_profile(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "vvpost"))
            mcp = os.path.join(d, "mcp.js")
            task = {"step": "code", "job": {"id": 1, "repo": "r"}}
            with mock.patch.object(steps, "project_of", return_value={"key": "p"}), mock.patch.object(steps, "tenant", return_value=None), \
                    mock.patch.object(steps, "MCP", mcp), mock.patch.dict(steps._mcp_tools, clear=True):
                with open(mcp, "w") as f:
                    f.write("  --profile <papel>     O perfil do agente, pelo papel")
                args = steps.mcp_server(task, d, lambda _: None)["args"]
                self.assertEqual(args[args.index("--profile") + 1], "worker")
                steps._mcp_tools.clear()
                with open(mcp, "w") as f:
                    f.write("  --tools <lista>  ...")
                self.assertNotIn("--profile", steps.mcp_server(task, d, lambda _: None)["args"])


class FerramentasDoSpec(unittest.TestCase):
    """Teste do projeto do zero (09/12): o passo spec e o Coder rodam como code e não tinham backend_contract, vvpost_cli,
    save_docs_project nem create_project; nem o segredo do ambiente do job para os cenários."""

    def test_escrita_leva_o_contrato_em_lote_o_cli_e_o_documento(self):
        tools = ferramentas.mcp_tools("code", lambda n: True)
        self.assertEqual(tools, "contrato,backend_contract,vvpost_cli,save_docs_project,create_project")
        self.assertEqual(ferramentas.mcp_tools("plan", lambda n: True), "leitura")
        self.assertIsNone(ferramentas.mcp_tools(None, lambda n: True))

    def test_so_o_que_o_mcp_da_imagem_conhece(self):
        self.assertEqual(ferramentas.mcp_tools("fix", lambda n: n == "vvpost_cli"), "contrato,vvpost_cli")

    def test_mcp_server_passa_as_extras(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "vvpost"))
            mcp = os.path.join(d, "mcp.js")
            # Como o build do VVPost: a opção no mcp.js e a lista das ferramentas num chunk ao lado.
            with open(mcp, "w") as f:
                f.write("  --tools <lista>  ...  import('./chunks/server-x.js')")
            os.makedirs(os.path.join(d, "chunks"))
            with open(os.path.join(d, "chunks", "server-x.js"), "w") as f:
                f.write("['backend_contract', 'x'], ['vvpost_cli', 'y'], [\"save_docs_project\", 'z'], ['create_project', 'w']")
            task = {"step": "code", "job": {"id": 1, "repo": "r"}}
            with mock.patch.object(steps, "project_of", return_value={"key": "p"}), mock.patch.object(steps, "tenant", return_value=None), \
                    mock.patch.object(steps, "MCP", mcp), mock.patch.dict(steps._mcp_tools, clear=True):
                args = steps.mcp_server(task, d, lambda _: None)["args"]
        self.assertEqual(args[args.index("--tools") + 1], "contrato,backend_contract,vvpost_cli,save_docs_project,create_project")

    def test_segredo_do_job_vai_ao_mcp_so_sem_vvbuilder_json(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "vvpost"))
            task = {"step": "code", "job": {"id": 1, "repo": "r"}}
            with mock.patch.dict(os.environ, {"DEMO_API_TOKEN": "tok-demo"}), mock.patch.object(steps, "project_of", return_value={"key": "p"}), \
                    mock.patch.object(steps, "tenant", return_value=None):
                env = steps.mcp_server(task, d, lambda _: None)["env"]
                self.assertEqual((env["VVPOST_SECRET_API_TOKEN"], env["API_TOKEN"]), ("tok-demo", "tok-demo"))
                with open(os.path.join(d, "vvbuilder.json"), "w") as f:
                    f.write("{}")
                env = steps.mcp_server(task, d, lambda _: None)["env"]
            self.assertNotIn("VVPOST_SECRET_API_TOKEN", env)
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.dict(os.environ, {"DEMO_API_TOKEN": ""}):
                self.assertEqual(steps.segredos_do_job(d), {})


class Mapa(unittest.TestCase):
    def test_desligado_tira_a_marca(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(mapa.with_map("antes\n\n{{mapa}}\n\ndepois", d, ligado=False), "antes\ndepois")


class Uso(unittest.TestCase):
    def test_claude_grava_as_carregadas_e_as_chamadas(self):
        s = observe.ClaudeStream()
        for e in [{"type": "system", "subtype": "init", "model": "m", "session_id": "s", "tools": ["Bash", "Read", "Edit"]},
                  {"type": "assistant", "message": {"id": "1", "content": [{"type": "tool_use", "id": "a", "name": "Bash", "input": {"command": "ls"}},
                                                                           {"type": "tool_use", "id": "b", "name": "Bash", "input": {"command": "pwd"}},
                                                                           {"type": "tool_use", "id": "c", "name": "Read", "input": {"file_path": "x"}}]}},
                  {"type": "result", "subtype": "success", "num_turns": 1}]:
            s.feed(json.dumps(e) + "\n")
        self.assertEqual(s.summary()["tools"], {"loaded": ["Bash", "Read", "Edit"], "used": {"Bash": 2, "Read": 1}})


if __name__ == "__main__":
    unittest.main()
