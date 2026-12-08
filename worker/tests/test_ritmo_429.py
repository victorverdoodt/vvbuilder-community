"""O 429 de um provedor com limite de pedidos por minuto (a NVIDIA): o portão pausa e repete, a CLI não vê o 429, e o
429 que sobra não vira "a chave foi recusada" (agents.refused). Benchmark A+B de 08/11: operador e PC na mesma chave.

    cd worker && WORKER_DATA=$(mktemp -d) python3 -m unittest tests.test_ritmo_429
"""

from __future__ import annotations

import json
import os
import socket
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from vvbuilder_worker import agents, gateway


class Upstream(BaseHTTPRequestHandler):
    respostas: list[int] = []
    pedidos = 0

    def log_message(self, *a):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        Upstream.pedidos += 1
        status = Upstream.respostas.pop(0) if Upstream.respostas else 200
        data = json.dumps({"ok": status == 200, "status": status}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def _porta() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Portao(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.up = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        threading.Thread(target=cls.up.serve_forever, daemon=True).start()
        cls.env = mock.patch.dict(os.environ, {"NVIDIA_API_KEY": "nvapi-real",
                                               "VVBUILDER_GATEWAY_ORIGINS": f"nvidia=http://127.0.0.1:{cls.up.server_address[1]}"})
        cls.env.start()
        for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
            os.environ.pop(k, None)
        cls.port = _porta()
        gateway._server = None
        gateway.start(cls.port)

    @classmethod
    def tearDownClass(cls):
        cls.env.stop()  # devolve o ambiente (a origem da NVIDIA) aos outros testes
        cls.up.shutdown()

    def setUp(self):
        gateway._pausa_ate.clear()
        gateway._janela.clear()
        Upstream.pedidos = 0

    def tearDown(self):
        gateway._pausa_ate.clear()
        gateway._janela.clear()

    def post(self) -> int:
        token = gateway.issue(911)
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/nvidia/v1/chat/completions", data=b"{}", method="POST",
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=10) as r:
                r.read()
                return r.status
        except urllib.error.HTTPError as e:
            return e.code
        finally:
            gateway.revoke(911)

    def test_o_429_se_repete_e_a_cli_recebe_a_resposta(self):
        Upstream.respostas = [429, 429]
        with mock.patch.object(gateway, "ESPERAS_429", (0.05, 0.05, 0.05)):
            self.assertEqual(self.post(), 200)
        self.assertEqual(Upstream.pedidos, 3)

    def test_depois_das_esperas_o_429_passa(self):
        Upstream.respostas = [429, 429, 429]
        with mock.patch.object(gateway, "ESPERAS_429", (0.05, 0.05)):
            self.assertEqual(self.post(), 429)
        self.assertEqual(Upstream.pedidos, 3)


class Pausa(unittest.TestCase):
    def setUp(self):
        gateway._pausa_ate.clear()
        gateway._janela.clear()

    tearDown = setUp

    def test_a_pausa_segura_os_outros_pedidos(self):
        t = [100.0]
        agora, dormir = (lambda: t[0]), (lambda s: t.__setitem__(0, t[0] + s))
        gateway.pausar("nvidia", 30.0, agora)
        self.assertAlmostEqual(gateway.esperar_vez("nvidia", agora, dormir), 30.0, places=2)
        self.assertEqual(gateway.esperar_vez("nvidia", agora, dormir), 0.0)

    def test_esperas_crescem_e_o_retry_after_maior_vale(self):
        meio = lambda: 0.5  # noqa: E731 - sem ruído
        esperas, esperou = [], 0.0
        for i in range(len(gateway.ESPERAS_429)):
            esperas.append(gateway.espera_429(i, None, esperou, meio))
            esperou += esperas[-1]
        self.assertEqual(esperas, list(gateway.ESPERAS_429))
        self.assertIsNone(gateway.espera_429(len(gateway.ESPERAS_429), None, 0.0, meio))
        self.assertEqual(gateway.espera_429(0, "40", 0.0, meio), 40.0)
        self.assertEqual(gateway.espera_429(0, "999", 0.0, meio), 120.0)
        self.assertEqual(gateway.espera_429(0, "Wed, 21 Oct", 0.0, meio), gateway.ESPERAS_429[0])

    def test_ruido_desencontra_e_a_soma_tem_teto(self):
        self.assertAlmostEqual(gateway.espera_429(0, None, 0.0, lambda: 0.0), 15.0 * (1 - gateway.JITTER_429))
        self.assertAlmostEqual(gateway.espera_429(0, None, 0.0, lambda: 1.0), 15.0 * (1 + gateway.JITTER_429))
        # Com Retry-After de 120 s em cada volta, a terceira passaria de TOTAL_429: o 429 vai adiante.
        self.assertEqual(gateway.espera_429(1, "120", 120.0), 120.0)
        self.assertIsNone(gateway.espera_429(2, "120", 240.0))


class Classificacao(unittest.TestCase):
    TAIL = 'Error: AI_APICallError: Too Many Requests\n{"status":429,"title":"Too Many Requests"} (authentication ok)'

    def test_429_nao_e_chave_recusada_e_vale_repetir(self):
        self.assertFalse(agents.refused(1, self.TAIL))
        self.assertTrue(agents.transient(1, self.TAIL))

    def test_chave_recusada_segue_recusa(self):
        self.assertTrue(agents.refused(1, "401 Unauthorized: invalid api key"))
        self.assertFalse(agents.transient(1, "401 Unauthorized: invalid api key"))


if __name__ == "__main__":
    unittest.main()
