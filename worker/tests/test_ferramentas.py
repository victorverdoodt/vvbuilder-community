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
