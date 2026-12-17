"""O kit cli-chatgpt-relay: o relay ACP fala com o cliente ACP do worker (acp_cliente.py) e com um hub de mentira.

O hub entrega as ações como o ChatGPT pediria (listar, ler, trocar, rodar, ler fora do repositório, entregar); o teste
confere o que chega ao hub, o arquivo mudado no repositório e os eventos que o worker lê (acp.AcpStream). O manifesto do
kit entra na lista de CLIs com o adaptador acp.

    cd worker && python3 -m unittest discover tests
"""

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from vvbuilder_worker import acp, clis

RAIZ = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", ".."))
RELAY = os.path.join(RAIZ, "kits", "cli-chatgpt-relay", "chatgpt_relay.py")
CLIENTE = os.path.join(RAIZ, "worker", "vvbuilder_worker", "acp_cliente.py")


MCP_FALSO = r'''
import json, os, sys
for linha in sys.stdin:
    m = json.loads(linha)
    if "id" not in m:
        continue
    if m["method"] == "initialize":
        r = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "falso", "version": "1"}}
    elif m["method"] == "tools/list":
        r = {"tools": [{"name": "eco", "description": "repete o texto",
                        "inputSchema": {"type": "object", "properties": {"texto": {"type": "string"}}}}]}
    else:
        r = {"content": [{"type": "text", "text": os.environ["ECO_PREFIXO"] + m["params"]["arguments"]["texto"]}]}
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
'''


# Um servidor que pergunta ao cliente antes de responder (roots/list e elicitation) e que trava na ferramenta "trava".
MCP_PERGUNTA = r'''
import json, sys
def manda(m):
    print(json.dumps(m), flush=True)
def espera(i):
    for linha in sys.stdin:
        m = json.loads(linha)
        if m.get("id") == i and "method" not in m:
            return m
for linha in sys.stdin:
    m = json.loads(linha)
    if "id" not in m or "method" not in m:
        continue
    if m["method"] == "initialize":
        r = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "pergunta", "version": "1"}}
    elif m["method"] == "tools/list":
        r = {"tools": [{"name": "consultar", "inputSchema": {"type": "object"}}, {"name": "trava", "inputSchema": {"type": "object"}}]}
    elif m["params"]["name"] == "trava":
        print("vou travar", file=sys.stderr, flush=True)
        continue
    else:
        manda({"jsonrpc": "2.0", "method": "notifications/message", "params": {"level": "info", "data": "x"}})
        manda({"jsonrpc": "2.0", "id": "r1", "method": "roots/list"})
        raizes = espera("r1")["result"]["roots"]
        manda({"jsonrpc": "2.0", "id": "e1", "method": "elicitation/create", "params": {"message": "confirma?"}})
        recusa = espera("e1")["error"]["message"]
        r = {"content": [{"type": "text", "text": f"{len(raizes)} raiz; {recusa}"}]}
    manda({"jsonrpc": "2.0", "id": m["id"], "result": r})
'''


class HubFalso:
    def __init__(self, acoes, esquece=0):
        self.acoes, self.publicadas, self.resultados, self.esquece = list(acoes), [], [], esquece
        hub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, codigo, corpo=None):
                dados = json.dumps(corpo).encode() if corpo is not None else b""
                self.send_response(codigo)
                self.send_header("Content-Length", str(len(dados)))
                self.end_headers()
                self.wfile.write(dados)

            def _corpo(self):
                return json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")

            def do_POST(self):
                corpo = self._corpo()
                if self.path == "/relay/tarefas":
                    hub.publicadas.append(corpo)
                    return self._json(200, {"id": corpo["id"]})
                hub.resultados.append(corpo)
                return self._json(200, {"ok": True})

            def do_GET(self):
                if hub.esquece:  # o hub reiniciou: a tarefa sumiu
                    hub.esquece -= 1
                    return self._json(404, {"erro": "tarefa desconhecida"})
                if hub.acoes:
                    return self._json(200, hub.acoes.pop(0))
                return self._json(204)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def fechar(self):
        self.server.shutdown()


