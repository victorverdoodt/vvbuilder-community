"""O prompt de sistema do agente da esteira (task["sistema"], esteira.yaml prompt_sistema) em cada CLI: Claude Code pelo
--system-prompt-file ou --append-system-prompt-file, Codex pelo model_instructions_file ou developer_instructions,
Gemini pelo GEMINI_SYSTEM_MD, OpenCode pelo prompt do agente build ou mais um arquivo de instruções; sem jeito nativo
(o anexar do Gemini, o ACP), no começo do pedido. Sem banco:

    cd worker && python3 -m unittest tests.test_prompt_sistema
"""

import json
import os
import unittest
from unittest import mock

from tests.test_config_do_cliente import rodar
from vvbuilder_worker import adaptadores, agents, observe, steps

TEXTO = "Você é o agente de código da Acme."


def com_sistema(agent_id, modo):
    """O que o adaptador montou com o prompt de sistema, e o conteúdo de cada arquivo .md que ele passou."""
    lidos: dict = {}
    original = adaptadores.sistema_arquivo

    def arquivo(c, cli):
        path = original(c, cli)
        with open(path, encoding="utf-8") as f:
            lidos[path] = f.read()
        return path

    token = agents.SISTEMA.set({"modo": modo, "texto": TEXTO})
    try:
        with mock.patch.object(adaptadores, "sistema_arquivo", side_effect=arquivo):
            seen = rodar(agent_id)
    finally:
        agents.SISTEMA.reset(token)
    seen["lidos"] = lidos
    return seen


class PromptSistema(unittest.TestCase):
    def setUp(self):
        # Um teste anterior da suíte (o do laço do worker) deixa o observador do passo ligado nesta thread, e o registro
        # da execução esperaria pelo orquestrador que não existe aqui.
        observe.use_observer(None)

    def test_claude_code_substitui_ou_anexa_pelo_arquivo(self):
        for modo, flag in (("substituir", "--system-prompt-file"), ("anexar", "--append-system-prompt-file")):
            seen = com_sistema("claude-code", modo)
            path = seen["cmd"][seen["cmd"].index(flag) + 1]
            self.assertEqual(seen["lidos"][path].strip(), TEXTO)
            self.assertFalse(os.path.abspath(path).startswith(os.path.abspath(seen["repo"]) + os.sep), "fora do repositório")
            self.assertEqual(seen["cmd"][seen["cmd"].index("-p") + 1], "faça")

    def test_codex_substitui_pelo_model_instructions_file_e_anexa_pelo_developer_instructions(self):
        cmd = com_sistema("codex", "substituir")["cmd"]
        arg = next(a for a in cmd if a.startswith("model_instructions_file="))
        self.assertTrue(json.loads(arg.split("=", 1)[1]).endswith("sistema.codex.md"))
        cmd = com_sistema("codex", "anexar")["cmd"]
        self.assertIn(f"developer_instructions={json.dumps(TEXTO)}", cmd)
        self.assertFalse(any(a.startswith("model_instructions_file=") for a in cmd))

    def test_gemini_substitui_pela_variavel_e_anexa_no_pedido(self):
        seen = com_sistema("gemini", "substituir")
        self.assertEqual(seen["lidos"][seen["env"]["GEMINI_SYSTEM_MD"]].strip(), TEXTO)
        self.assertEqual(seen["cmd"][seen["cmd"].index("-p") + 1], "faça")
        seen = com_sistema("gemini", "anexar")
        self.assertNotIn("GEMINI_SYSTEM_MD", seen["env"])
        self.assertEqual(seen["cmd"][seen["cmd"].index("-p") + 1], f"{TEXTO}\n\n---\n\nfaça")

    def test_opencode_substitui_o_prompt_do_build_e_anexa_um_arquivo_de_instrucoes(self):
        config = com_sistema("opencode", "substituir")["config"]
        self.assertEqual(config["agent"], {"build": {"prompt": TEXTO}})
        seen = com_sistema("opencode", "anexar")
        self.assertNotIn("agent", seen["config"])
        self.assertTrue(seen["config"]["instructions"][-1].endswith("sistema.opencode.md"))

    def test_sem_jeito_nativo_o_texto_abre_o_pedido_e_o_log_diz(self):
        logs = []
        c = adaptadores.Contexto("acp-copilot", "copilot", "faça", "/tmp/x/repo", logs.append, 60, None, None, {}, None, "code", None, None, {},
                                 None, lambda: None, [0], 80, None, {"modo": "substituir", "texto": TEXTO})
        self.assertEqual(adaptadores.sistema_no_pedido(c, "acp-copilot"), f"{TEXTO}\n\n---\n\nfaça")
        self.assertIn("começo do pedido", logs[0])

    def test_sem_sistema_nada_muda(self):
        cmd = rodar("claude-code")["cmd"]
        # O --exclude-dynamic-system-prompt-sections (W5) vai sempre; trocar ou anexar o prompt, não.
        self.assertFalse(any(a in ("--system-prompt-file", "--append-system-prompt-file", "--system-prompt") for a in cmd))
        self.assertFalse(any(a.startswith(("model_instructions_file", "developer_instructions")) for a in rodar("codex")["cmd"]))
        self.assertNotIn("GEMINI_SYSTEM_MD", rodar("gemini")["env"])

    def test_dispatch_poe_o_sistema_do_passo_e_tira_no_fim(self):
        vistos = []
        with mock.patch.object(steps, "step_plan", side_effect=lambda t, log: vistos.append(agents.SISTEMA.get()) or {}):
            steps.dispatch({"step": "plan", "sistema": {"modo": "anexar", "texto": " T "}}, print, lambda *a: None)
            steps.dispatch({"step": "plan", "sistema": {"modo": "outro", "texto": "T"}}, print, lambda *a: None)
            steps.dispatch({"step": "plan"}, print, lambda *a: None)
        self.assertEqual(vistos, [{"modo": "anexar", "texto": "T"}, None, None])
        self.assertIsNone(agents.SISTEMA.get())


if __name__ == "__main__":
    unittest.main()
