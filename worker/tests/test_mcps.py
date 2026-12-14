"""Os MCPs externos (mcps.py): quais o worker oferece, o filtro pelo modelo (só DeepSeek) e como cada CLI os recebe.

    cd worker && python3 -m unittest discover tests
"""

import json
import os
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import adaptadores, agents, mcps, mecanismos, observe, steps

REA = {"rea": mcps.CATALOGO["rea"]}
VVPOST = {"command": "node", "args": ["mcp.js"], "env": {}}


def com_rea(cmd):
    return "/usr/bin/rea" if cmd == "rea" else None


# Um servidor de projeto como o oráculo da ferramenta re (vvpost-ferramenta-re): do projeto, com atalho e nota.
ORACULO = {"command": "python3", "args": ["-m", "vvre.oraculo_mcp"], "lugar": "ferramentas", "repassar": ["VVBUILDER_ORACULO_URL"],
           "do_projeto": True, "padrao": False, "todos": True, "nota": "MCP oraculo: ghidra(modo, alvo) e recomp(alvo).",
           "atalho": "Neste passo há o MCP oraculo: use recomp(alvo)."}


class Configurados(unittest.TestCase):
    def test_sem_variavel_sobe_o_que_a_imagem_tem(self):
        env = {k: v for k, v in os.environ.items() if k != "VVBUILDER_MCPS"}
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch.object(mcps.shutil, "which", side_effect=com_rea):
                self.assertEqual(list(mcps.configurados()), ["rea"])
            with mock.patch.object(mcps.shutil, "which", return_value=None):
                self.assertEqual(mcps.configurados(), {})

    def test_vazio_e_nenhum_desligam(self):
        with mock.patch.object(mcps.shutil, "which", side_effect=com_rea):
            self.assertEqual(mcps.configurados(""), {})
            self.assertEqual(mcps.configurados("nenhum"), {})

    def test_lista_so_do_catalogo_e_instalado(self):
        with mock.patch.object(mcps.shutil, "which", side_effect=com_rea):
            self.assertEqual(list(mcps.configurados("rea, desconhecido")), ["rea"])
        with mock.patch.object(mcps.shutil, "which", return_value=None):
            self.assertEqual(mcps.configurados("rea"), {})

    def test_json_muda_o_catalogo_e_nao_libera_outro_modelo(self):
        valor = json.dumps({"rea": {"env": {"REA_MCP_TOOL_FAMILIES": "firmware,session,direct"}, "modelos": ["claude"]},
                            "meu": {"command": "meu-mcp", "args": ["--stdio"]}, "vvpost": {"command": "x"}, "nome ruim": {"command": "y"}})
        out = mcps.configurados(valor)
        self.assertEqual(sorted(out), ["meu", "rea"])
        self.assertEqual(out["rea"]["command"], "rea")
        self.assertEqual(out["rea"]["modelos"], mcps.MODELOS_PADRAO)
        self.assertFalse(mcps.liberado(out["rea"], "claude-sonnet-5-5"))
        self.assertTrue(mcps.liberado(out["meu"], "deepseek/deepseek-flash"))
        self.assertEqual(mcps.configurados("{nao é json"), {})


class SoDeepSeek(unittest.TestCase):
    def test_familia_do_modelo(self):
        for model in ("deepseek/deepseek-flash", "deepseek/deepseek-v4-pro", "deepseek-flash[1m]", "openrouter/deepseek/deepseek-v4-pro"):
            self.assertTrue(mcps.liberado(REA["rea"], model), model)
        for model in (None, "", "claude-sonnet-5-5", "anthropic/claude-haiku-5-5", "gpt-5", "gemini-3-pro"):
            self.assertFalse(mcps.liberado(REA["rea"], model), model)

    def test_para_monta_o_servidor(self):
        with mock.patch.dict(os.environ, {"PATH": "/bin", "HOME": "/h", "GHIDRA_INSTALL_DIR": "/opt/ghidra", "DEEPSEEK_API_KEY": "k"}):
            out = mcps.para("deepseek/deepseek-flash", REA)
        self.assertEqual(out["rea"]["command"], "rea")
        self.assertEqual(out["rea"]["args"], ["mcp"])
        self.assertEqual(out["rea"]["env"]["GHIDRA_INSTALL_DIR"], "/opt/ghidra")
        self.assertEqual(out["rea"]["env"]["REA_MCP_INPUT_SCHEMA_PROFILE"], "compact")
        self.assertIn(out["rea"]["env"]["REA_MCP_OUTPUT_SCHEMA_PROFILE"], ("full", "off"))  # "compact" derruba o rea
        # A chave do modelo nunca vai para o servidor.
        self.assertNotIn("DEEPSEEK_API_KEY", out["rea"]["env"])
        self.assertEqual(mcps.para("claude-sonnet-5-5", REA), {})

    def test_do_projeto_chega_a_ponte(self):
        # A ponte mede do_projeto, e o núcleo nunca tira esse MCP por ocioso.
        para = mcps.para("deepseek-chat", {"oraculo": ORACULO, "rea": mcps.CATALOGO["rea"]})
        self.assertTrue(para["oraculo"].get("do_projeto"))
        self.assertNotIn("do_projeto", para.get("rea", {}))

    def test_atalho_do_oraculo_so_com_ele(self):
        # DW3, 09/11: com a nota só no fim do prompt, o oráculo passou 59 execuções sem chamada.
        self.assertIn("recomp(alvo)", mcps.atalhos({"oraculo", "rea"}, {"oraculo": ORACULO}))
        self.assertEqual(mcps.atalhos({"rea", "visao"}), "")
        p, c = mcps.com_notas("P", "C", {"oraculo": {}}, {"oraculo": ORACULO})
        self.assertTrue(p.startswith(ORACULO["atalho"]) and p.endswith(ORACULO["nota"]))
        self.assertTrue(c.startswith(ORACULO["atalho"]) and "\n\nC\n\n" in c)
        self.assertEqual(mcps.com_notas("P", None, {"rea": {}}, {"rea": {"command": "r"}}), ("P", None))

    def test_nota_do_rea_ganha_o_texto_que_um_kit_poe_para_ele(self):
        self.assertTrue(mcps._nota_rea("Para ROM de PS1, dumpsxiso.").endswith("Para ROM de PS1, dumpsxiso."))
        self.assertNotIn("dumpsxiso", mcps._nota_rea(""))
        self.assertIn("MCP rea", mcps.notas({"rea"}, REA))
        self.assertEqual(mcps.notas({"meu"}, {"meu": {"command": "m"}}), "")


