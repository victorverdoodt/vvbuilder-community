"""O filtro de saída das ferramentas no portão (filtro_saida.py) e as ferramentas por evidência (ferramentas.py): fase 2 do
orquestrador token-eficiente.

    cd worker && python3 -m unittest tests.test_filtro_saida
"""

import json
import os
import socket
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from vvbuilder_worker import ferramentas, filtro_saida as fs, gateway, mecanismos, steps

LOG = "".join(f"linha {i} ok\n" for i in range(4000)) + "FAIL test/a.test.ts:12 esperado 404\n" + "".join(f"linha {i} ok\n" for i in range(4000))


class Cortar(unittest.TestCase):
    def test_cabe_fica_igual(self):
        self.assertIsNone(fs.cortar("curto\n"))

    def test_cabeca_cauda_e_erros_do_meio(self):
        c = fs.cortar(LOG)
        self.assertLessEqual(len(c), fs.LIMITE_CHARS + 1000)
        self.assertTrue(c.startswith("linha 0 ok\n"))
        self.assertTrue(c.endswith("linha 3999 ok\n"))
        self.assertIn("FAIL test/a.test.ts:12 esperado 404", c)
        self.assertIn("linhas do meio cortadas", c)
        self.assertEqual(c, fs.cortar(LOG))  # determinístico: o prefixo do cache não quebra

    def test_linha_unica_enorme(self):
        c = fs.cortar("x" * 100_000)
        self.assertIn("caracteres do meio cortados", c)
        self.assertLess(len(c), 40_000)


class Filtrar(unittest.TestCase):
    def test_anthropic_openai_e_responses(self):
        corpo = {"model": "m", "messages": [
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": LOG},
                                         {"type": "tool_result", "tool_use_id": "t2", "content": [{"type": "text", "text": LOG}]},
                                         {"type": "text", "text": LOG}]},
            {"role": "tool", "tool_call_id": "c1", "content": LOG}],
            "input": [{"type": "function_call_output", "call_id": "x", "output": LOG}, {"type": "message", "content": LOG}]}
        novo, conta = fs.filtrar(json.dumps(corpo).encode())
        d = json.loads(novo)
        self.assertEqual(conta["cortes"], 4)
        blocos = d["messages"][0]["content"]
        self.assertIn("cortadas", blocos[0]["content"])
        self.assertIn("cortadas", blocos[1]["content"][0]["text"])
        self.assertEqual(blocos[2]["text"], LOG)  # o texto do usuário não é resultado de ferramenta
        self.assertIn("cortadas", d["messages"][1]["content"])
        self.assertIn("cortadas", d["input"][0]["output"])
        self.assertEqual(d["input"][1]["content"], LOG)
        self.assertLess(conta["chars_depois"], conta["chars_antes"])

    def test_sem_corte_devolve_os_mesmos_bytes(self):
        corpo = json.dumps({"messages": [{"role": "tool", "content": "pouco"}], "x": "y" * 40_000}).encode()
        self.assertIs(fs.filtrar(corpo)[0], corpo)
        self.assertEqual(fs.filtrar(b"nao e json" * 5000)[0], b"nao e json" * 5000)

    def test_registro_por_job_com_contagem(self):
        fs.ligar(71)
        fs.ligar(71)  # dois passos do mesmo job
        fs.aplicar(71, json.dumps({"messages": [{"role": "tool", "content": LOG}]}).encode())
        self.assertEqual(fs.desligar(71)["cortes"], 1)
        self.assertTrue(fs.ligado(71))
        fs.desligar(71)
        self.assertFalse(fs.ligado(71))

    def test_mecanismo_desligado_por_padrao(self):
        self.assertFalse(mecanismos.ligado({}, "filtro_saida"))
        self.assertFalse(mecanismos.ligado({}, "ferramentas_evidencia"))
        self.assertTrue(mecanismos.ligado({"mecanismos": {"filtro_saida": True}}, "filtro_saida"))


class Eco(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        corpo = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        out = json.dumps({"recebido": len(corpo), "cortado": b"cortadas" in corpo}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


class Portao(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.up = ThreadingHTTPServer(("127.0.0.1", 0), Eco)
        threading.Thread(target=cls.up.serve_forever, daemon=True).start()
        os.environ.update({"ANTHROPIC_API_KEY": "sk-real", "VVBUILDER_GATEWAY_ORIGINS": f"anthropic=http://127.0.0.1:{cls.up.server_address[1]}"})
        for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
            os.environ.pop(k, None)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            cls.port = s.getsockname()[1]
        cls.srv = ThreadingHTTPServer(("127.0.0.1", cls.port), gateway.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    def post(self, token: str) -> dict:
        corpo = json.dumps({"messages": [{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "a", "content": LOG}]}]}).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/anthropic/v1/messages", data=corpo, method="POST",
                                     headers={"x-api-key": token, "Content-Type": "application/json"})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=10) as r:
            return json.loads(r.read())

    def test_so_o_job_ligado_e_filtrado(self):
        token = gateway.issue(931)
        try:
            self.assertFalse(self.post(token)["cortado"])
            fs.ligar(931)
            r = self.post(token)
            self.assertTrue(r["cortado"])
            self.assertLess(r["recebido"], len(LOG))
            self.assertEqual(fs.desligar(931)["cortes"], 1)
        finally:
            gateway.revoke(931)


class Evidencia(unittest.TestCase):
    def tearDown(self):
        ferramentas.definir_evidencia(None)

    def test_corta_as_do_papel_e_mantem_o_nucleo(self):
        self.assertEqual(ferramentas.claude_tools("code", False), "Bash,Read,Glob,Grep,Edit,Write")
        ferramentas.definir_evidencia(["Grep", "mcp__vvpost__x"])
        self.assertEqual(ferramentas.claude_tools("code", False), "Bash,Read,Grep,Edit")
        self.assertEqual(ferramentas.claude_tools("plan", True), "Bash,Read,Grep,ToolSearch")

    def test_tools_step_so_com_o_mecanismo(self):
        steps.tools_step({"step": "code", "ferramentas_evidencia": ["Read"]})
        self.assertIn("Write", ferramentas.claude_tools("code", False))  # desligado: a lista não vale
        steps.tools_step({"step": "code", "ferramentas_evidencia": ["Read"], "mecanismos": {"ferramentas_evidencia": True}})
        self.assertEqual(ferramentas.claude_tools("code", False), "Bash,Read,Edit")


if __name__ == "__main__":
    unittest.main()
