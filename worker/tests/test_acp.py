"""O adaptador ACP genérico (acp.py e acp_cliente.py) contra uma CLI ACP de mentira (fixtures/acp_falso.py): a CLI
configurada em $WORKER_DATA/acp.json entra na lista de agentes, o passo roda pelo run_agent como as outras, a permissão é
aprovada, fs/* é recusado, e o texto, a ferramenta, o modelo e os tokens chegam ao registro.

    cd worker && python3 -m unittest discover tests
"""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import acp, agents, observe

FALSO = os.path.join(os.path.dirname(__file__), "fixtures", "acp_falso.py")


class Adaptador(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.log = os.path.join(self.dir.name, "pedidos.jsonl")
        with open(os.path.join(self.dir.name, "acp.json"), "w") as f:
            json.dump({"falso": {"rotulo": "Falso", "comando": [sys.executable, FALSO], "chaves": ["FALSO_KEY"]},
                       "ruim": {"comando": "não é lista"}}, f)
        self.env = mock.patch.dict(os.environ, {"WORKER_DATA": self.dir.name, "ACP_FALSO_LOG": self.log})
        self.env.start()
        self.repo = os.path.join(self.dir.name, "repo")
        os.makedirs(self.repo)

    def tearDown(self):
        self.env.stop()
        self.dir.cleanup()

    def pedidos(self):
        with open(self.log) as f:
            return [json.loads(l) for l in f]

    def test_a_configuracao_vira_agente(self):
        ags = acp.agentes(agents.Agent)
        self.assertEqual(list(ags), ["acp-falso"])
        cap = ags["acp-falso"].capability()
        self.assertEqual((cap["label"], cap["installed"]), ("Falso", True))

    def test_o_passo_roda_pelo_run_agent(self):
        mcp = {"command": "vvpost", "args": ["mcp"], "env": {"A": "1"}}
        with mock.patch.dict(agents.AGENTS, acp.agentes(agents.Agent)), mock.patch.object(observe, "report") as reportar:
            code, out = agents.run_agent("acp-falso", "faça", self.repo, mcp, lambda _: None, timeout=60, model="b")
        self.assertEqual((code, out), (0, "Pronto: tudo certo."))
        por_metodo = {p.get("method"): p for p in self.pedidos() if p.get("method")}
        self.assertEqual(por_metodo["session/new"]["params"]["mcpServers"],
                         [{"name": "vvpost", "command": "vvpost", "args": ["mcp"], "env": [{"name": "A", "value": "1"}]}])
        self.assertEqual(por_metodo["session/set_model"]["params"]["modelId"], "b")
        respostas = {p["id"]: p for p in self.pedidos() if "method" not in p}
        self.assertEqual(respostas[99]["result"]["outcome"]["optionId"], "sim")
        self.assertEqual(respostas[98]["error"]["code"], -32601)
        registro = reportar.call_args[0][0]
        self.assertEqual(registro["usage"]["input"], 100)
        self.assertEqual(registro["usage"]["cache_read"], 50)
        self.assertEqual(registro["session"], "s1")
        usou = [e for e in registro["events"] if e["kind"] == "tool_use"]
        self.assertEqual([e["name"] for e in usou], ["Ler a.py"])

    def test_recusa_sai_com_erro(self):
        with mock.patch.dict(agents.AGENTS, acp.agentes(agents.Agent)), mock.patch.object(observe, "report"):
            code, _ = agents.run_agent("acp-falso", "recuse", self.repo, None, lambda _: None, timeout=60)
        self.assertEqual(code, 1)


class Leitura(unittest.TestCase):
    def test_pedacos_de_texto_viram_uma_mensagem(self):
        s = acp.AcpStream("m")
        for ev in ({"acp": "sessao", "id": "x"}, {"acp": "texto", "texto": "a"}, {"acp": "texto", "texto": "b"},
                   {"acp": "ferramenta", "id": "1", "nome": "Editar"}, {"acp": "texto", "texto": "c"}, {"acp": "fim", "motivo": "max_turn_requests"}):
            s.feed(json.dumps(ev))
        self.assertEqual(s.messages, ["ab", "c"])
        self.assertEqual((s.tool_calls, s.outcome), (1, "max_turn_requests"))
        self.assertEqual(s.feed("texto solto"), ["texto solto"])


if __name__ == "__main__":
    unittest.main()