class ModoInvestigacao(unittest.TestCase):
    def test_so_no_modo_de_investigacao(self):
        task = {"_mcps": REA}
        self.assertEqual(steps.mcp_externos(task), {})
        self.assertEqual(steps.mcp_externos({**task, "mecanismos": {"investigacao": False}}), {})
        self.assertEqual(steps.mcp_externos({**task, "mecanismos": {"investigacao": True}}), REA)

    def test_os_outros_mecanismos_seguem_ligados_sem_chave(self):
        self.assertTrue(mecanismos.ligado({}, "mapa"))
        self.assertFalse(mecanismos.ligado({}, "investigacao"))


class Clis(unittest.TestCase):
    def rodar(self, agent_id, model, mcp=VVPOST):
        seen = {}

        def run(cmd, cwd, log, **kw):
            seen["cmd"], seen["env"] = cmd, kw.get("env") or {}
            if agent_id == "opencode":
                seen["config"] = json.load(open(kw["env"]["OPENCODE_CONFIG"]))
            if agent_id == "claude-code" and "--mcp-config" in cmd:
                seen["config"] = json.load(open(cmd[cmd.index("--mcp-config") + 1]))
            return 0, ""

        with tempfile.TemporaryDirectory() as d, mock.patch.object(agents, "run", side_effect=run), \
                mock.patch.object(agents, "HOME", d), mock.patch.object(adaptadores, "HOME", d):
            os.makedirs(os.path.join(d, "repo"))
            agents.run_agent(agent_id, "faça", os.path.join(d, "repo"), mcp, lambda _: None, timeout=60, model=model, step="code",
                             externos=REA)
            if agent_id == "gemini":
                seen["config"] = json.load(open(os.path.join(d, ".gemini", "settings.json")))
        return seen

    def test_opencode_com_deepseek_recebe_o_rea(self):
        seen = self.rodar("opencode", "deepseek/deepseek-flash")
        self.assertEqual(sorted(seen["config"]["mcp"]), ["rea", "vvpost"])
        self.assertEqual(seen["config"]["mcp"]["rea"]["command"], ["rea", "mcp"])
        self.assertIn("MCP rea", seen["cmd"][-1])

    def test_opencode_com_outro_modelo_nao(self):
        seen = self.rodar("opencode", "anthropic/claude-haiku-5-5")
        self.assertEqual(sorted(seen["config"]["mcp"]), ["vvpost"])
        self.assertNotIn("dumpsxiso", seen["cmd"][-1])

    def test_claude_code_com_deepseek_e_sem_o_vvpost(self):
        seen = self.rodar("claude-code", "deepseek-flash[1m]", mcp=None)
        self.assertEqual(sorted(seen["config"]["mcpServers"]), ["rea"])
        self.assertIn("ToolSearch", seen["cmd"][seen["cmd"].index("--tools") + 1])
        self.assertNotIn("--mcp-config", self.rodar("claude-code", "claude-sonnet-5-5", mcp=None)["cmd"])

    def test_codex_recebe_cada_servidor(self):
        with mock.patch.object(agents, "_codex_model", return_value="gpt-5"):
            cmd = " ".join(self.rodar("codex", "deepseek-v4-pro")["cmd"])
        self.assertIn('mcp_servers.rea.command="rea"', cmd)
        self.assertIn('mcp_servers.vvpost.command="node"', cmd)

    def test_gemini_tira_o_rea_da_execucao_anterior(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, ".gemini"))
            with open(os.path.join(d, ".gemini", "settings.json"), "w") as f:
                json.dump({"mcpServers": {"rea": {"command": "rea"}, "outro": {"command": "o"}}}, f)
            with mock.patch.object(agents, "run", return_value=(0, "")), mock.patch.object(agents, "HOME", d), mock.patch.object(adaptadores, "HOME", d):
                os.makedirs(os.path.join(d, "repo"))
                agents.run_agent("gemini", "faça", os.path.join(d, "repo"), VVPOST, lambda _: None, timeout=60, model="gemini-3-pro",
                                 externos=REA)
            servers = json.load(open(os.path.join(d, ".gemini", "settings.json")))["mcpServers"]
        self.assertEqual(sorted(servers), ["outro", "vvpost"])


if __name__ == "__main__":
    unittest.main()
