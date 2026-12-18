"""O kit cli-relay: o relay ACP fala com o cliente ACP do worker (acp_cliente.py) e com uma fila de mentira.

A fila (HubFalso, com as rotas /relay/tarefas... que o RELAY_URL dos testes aponta) entrega as ações como o chat pediria
(listar, ler, trocar, rodar, ler fora do repositório, entregar); o teste confere o que chega a ela, o arquivo mudado no
repositório e os eventos que o worker lê (acp.AcpStream). No worker, o kit chega à fila do orquestrador pelo portão
(VVBUILDER_RELAY_URL, relay_portao.py): Portao passa pelo portão de verdade. O manifesto do kit entra na lista de CLIs
com o adaptador acp.

    cd worker && python3 -m unittest discover tests
"""

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from vvbuilder_worker import acp, clis, gateway, relay_portao, steps

RAIZ = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", ".."))
RELAY = os.path.join(RAIZ, "kits", "cli-relay", "acp_relay.py")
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
        self.encerradas = []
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
                if self.path.endswith("/encerrar"):
                    hub.encerradas.append(corpo)
                    return self._json(200, {"ok": True})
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

    def rodar(self, acoes, esquece=0, mcp=None, env_extra=None, hub=None):
        hub = hub or HubFalso(acoes, esquece)
        self.addCleanup(hub.fechar)
        cfg = {"comando": [sys.executable, RELAY], "cwd": self.repo, "mcp": mcp or {}, "modelo": None, "retomar": None}
        ambiente = {k: v for k, v in os.environ.items() if k not in ("RELAY_URL", "CHATGPT_RELAY_URL", "VVBUILDER_RELAY_URL")}
        env = {**ambiente, "RELAY_URL": hub.url, "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1", **(env_extra or {})}
        r = subprocess.run([sys.executable, CLIENTE, json.dumps(cfg), "Implemente soma."], capture_output=True, text=True,
                           timeout=60, env=env)
        return hub, r

    def test_o_chat_edita_roda_e_entrega(self):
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

    def test_o_resultado_do_entregar_vira_o_json_do_passo(self):
        resultado = {"veredito": "mudar", "resumo": "falta o teste", "achados": []}
        hub, r = self.rodar([{"id": "1", "tipo": "entregar", "args": {"resumo": 'revisado; citei {"veredito": "aprovar"}', "resultado": resultado}}])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        stream = acp.AcpStream()
        for linha in r.stdout.splitlines():
            stream.feed(linha)
        self.assertIn("[resultado do relay]", stream.text())
        self.assertEqual(steps.last_json(stream.text(), "veredito"), resultado)

    def test_ler_imagem_volta_para_o_chat_e_binario_so_o_tamanho(self):
        # O que o Blender do kit grava no repositório: um render PNG, um .glb e um PNG grande demais.
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
        with open(os.path.join(self.repo, "vista.png"), "wb") as f:
            f.write(png)
        with open(os.path.join(self.repo, "modelo.glb"), "wb") as f:
            f.write(b"glTF\x02\x00\x00\x00" + b"\x00" * 32)
        with open(os.path.join(self.repo, "grande.png"), "wb") as f:
            f.write(b"\x89PNG" + b"\x01" * 1_000_001)
        hub, r = self.rodar([
            {"id": "1", "tipo": "ler", "args": {"caminho": "vista.png"}},
            {"id": "2", "tipo": "ler", "args": {"caminho": "modelo.glb"}},
            {"id": "3", "tipo": "ler", "args": {"caminho": "grande.png"}},
            {"id": "4", "tipo": "ler", "args": {"caminho": "calc.py"}},
            {"id": "5", "tipo": "entregar", "args": {"resumo": "fim"}},
        ])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        por_acao = {x["acao"]: x for x in hub.resultados}
        import base64
        import hashlib
        texto, _, imagem = por_acao["1"]["saida"].partition("\n[vvrelay:imagem]data:image/png;base64,")
        self.assertEqual(base64.b64decode(imagem), png)
        self.assertIn(f"vista.png ({len(png)} bytes, sha256 {hashlib.sha256(png).hexdigest()})", texto)
        self.assertIn("binário: modelo.glb (40 bytes", por_acao["2"]["saida"])
        self.assertIn("vai na entrega", por_acao["2"]["saida"])
        self.assertNotIn("[vvrelay:imagem]", por_acao["3"]["saida"])
        self.assertIn("Grande demais", por_acao["3"]["saida"])
        self.assertIn("1\tdef soma", por_acao["4"]["saida"])

    def test_trocar_exige_trecho_unico(self):
        hub, r = self.rodar([
            {"id": "1", "tipo": "trocar", "args": {"caminho": "calc.py", "antigo": "nada disso", "novo": "x"}},
            {"id": "2", "tipo": "entregar", "args": {"resumo": "fim"}},
        ])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(hub.resultados[0]["ok"])
        self.assertIn("0 vez", hub.resultados[0]["saida"])

    def test_o_chat_usa_os_mcps_do_passo(self):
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
        self.assertIn("1 raiz; o relay não atende elicitation/create", por_acao["1"]["saida"])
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
        ], mcp={"vvpost": {"command": sys.executable, "args": [servidor]}}, env_extra={"RELAY_MCP_TIMEOUT_S": "5"})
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

    def test_chat_parado_encerra_o_passo_e_tira_a_tarefa_do_hub(self):
        hub, r = self.rodar([], env_extra={"RELAY_OCIOSO_S": "2"})
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("2 s sem agir", r.stdout)
        self.assertEqual([e["motivo"] for e in hub.encerradas], ["o chat ficou 2 s sem agir"])

    def test_cada_acao_do_chat_renova_o_prazo(self):
        # Três ações de 1,5 s com o prazo de 2 s: 4,5 s no total, e o passo entrega, porque cada ação renova o prazo e o
        # tempo que ela roda não conta como o chat parado.
        dorme = {"comando": "python3 -c 'import time; time.sleep(1.5)'"}
        hub, r = self.rodar([{"id": str(i), "tipo": "rodar", "args": dorme} for i in range(3)]
                            + [{"id": "9", "tipo": "entregar", "args": {"resumo": "fim"}}], env_extra={"RELAY_OCIOSO_S": "2"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(hub.encerradas, [])

    def test_prazo_ocioso_padrao_e_desligado(self):
        sys.path.insert(0, os.path.dirname(RELAY))
        self.addCleanup(sys.path.remove, os.path.dirname(RELAY))
        import acp_relay
        for valor, esperado in (("", 7200), ("0", 0), ("-5", 0), ("x", 7200), ("900", 900)):
            with mock.patch.dict(os.environ, {"RELAY_OCIOSO_S": valor}):
                self.assertEqual(acp_relay.prazo_ocioso(), esperado, valor)


def _kit():
    sys.path.insert(0, os.path.dirname(RELAY))
    try:
        import acp_relay
    finally:
        sys.path.remove(os.path.dirname(RELAY))
    return acp_relay


class Endereco(unittest.TestCase):
    """A fila vem do portão (VVBUILDER_RELAY_URL); RELAY_URL só nos testes; sem nenhum, o passo falha com o motivo."""

    def test_portao_primeiro(self):
        kit = _kit()
        with mock.patch.dict(os.environ, {"VVBUILDER_RELAY_URL": "http://portao:8399/relay/tok/", "RELAY_URL": "http://teste:1"}):
            self.assertEqual(kit.hub(), "http://portao:8399/relay/tok")
        with mock.patch.dict(os.environ, {"VVBUILDER_RELAY_URL": "", "RELAY_URL": "http://teste:1/"}):
            self.assertEqual(kit.hub(), "http://teste:1/relay")

    def test_sem_fila_falha_com_o_motivo(self):
        kit = _kit()
        with mock.patch.dict(os.environ, {"VVBUILDER_RELAY_URL": "", "RELAY_URL": "", "CHATGPT_RELAY_URL": ""}):
            with self.assertRaises(RuntimeError) as e:
                kit.hub()
        self.assertIn("VVBUILDER_RELAY_URL", str(e.exception))
        with open(RELAY, encoding="utf-8") as f:
            self.assertNotIn("astra-hub", f.read())  # nenhum hub padrão

    def test_o_sandbox_recebe_a_rota_do_portao(self):
        env = gateway.sandbox_env(7, "http://portao:8399")
        token = env["VVBUILDER_CANAL_URL"].rsplit("/", 1)[1]
        self.assertEqual(env["VVBUILDER_RELAY_URL"], f"http://portao:8399/relay/{token}")
        self.assertEqual(gateway.job_of(token), 7)


class KitsDoRelay(unittest.TestCase):
    def test_so_os_que_estao_na_maquina_com_o_plugin(self):
        with tempfile.TemporaryDirectory() as pasta, tempfile.TemporaryDirectory() as binarios:
            os.makedirs(os.path.join(pasta, "blender"))
            with open(os.path.join(pasta, "blender", "kit.json"), "w") as f:
                json.dump({"id": "blender", "plugin": "vvpost-ferramenta-blender",
                           "ferramentas": {"vv-blender render": "PNG", "vv-nao-instalado": "não está"}}, f)
            with open(os.path.join(binarios, "vv-blender"), "w") as f:
                f.write("#!/bin/sh\n")
            os.chmod(os.path.join(binarios, "vv-blender"), 0o755)
            with mock.patch.dict(os.environ, {"PATH": binarios}):
                self.assertEqual(relay_portao.kits_do_relay(pasta),
                                 [{"ferramenta": "vv-blender", "plugin": "vvpost-ferramenta-blender", "kit": "blender", "uso": "render: PNG"}])


class Portao(unittest.TestCase):
    """O kit passa pelo portão de verdade: o job vem do token, o passo vem do worker, e o 204 da espera chega como veio."""

    def setUp(self):
        self.pedidos = []
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.porta = s.getsockname()[1]
        antes = gateway._server
        gateway._server = None
        gateway.start(self.porta)
        self.addCleanup(lambda: (gateway._server.shutdown(), gateway._server.server_close(), setattr(gateway, "_server", antes)))
        self.token = gateway.issue(7)

    def ligar(self, hub):
        """O repasse do worker (main.api_bruto) de mentira: /relay/<job>/... vai à fila falsa como /relay/..."""
        def api(metodo, caminho, corpo, tipo, timeout):
            self.pedidos.append((metodo, caminho, timeout))
            job, _, resto = caminho[len("/relay/"):].partition("/")
            self.assertEqual(job, "7")
            req = urllib.request.Request(f"{hub.url}/relay/{resto}", data=corpo, method=metodo, headers={"Content-Type": tipo})
            try:
                with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=timeout) as r:
                    return r.status, r.read(), r.headers.get("Content-Type") or tipo
            except urllib.error.HTTPError as e:
                return e.code, e.read(), "application/json"
        antes = (relay_portao._api, relay_portao._passos)
        relay_portao.ligar(api, {7: "fix-1"})
        self.addCleanup(lambda: relay_portao.ligar(*antes))

    def test_o_kit_trabalha_pelo_portao(self):
        repo = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(repo, ignore_errors=True))
        with open(os.path.join(repo, "a.txt"), "w") as f:
            f.write("oi\n")
        hub = HubFalso([{"id": "1", "tipo": "ler", "args": {"caminho": "a.txt"}}, {"id": "2", "tipo": "entregar", "args": {"resumo": "fim"}}])
        self.addCleanup(hub.fechar)
        self.ligar(hub)
        cfg = {"comando": [sys.executable, RELAY], "cwd": repo, "mcp": {}, "modelo": None, "retomar": None}
        ambiente = {k: v for k, v in os.environ.items() if k not in ("RELAY_URL", "CHATGPT_RELAY_URL")}
        env = {**ambiente, "VVBUILDER_RELAY_URL": f"http://127.0.0.1:{self.porta}/relay/{self.token}", "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}
        r = subprocess.run([sys.executable, CLIENTE, json.dumps(cfg), "Leia a.txt."], capture_output=True, text=True, timeout=60, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(hub.publicadas[0]["passo"], "fix-1")  # o passo do worker, não o do kit
        self.assertEqual(hub.publicadas[0]["prompt"], "Leia a.txt.")
        self.assertIn("1\toi", {x["acao"]: x for x in hub.resultados}["1"]["saida"])
        self.assertTrue(any(m == "GET" and "/acao?espera=" in c and t > 30 for m, c, t in self.pedidos))

    def test_204_passa_sem_corpo(self):
        hub = HubFalso([])
        self.addCleanup(hub.fechar)
        self.ligar(hub)
        req = urllib.request.Request(f"http://127.0.0.1:{self.porta}/relay/{self.token}/tarefas/s1/acao?espera=1")
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=10) as r:
            self.assertEqual((r.status, r.read()), (204, b""))

    def test_rotas_e_token(self):
        for rota in ("tarefas", "tarefas/abc-1/acao", "tarefas/abc/acao?espera=25", "tarefas/abc/resultado", "tarefas/abc/encerrar"):
            self.assertTrue(relay_portao.ROTA.match(rota), rota)
        for rota in ("tarefas/../x", "tarefas/a/acao?espera=1&x=2", "estado", "tarefas/a/apagar", "../canal/tok/mensagens"):
            self.assertFalse(relay_portao.ROTA.match(rota), rota)
        abrir = urllib.request.build_opener(urllib.request.ProxyHandler({})).open
        for caminho, codigo in (("/relay/errado/tarefas", 401), (f"/relay/{self.token}/estado", 404)):
            with self.assertRaises(urllib.error.HTTPError) as e:
                abrir(urllib.request.Request(f"http://127.0.0.1:{self.porta}{caminho}", data=b"{}", method="POST"), timeout=10)
            self.assertEqual(e.exception.code, codigo)

    def test_metodo_errado_e_publicacao_com_o_passo(self):
        chamadas = []
        antes = (relay_portao._api, relay_portao._passos)
        relay_portao.ligar(lambda *a, **k: chamadas.append((a, k)) or (200, b"{}", "application/json"), {7: "code"})
        self.addCleanup(lambda: relay_portao.ligar(*antes))
        self.assertEqual(relay_portao.repasse(7, "POST", "tarefas/a/acao", b"")[0], 405)
        self.assertEqual(relay_portao.repasse(7, "GET", "tarefas", b"")[0], 405)
        self.assertEqual(relay_portao.repasse(7, "POST", "tarefas", b"[1]")[0], 400)
        relay_portao.repasse(7, "POST", "tarefas", json.dumps({"id": "s1", "passo": "plan-9"}).encode())
        (metodo, caminho, corpo, tipo), k = chamadas[0]
        self.assertEqual((metodo, caminho, json.loads(corpo)["passo"]), ("POST", "/relay/7/tarefas", "code"))
        # Os kits vêm do worker, não do que o kit do sandbox mandou.
        self.assertEqual(json.loads(corpo)["kits"], relay_portao.kits_do_relay())
        relay_portao.repasse(7, "GET", "tarefas/s1/acao?espera=25", b"")
        self.assertEqual((chamadas[1][0][1], chamadas[1][0][2]), ("/relay/7/tarefas/s1/acao?espera=25", None))


class Conduzido(unittest.TestCase):
    """O relay trabalha no ritmo da conversa: o tempo do passo é a atividade do chat, não o relógio da esteira."""

    def test_o_kit_marca_o_relay_como_conduzido(self):
        self.assertTrue(clis.dos_kits([os.path.join(RAIZ, "kits")])["acp-relay"]["conduzido"])
        self.assertFalse(clis.validar("x", {"adaptador": "acp", "comando": ["x"]})["conduzido"])

    def test_teto_do_manifesto(self):
        self.assertEqual(clis.dos_kits([os.path.join(RAIZ, "kits")])["acp-relay"]["teto_s"], 8 * 3600)
        base = {"adaptador": "acp", "comando": ["x"], "conduzido": True}
        self.assertEqual(clis.validar("x", {**base, "teto_s": 60})["teto_s"], 600)
        self.assertIsNone(clis.validar("x", {**base, "teto_s": "1h"})["teto_s"])

    def test_o_passo_do_relay_ganha_o_teto_no_contencor(self):
        from vvbuilder_worker import sandbox
        with mock.patch.object(clis, "conduzido", side_effect=lambda a: a == "acp-relay"):
            teto = lambda t: clis.teto_do_passo(t, sandbox.STEP_TIMEOUT_S)
            self.assertEqual(teto({"job": {"agent": "acp-relay"}}), 8 * 3600 + 600)
            self.assertEqual(teto({"job": {"agent": "claude-code"}, "reviewer": {"agent": "acp-relay"}}), 8 * 3600 + 600)
            self.assertEqual(teto({"job": {"agent": "claude-code"}}), sandbox.STEP_TIMEOUT_S)

    def test_a_execucao_do_relay_nao_tem_o_tempo_de_parede(self):
        from vvbuilder_worker import agents
        prazos = []

        def tentativa(agent_id, prompt, repo, mcp, log, timeout, *a, **kw):
            prazos.append(timeout)
            return 0, "ok", "", None

        for agente in ("acp-relay", "claude-code"):
            with mock.patch.object(clis, "conduzido", side_effect=lambda a: a == "acp-relay"), \
                 mock.patch.object(agents, "_attempt", side_effect=tentativa), \
                 mock.patch.object(agents, "tomar_retomada", return_value=None):
                try:
                    agents._executar(agente, "p", "/tmp", None, lambda _l: None, timeout=1500, continuar=False)
                except Exception:
                    pass
        self.assertGreater(prazos[0], 8 * 3600 - 60)
        self.assertLessEqual(prazos[1], 1500)

    def test_o_orquestrador_sabe_do_teto_pela_capability(self):
        from vvbuilder_worker import agents
        with mock.patch.object(clis, "conduzido", return_value=True), mock.patch("shutil.which", return_value=None):
            cap = agents.Agent("acp-relay", "Relay", "acp-relay", (), (), True).capability()
        self.assertEqual((cap["conduzido"], cap["teto_s"]), (True, clis.teto_conduzido("acp-relay")))


class Manifesto(unittest.TestCase):
    def test_o_kit_entra_como_cli_acp(self):
        m = clis.dos_kits([os.path.join(RAIZ, "kits")]).get("acp-relay")
        self.assertIsNotNone(m)
        self.assertEqual((m["adaptador"], m["comando"]), ("acp", ["acp-relay"]))
        self.assertTrue(m["sem_credencial"])

    def test_pronto_sem_chave_nem_login(self):
        """O painel conta o relay como agente pronto: sem isso, "Agente com login" ficava em falta e o balão do VVPost
        mostrava só o preparo, sem as execuções."""
        from vvbuilder_worker import agents
        bin_dir = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(bin_dir, ignore_errors=True))
        with open(os.path.join(bin_dir, "acp-relay"), "w") as f:
            f.write("#!/bin/sh\necho acp-relay 0.2.0\n")
        os.chmod(os.path.join(bin_dir, "acp-relay"), 0o755)
        antes = os.environ["PATH"]
        os.environ["PATH"] = bin_dir + os.pathsep + antes
        self.addCleanup(os.environ.__setitem__, "PATH", antes)
        cap = agents.Agent("acp-relay", "Relay", "acp-relay", (), (), True).capability()
        self.assertTrue(cap["installed"] and cap["configured"], cap)
        self.assertFalse(agents.Agent("acp-x", "X", "acp-relay", ("X_KEY",), ()).capability()["configured"])


if __name__ == "__main__":
    unittest.main()
