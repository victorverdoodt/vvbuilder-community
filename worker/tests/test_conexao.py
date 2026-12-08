"""A conexão persistente do claim (conexao.py): o laço das faixas reaproveita a mesma conexão em vez de abrir uma por
pedido (DW3, 07/12/2026: ~420 conexões por minuto e recusas no proxy do Docker Desktop). Servidor HTTP local, sem rede:

    cd worker && python3 -m unittest discover tests
"""

import http.server
import json
import threading
import unittest
from unittest import mock

from vvbuilder_worker import conexao, main
from vvbuilder_worker.util import HttpError


class Servidor(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        self.conexoes = 0
        self.fechar_depois = False
        self.cortar_depois = False
        super().__init__(("127.0.0.1", 0), Manipulador)


class Manipulador(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def setup(self):
        super().setup()
        self.server.conexoes += 1

    def log_message(self, *a):
        pass

    def do_POST(self):
        corpo = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        cortar = self.server.fechar_depois or self.server.cortar_depois  # lido antes de responder: o teste muda depois
        if self.path.endswith("/vazio"):
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        status = 409 if self.path.endswith("/conflito") else 200
        dados = json.dumps({"recebido": json.loads(corpo or b"null")}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(dados)))
        if self.server.fechar_depois:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(dados)
        if cortar:
            self.close_connection = True


class Conexao(unittest.TestCase):
    def setUp(self):
        self.srv = Servidor()
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.addCleanup(conexao.fechar)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/api/worker"

    def test_reaproveita_a_mesma_conexao(self):
        for i in range(5):
            self.assertEqual(conexao.pedir_json("POST", f"{self.url}/claim", {"i": i}), {"recebido": {"i": i}})
        self.assertEqual(self.srv.conexoes, 1)

    def test_conexao_parada_demais_e_refeita(self):
        conexao.pedir_json("POST", f"{self.url}/claim", {})
        with mock.patch.object(conexao, "OCIOSA_S", -1):
            conexao.pedir_json("POST", f"{self.url}/claim", {})
        self.assertEqual(self.srv.conexoes, 2)

    def test_servidor_que_fecha_e_atendido_numa_nova(self):
        self.srv.fechar_depois = True
        for _ in range(3):
            self.assertEqual(conexao.pedir_json("POST", f"{self.url}/claim", {}), {"recebido": {}})
        self.assertEqual(self.srv.conexoes, 3)

    def test_conexao_fechada_pelo_servidor_reenvia_uma_vez(self):
        self.srv.cortar_depois = True  # fecha sem avisar, como o servidor que encerra a conexão parada
        conexao.pedir_json("POST", f"{self.url}/claim", {})
        self.srv.cortar_depois = False
        self.assertEqual(conexao.pedir_json("POST", f"{self.url}/claim", {"x": 1}), {"recebido": {"x": 1}})
        self.assertEqual(self.srv.conexoes, 2)

    def test_status_de_erro_e_204(self):
        with self.assertRaises(HttpError) as erro:
            conexao.pedir_json("POST", f"{self.url}/conflito", {})
        self.assertEqual(erro.exception.status, 409)
        self.assertIsNone(conexao.pedir_json("POST", f"{self.url}/vazio", {}))
        self.assertEqual(self.srv.conexoes, 1)

    def test_recusa_sai_como_oserror(self):
        porta = self.srv.server_address[1]
        self.srv.shutdown()
        self.srv.server_close()
        conexao.fechar()
        with self.assertRaises(OSError):
            conexao.pedir_json("POST", f"http://127.0.0.1:{porta}/api/worker/claim", {})


class Faixa(unittest.TestCase):
    def test_espera_sem_passo_cresce_ate_3s(self):
        self.assertEqual([main.espera_sem_passo(n) for n in (1, 2, 3, 4, 10)], [1.5, 2.0, 2.5, 3.0, 3.0])
        self.assertLess(main.espera_sem_passo(100), conexao.OCIOSA_S)

    def test_recusa_isolada_nao_vira_aviso(self):
        self.assertEqual(main.espera_da_falha(1), 1.0)
        self.assertEqual(main.espera_da_falha(main.CLAIM_FALHAS_AVISO), 3.0)

    def test_claim_vai_pela_conexao_persistente(self):
        with mock.patch.object(main.machine, "installed", return_value=False), \
                mock.patch.object(main.conexao, "pedir_json", return_value=None) as pedir, \
                mock.patch.object(main, "http_json") as avulso:
            main.api("POST", "/claim", {"name": "pc"})
            main.api("POST", "/heartbeat", {})
        self.assertTrue(pedir.call_args.args[1].endswith("/api/worker/claim"))
        self.assertTrue(avulso.call_args.args[1].endswith("/api/worker/heartbeat"))


if __name__ == "__main__":
    unittest.main()