class Relay(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.repo = os.path.join(self.dir.name, "repo")
        os.makedirs(self.repo)
        with open(os.path.join(self.repo, "calc.py"), "w") as f:
            f.write("def soma(a, b):\n    raise NotImplementedError\n")

    def tearDown(self):
        self.dir.cleanup()

    def rodar(self, acoes, esquece=0, mcp=None, env_extra=None):
        hub = HubFalso(acoes, esquece)
        self.addCleanup(hub.fechar)
        cfg = {"comando": [sys.executable, RELAY], "cwd": self.repo, "mcp": mcp or {}, "modelo": None, "retomar": None}
        env = {**os.environ, "CHATGPT_RELAY_URL": hub.url, "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1", **(env_extra or {})}
        r = subprocess.run([sys.executable, CLIENTE, json.dumps(cfg), "Implemente soma."], capture_output=True, text=True,
                           timeout=60, env=env)
        return hub, r

    def test_o_chatgpt_edita_roda_e_entrega(self):
        hub, r = self.rodar([
            {"id": "1", "tipo": "listar", "args": {"caminho": "."}},
            {"id": "2", "tipo": "ler", "args": {"caminho": "calc.py"}},
            {"id": "3", "tipo": "trocar", "args": {"caminho": "calc.py", "antigo": "    raise NotImplementedError", "novo": "    return a + b"}},
            {"id": "4", "tipo": "rodar", "args": {"comando": "python3 -c 'from calc import soma; print(soma(2, 3))'"}},
            {"id": "5", "tipo": "ler", "args": {"caminho": "../fora.txt"}},
            {"id": "6", "tipo": "entregar", "args": {"resumo": "soma implementada"}},
        ])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(os.path.join(self.repo, "calc.py")) as f:
            self.assertIn("return a + b", f.read())
        self.assertEqual(hub.publicadas[0]["prompt"], "Implemente soma.")
        por_acao = {x["acao"]: x for x in hub.resultados}
        self.assertIn("calc.py", por_acao["1"]["saida"])
        self.assertIn("1\tdef soma", por_acao["2"]["saida"])
        self.assertIn("5", por_acao["4"]["saida"])
        self.assertFalse(por_acao["5"]["ok"])
        self.assertIn("fora do repositório", por_acao["5"]["saida"])
        stream = acp.AcpStream()
        for linha in r.stdout.splitlines():
            stream.feed(linha)
        self.assertEqual(stream.outcome, "success")
        self.assertIn("soma implementada", stream.text())

    def test_trocar_exige_trecho_unico(self):
        hub, r = self.rodar([
            {"id": "1", "tipo": "trocar", "args": {"caminho": "calc.py", "antigo": "nada disso", "novo": "x"}},
            {"id": "2", "tipo": "entregar", "args": {"resumo": "fim"}},
        ])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(hub.resultados[0]["ok"])
        self.assertIn("0 vez", hub.resultados[0]["saida"])

    def test_o_chatgpt_usa_os_mcps_do_passo(self):
        servidor = os.path.join(self.dir.name, "mcp_falso.py")
        with open(servidor, "w") as f:
            f.write(MCP_FALSO)
        hub, r = self.rodar([
            {"id": "1", "tipo": "mcp_listar", "args": {}},
            {"id": "2", "tipo": "mcp_esquema", "args": {"servidor": "vvpost", "ferramenta": "eco"}},
            {"id": "3", "tipo": "mcp_chamar", "args": {"servidor": "vvpost", "ferramenta": "eco", "argumentos": {"texto": "oi"}}},
            {"id": "4", "tipo": "mcp_chamar", "args": {"servidor": "outro", "ferramenta": "eco"}},
            {"id": "5", "tipo": "entregar", "args": {"resumo": "fim"}},
        ], mcp={"vvpost": {"command": sys.executable, "args": [servidor], "env": {"ECO_PREFIXO": "vvpost:"}}})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(hub.publicadas[0]["mcps"], ["vvpost"])
        por_acao = {x["acao"]: x for x in hub.resultados}
        self.assertIn("- eco: repete o texto", por_acao["1"]["saida"])
        self.assertIn('"texto"', por_acao["2"]["saida"])
        self.assertEqual(por_acao["3"]["saida"], "vvpost:oi")
        self.assertFalse(por_acao["4"]["ok"])
        self.assertIn("desconhecido", por_acao["4"]["saida"])

    def test_mcp_que_pergunta_ao_cliente_e_mcp_que_trava(self):
        """O servidor que pede roots/list ou elicitation recebe resposta; o que trava volta como erro no prazo, e a ação
        seguinte (uma leitura) é atendida, em vez de tudo ficar pendente (job ca607c2a)."""
        servidor = os.path.join(self.dir.name, "mcp_pergunta.py")
        with open(servidor, "w") as f:
            f.write(MCP_PERGUNTA)
        hub, r = self.rodar([
            {"id": "1", "tipo": "mcp_chamar", "args": {"servidor": "vvpost", "ferramenta": "consultar", "argumentos": "{}"}},
            {"id": "2", "tipo": "mcp_chamar", "args": {"servidor": "vvpost", "ferramenta": "trava", "tempo_s": 5}},
            {"id": "3", "tipo": "ler", "args": {"caminho": "calc.py"}},
            {"id": "4", "tipo": "mcp_chamar", "args": {"servidor": "vvpost", "ferramenta": "consultar"}},
            {"id": "5", "tipo": "entregar", "args": {"resumo": "fim"}},
        ], mcp={"vvpost": {"command": sys.executable, "args": [servidor]}})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        por_acao = {x["acao"]: x for x in hub.resultados}
        self.assertTrue(por_acao["1"]["ok"], por_acao["1"])
        self.assertIn("1 raiz; o relay do ChatGPT não atende elicitation/create", por_acao["1"]["saida"])
        self.assertFalse(por_acao["2"]["ok"])
        self.assertIn("não respondeu a tools/call em 5 s", por_acao["2"]["saida"])
        self.assertIn("vou travar", por_acao["2"]["saida"])
        self.assertIn("1\tdef soma", por_acao["3"]["saida"])
        self.assertTrue(por_acao["4"]["ok"], por_acao["4"])  # o servidor parado abre de novo
        self.assertIn("vvpost.trava", r.stdout)  # o log do passo mostra a ação com o alvo

    def test_prazo_padrao_vem_do_ambiente(self):
        servidor = os.path.join(self.dir.name, "mcp_pergunta.py")
        with open(servidor, "w") as f:
            f.write(MCP_PERGUNTA)
        hub, r = self.rodar([
            {"id": "1", "tipo": "mcp_chamar", "args": {"servidor": "vvpost", "ferramenta": "trava"}},
            {"id": "2", "tipo": "entregar", "args": {"resumo": "fim"}},
        ], mcp={"vvpost": {"command": sys.executable, "args": [servidor]}}, env_extra={"CHATGPT_RELAY_MCP_TIMEOUT_S": "5"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("em 5 s", hub.resultados[0]["saida"])

    def test_hub_reiniciado_recebe_o_passo_de_novo(self):
        hub, r = self.rodar([{"id": "1", "tipo": "entregar", "args": {"resumo": "fim"}}], esquece=1)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(hub.publicadas), 2)
        self.assertEqual(hub.publicadas[0]["id"], hub.publicadas[1]["id"])

    def test_desistir_vira_recusa(self):
        _, r = self.rodar([{"id": "1", "tipo": "desistir", "args": {"motivo": "pedido impossível"}}])
        self.assertEqual(r.returncode, 1)
        self.assertIn("refusal", r.stdout)


class Manifesto(unittest.TestCase):
    def test_o_kit_entra_como_cli_acp(self):
        m = clis.dos_kits([os.path.join(RAIZ, "kits")]).get("acp-chatgpt-relay")
        self.assertIsNotNone(m)
        self.assertEqual((m["adaptador"], m["comando"]), ("acp", ["chatgpt-relay"]))
        self.assertTrue(m["sem_credencial"])

    def test_pronto_sem_chave_nem_login(self):
        """O painel conta o relay como agente pronto: sem isso, "Agente com login" ficava em falta e o balão do VVPost
        mostrava só o preparo, sem as execuções."""
        from vvbuilder_worker import agents
        bin_dir = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(bin_dir, ignore_errors=True))
        with open(os.path.join(bin_dir, "chatgpt-relay"), "w") as f:
            f.write("#!/bin/sh\necho chatgpt-relay 0.2.0\n")
        os.chmod(os.path.join(bin_dir, "chatgpt-relay"), 0o755)
        antes = os.environ["PATH"]
        os.environ["PATH"] = bin_dir + os.pathsep + antes
        self.addCleanup(os.environ.__setitem__, "PATH", antes)
        cap = agents.Agent("acp-chatgpt-relay", "ChatGPT (relay)", "chatgpt-relay", (), (), True).capability()
        self.assertTrue(cap["installed"] and cap["configured"], cap)
        self.assertFalse(agents.Agent("acp-x", "X", "chatgpt-relay", ("X_KEY",), ()).capability()["configured"])


if __name__ == "__main__":
    unittest.main()
