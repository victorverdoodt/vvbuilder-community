"""As regras de ferramentas do passo (esteira.yaml, desenvolver.ferramentas) no --tools do MCP do VVPost
(ferramentas.mcp_tools_regra, steps.mcp_server), o MCP do VVPost no Revisor pelo relay, e o resultado do entregar do
relay como o JSON do passo (passo_codigo.last_json).

    cd worker && python3 -m unittest tests.test_ferramentas_regras
"""

import json
import os
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import ferramentas, steps

CONHECE = {"get_source", "execute_flow", "backend_contract", "vvpost_cli", "save_docs_project", "create_project"}


def conhece(n):
    return n in CONHECE


class Regra(unittest.TestCase):
    def test_permitir_e_bloquear_com_menos(self):
        regra = {"permitir": ["*"], "bloquear": ["install_plugins", "plugin:vvpost-prototipos/*"]}
        self.assertEqual(ferramentas.mcp_tools_regra("code", conhece, regra), "*,-install_plugins,-plugin:vvpost-prototipos/*")

    def test_sem_permitir_vale_o_perfil_com_os_extras(self):
        regra = {"permitir": None, "bloquear": ["install_plugins", "app_settings"]}
        self.assertEqual(ferramentas.mcp_tools_regra("code", conhece, regra),
                         "contrato,backend_contract,vvpost_cli,save_docs_project,create_project,-install_plugins,-app_settings")
        self.assertEqual(ferramentas.mcp_tools_regra("plan", conhece, regra), "leitura,-install_plugins,-app_settings")
        # Sem papel (conversa) ou com o mecanismo desligado: tudo, menos o bloqueado.
        self.assertEqual(ferramentas.mcp_tools_regra("conversa", conhece, regra), "*,-install_plugins,-app_settings")
        self.assertEqual(ferramentas.mcp_tools_regra("code", conhece, regra, False), "*,-install_plugins,-app_settings")

    def test_relay_nao_vai_ao_vvpost(self):
        regra = {"permitir": ["leitura", "relay:ler", "vvbuilder_pipeline_*"], "bloquear": ["relay:escrever", "get_brand"]}
        self.assertEqual(ferramentas.mcp_tools_regra("plan", conhece, regra), "leitura,vvbuilder_pipeline_*,-get_brand")
        # permitir só com relay: as ferramentas ficam na tabela.
        self.assertEqual(ferramentas.mcp_tools_regra("plan", conhece, {"permitir": ["relay:ler"], "bloquear": []}), "leitura")

    def test_nome_exato_desconhecido_sai_e_permitir_vazio_vira_nada(self):
        regra = {"permitir": ["get_source", "vvbuilder_pipeline_status"], "bloquear": []}
        self.assertEqual(ferramentas.mcp_tools_regra("plan", conhece, regra), "get_source")
        self.assertEqual(ferramentas.mcp_tools_regra("plan", conhece, {"permitir": ["nao_existe"], "bloquear": []}), "-*")


class NoMcp(unittest.TestCase):
    def mcp(self, task, texto):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "vvpost"))
            mcp = os.path.join(d, "mcp.js")
            with open(mcp, "w") as f:
                f.write(texto + " 'get_source' 'execute_flow' 'backend_contract'")
            with mock.patch.object(steps, "project_of", return_value={"key": "p"}), mock.patch.object(steps, "tenant", return_value=None), \
                    mock.patch.object(steps, "MCP", mcp), mock.patch.dict(steps._mcp_tools, clear=True):
                args = steps.mcp_server(task, d, lambda _: None)["args"]
        return args[args.index("--tools") + 1] if "--tools" in args else None

    def test_com_curingas_a_regra_manda(self):
        task = {"step": "critique", "job": {"id": 1, "repo": "r"},
                "ferramentas": {"permitir": ["leitura", "execute_flow"], "bloquear": ["install_plugins"]}}
        ajuda = "  --tools <lista>       Anuncia só estas ferramentas, com curingas e negação"
        self.assertEqual(self.mcp(task, ajuda), "leitura,execute_flow,-install_plugins")

    def test_sem_curingas_fica_o_de_hoje(self):
        task = {"step": "plan", "job": {"id": 1, "repo": "r"}, "ferramentas": {"permitir": ["*"], "bloquear": ["install_plugins"]}}
        self.assertEqual(self.mcp(task, "  --tools <lista>  perfis e nomes"), "leitura")
        self.assertEqual(self.mcp({**task, "ferramentas": None}, "  --tools <lista>  com curingas"), "leitura")


class RevisorPeloRelay(unittest.TestCase):
    def revisar(self, agente):
        vistos = {}

        def run_agent(agent, prompt, repo, mcp, log, **kw):
            vistos["mcp"] = mcp
            return 0, 'ok {"veredito": "aprovar", "resumo": "", "achados": []}'

        task = {"step": "critique", "job": {"id": 1, "repo": "r", "agent": agente}}
        with mock.patch.object(steps, "run_agent", side_effect=run_agent), mock.patch.object(steps, "git", return_value=""), \
                mock.patch.object(steps, "mcp_server", return_value={"command": "node", "args": ["--tools", "leitura"]}) as server, \
                mock.patch.object(steps, "mcp_externos", return_value={}):
            steps._revisar(agente, {}, task, "Revise.", "/tmp/repo", lambda _: None, 60)
        return vistos["mcp"], server

    def test_o_relay_recebe_o_mcp_do_vvpost(self):
        mcp, server = self.revisar("acp-relay")
        self.assertEqual(mcp["args"], ["--tools", "leitura"])
        self.assertEqual(server.call_args.args[0]["step"], "critique")

    def test_as_outras_clis_seguem_sem(self):
        mcp, server = self.revisar("claude-code")
        self.assertIsNone(mcp)
        server.assert_not_called()


class ResultadoDoRelay(unittest.TestCase):
    def test_o_resultado_vale_no_lugar_do_json_do_resumo(self):
        resultado = {"veredito": "mudar", "resumo": "falta teste", "achados": [{"arquivo": "a.py", "linha": 3, "texto": "x"}]}
        texto = 'Revisei. No resumo citei {"veredito": "aprovar"} por engano.\n\n[resultado do relay]\n' + json.dumps(resultado)
        self.assertEqual(steps.last_json(texto, "veredito"), resultado)

    def test_sem_a_marca_o_de_hoje(self):
        self.assertEqual(steps.last_json('fim {"bug": false}', "bug"), {"bug": False})
        # A marca sem um objeto depois dela: procura no texto como antes.
        self.assertEqual(steps.last_json('{"bug": true} [resultado do relay] nada', "bug"), {"bug": True})


if __name__ == "__main__":
    unittest.main()
