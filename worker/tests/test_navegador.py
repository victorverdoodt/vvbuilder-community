"""O MCP navegador (navegador_mcp.py): só endereço local, a aplicação que precisa de serviço dos gates não sobe por
aqui, a chave do mecanismo nos passos certos e, com VVBUILDER_TESTE_PW (o caminho do pacote playwright, quando ele não
está ao lado do navegador.mjs como na imagem), o ciclo de subir, abrir, preencher, clicar, tela e avisos."""

import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

from vvbuilder_worker import mcps, navegador_mcp  # noqa: E402

from test_codigo import repo_com  # noqa: E402

SERVIDOR = r'''import http.server, sys
PAGINA = b"""<html><head><title>Loja</title></head><body><h1>Loja</h1><label>Busca <input id=q></label>
<button onclick="document.getElementById('r').textContent='achou '+document.getElementById('q').value">Buscar</button>
<p id=r></p><script>fetch('/nao-existe')</script></body></html>"""
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        corpo = {"/health": b"ok", "/": PAGINA}.get(self.path)
        self.send_response(200 if corpo else 404)
        self.end_headers()
        self.wfile.write(corpo or b"")
    def log_message(self, *a):
        pass
http.server.ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
'''


def chamar(nav, ferramenta, **args):
    r = navegador_mcp.responder({"id": 1, "method": "tools/call", "params": {"name": ferramenta, "arguments": args}}, nav)
    return r["result"]["content"][0]["text"], bool(r["result"].get("isError"))


class Regras(unittest.TestCase):
    def test_so_endereco_local(self):
        nav = navegador_mcp.Navegador(repo_com({"a": "x"}))
        self.assertEqual(nav.url("http://localhost:3000/x"), "http://localhost:3000/x")
        with self.assertRaises(ValueError):
            nav.url("https://example.com")
        with self.assertRaises(ValueError):
            nav.url("/pacientes")  # sem subir_app
        nav.base = "http://127.0.0.1:9"
        self.assertEqual(nav.url("pacientes"), "http://127.0.0.1:9/pacientes")

    def test_app_com_postgres_nao_sobe_por_aqui(self):
        raiz = repo_com({"vvbuilder.json": json.dumps({"app": {"command": ["true"]}, "services": {"postgres": {}}})})
        texto, erro = chamar(navegador_mcp.Navegador(raiz), "subir_app")
        self.assertTrue(erro)
        self.assertIn("postgres", texto)

    def test_app_que_nao_responde(self):
        raiz = repo_com({"vvbuilder.json": json.dumps({"app": {"command": ["python3", "-c", "print('caiu')"], "startTimeoutSeconds": 5}})})
        texto, erro = chamar(navegador_mcp.Navegador(raiz), "subir_app")
        self.assertTrue(erro)
        self.assertIn("caiu", texto)

    def test_mecanismo_no_coder_no_fixer_e_no_revisor(self):
        task = {"job": {"id": 9}, "mecanismos": {"navegador": True}}
        for passo in ("code", "fix", "critique"):
            self.assertIn("navegador", mcps.do_passo({**task, "step": passo}, ""))
        self.assertNotIn("navegador", mcps.do_passo({**task, "step": "plan"}, ""))
        self.assertNotIn("navegador", mcps.do_passo({**task, "step": "code", "mecanismos": {}}, ""))
        s = mcps.do_passo({**task, "step": "code"}, "")["navegador"]
        self.assertTrue(s["env"]["VVBUILDER_NAVEGADOR_RAIZ"].endswith("/work/job-9/repo"))
        self.assertIn("subir_app()", mcps.notas(["navegador"], {"navegador": s}))


PW = os.environ.get("VVBUILDER_TESTE_PW")


@unittest.skipUnless(PW, "VVBUILDER_TESTE_PW: o caminho do pacote playwright (o index.js)")
class Ciclo(unittest.TestCase):
    def test_subir_abrir_clicar_tela_avisos(self):
        raiz = repo_com({"server.py": SERVIDOR, "vvbuilder.json": json.dumps(
            {"app": {"command": ["python3", "server.py", "{{port}}"], "health": "/health", "startTimeoutSeconds": 20}})})
        nav = navegador_mcp.Navegador(raiz)
        try:
            with mock.patch.dict(os.environ, {"PLAYWRIGHT_MODULE": PW}):
                self.assertIn("no ar", chamar(nav, "subir_app")[0])
                self.assertIn('textbox "Busca"', chamar(nav, "abrir", caminho="/")[0])
                chamar(nav, "preencher", seletor="#q", valor="bola")
                self.assertIn("achou bola", chamar(nav, "clicar", seletor="text=Buscar")[0])
                self.assertIn(".vvbuilder/navegador/busca.png", chamar(nav, "tela", nome="busca")[0])
                self.assertTrue(os.path.isfile(os.path.join(raiz, ".vvbuilder", "navegador", "busca.png")))
                self.assertIn("HTTP 404", chamar(nav, "avisos")[0])
        finally:
            nav.parar()
            if nav.node:
                nav.node.kill()


if __name__ == "__main__":
    unittest.main()
