"""A rodada externa (externo.py) e o medidor do portão (medidor.py). Sem Docker:

    cd worker && python3 -m unittest discover tests
"""

import base64
import gzip
import json
import os
import socket
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from vvbuilder_worker import externo, gateway, medidor, sandbox

SSE = "\n".join([
    "event: message_start",
    'data: {"type":"message_start","message":{"model":"claude-sonnet-5","usage":{"input_tokens":120,"cache_read_input_tokens":900,'
    '"cache_creation_input_tokens":30,"output_tokens":1}}}',
    "",
    "event: content_block_delta",
    'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"oi"}}',
    "",
    "event: message_delta",
    'data: {"type":"message_delta","usage":{"output_tokens":75}}',
    "",
])


class Medidor(unittest.TestCase):
    def test_json_da_anthropic(self):
        body = json.dumps({"model": "claude-sonnet-5", "usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 100}})
        self.assertEqual(medidor.ler(body, "application/json"), [("claude-sonnet-5", {"input": 10, "output": 5, "cache_read": 100, "cache_creation": 0})])

    def test_streaming_da_anthropic_soma_o_comeco_e_o_fim(self):
        self.assertEqual(medidor.ler(SSE, "text/event-stream"), [("claude-sonnet-5", {"input": 120, "output": 75, "cache_read": 900, "cache_creation": 30})])

    def test_formato_da_openai(self):
        body = json.dumps({"model": "gpt-5", "usage": {"prompt_tokens": 50, "completion_tokens": 7, "prompt_tokens_details": {"cached_tokens": 20}}})
        self.assertEqual(medidor.ler(body), [("gpt-5", {"input": 30, "output": 7, "cache_read": 20, "cache_creation": 0})])

    def test_formato_da_deepseek(self):
        body = json.dumps({"model": "deepseek-flash", "usage": {"prompt_tokens": 50, "completion_tokens": 7, "prompt_cache_hit_tokens": 40, "prompt_cache_miss_tokens": 10}})
        self.assertEqual(medidor.ler(body), [("deepseek-flash", {"input": 10, "output": 7, "cache_read": 40, "cache_creation": 0})])

    def test_resposta_sem_uso_nao_conta(self):
        self.assertEqual(medidor.ler('{"error": "x"}'), [])
        self.assertEqual(medidor.ler("não é json"), [])

    def test_so_mede_o_job_ligado_e_aceita_gzip(self):
        c = medidor.Captura()
        c.add(gzip.compress(json.dumps({"model": "m", "usage": {"input_tokens": 3, "output_tokens": 4}}).encode()))
        medidor.registrar(901, c, "application/json", "gzip")
        self.assertEqual(medidor.uso(901), {})
        medidor.ligar(901)
        medidor.registrar(901, c, "application/json", "gzip")
        medidor.registrar(901, c, "application/json", "gzip")
        self.assertEqual(medidor.desligar(901)["m"], {"input": 6, "output": 8, "cache_read": 0, "cache_creation": 0, "calls": 2})
        self.assertFalse(medidor.ligado(901))

    def test_captura_guarda_o_comeco_e_o_fim(self):
        with mock.patch.object(medidor, "PONTA", 8):
            c = medidor.Captura()
            for part in (b"0123", b"4567", b"89ab", b"cdef", b"ghij"):
                c.add(part)
            body, cut = c.body()
        self.assertTrue(cut)
        self.assertEqual(body, b"01234567\ncdefghij")


class Upstream(BaseHTTPRequestHandler):
    """A API da Anthropic de mentira: responde em streaming com o uso, e diz se a compressão foi pedida."""
    protocol_version = "HTTP/1.1"
    encodings: list = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        Upstream.encodings.append(self.headers.get("Accept-Encoding"))
        data = SSE.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Portao(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.up = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        threading.Thread(target=cls.up.serve_forever, daemon=True).start()
        os.environ.update({"ANTHROPIC_API_KEY": "sk-real-anthropic", "VVBUILDER_GATEWAY_ORIGINS": f"anthropic=http://127.0.0.1:{cls.up.server_address[1]}"})
        for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
            os.environ.pop(k, None)
        cls.port = free_port()
        gateway._server = None
        gateway.start(cls.port)
        cls.base = f"http://127.0.0.1:{cls.port}"

    def post(self, token: str) -> bytes:
        req = urllib.request.Request(self.base + "/anthropic/v1/messages", data=b"{}", method="POST",
                                     headers={"x-api-key": token, "Accept-Encoding": "gzip, br", "Content-Type": "application/json"})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=10) as r:
            return r.read()

    def test_mede_o_uso_do_job_ligado_sem_compressao(self):
        token = gateway.issue(902)
        medidor.ligar(902)
        try:
            self.assertIn(b"message_delta", self.post(token))
            self.post(token)
            # O portão registra o uso depois de mandar o último byte: o cliente pode ler a resposta antes disso.
            for _ in range(50):
                if (medidor.uso(902).get("claude-sonnet-5") or {}).get("calls") == 2:
                    break
                time.sleep(0.05)
            self.assertEqual(medidor.uso(902)["claude-sonnet-5"], {"input": 240, "output": 150, "cache_read": 1800, "cache_creation": 60, "calls": 2})
            self.assertIn(Upstream.encodings[-1], (None, "identity"))
        finally:
            medidor.desligar(902)
            gateway.revoke(902)

    def test_job_comum_nao_e_medido(self):
        token = gateway.issue(903)
        self.post(token)
        self.assertEqual(Upstream.encodings[-1], "gzip, br")
        self.assertEqual(medidor.uso(903), {})
        gateway.revoke(903)

    def connect(self, host: str, job: int | None) -> bytes:
        s = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        auth = ""
        if job is not None:
            auth = "Proxy-Authorization: Basic " + base64.b64encode(f"vvb:{gateway.issue(job)}".encode()).decode() + "\r\n"
        s.sendall(f"CONNECT {host}:9 HTTP/1.1\r\nHost: {host}:9\r\n{auth}\r\n".encode())
        line = s.recv(4096).split(b"\r\n", 1)[0]
        s.close()
        return line

    def test_saida_a_mais_vale_so_para_o_job_liberado(self):
        gateway.liberar(904, ["127.0.0.*"])
        try:
            self.assertIn(b" 403 ", self.connect("127.0.0.9", 905))
            # Sem credencial, o portão pede o token (o git só manda depois do 407), e o host segue fechado aos outros jobs.
            self.assertIn(b" 407 ", self.connect("127.0.0.9", None))
            self.assertIn(b" 403 ", self.connect("10.0.0.9", None))
            self.assertNotIn(b" 403 ", self.connect("127.0.0.9", 904))
        finally:
            gateway.revoke(904)
            gateway.revoke(905)
        self.assertIn(b" 403 ", self.connect("127.0.0.9", 904))
        self.assertIn(b" 403 ", self.connect("127.0.0.9", None))


class Externo(unittest.TestCase):
    def test_so_imagens_da_lista(self):
        self.assertTrue(externo.permitida("reviewbench-judge:228f2a8", "reviewbench-judge:*, outra:1"))
        self.assertFalse(externo.permitida("reviewbench-judge-mal:1", "reviewbench-judge:*"))
        self.assertFalse(externo.permitida("qualquer:1", ""))

    def test_entrada_nao_sai_da_pasta(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(externo.gravar_entrada(d, {"findings/a.json": "{}", "b.txt": "x"}), 2)
            self.assertTrue(os.path.isfile(os.path.join(d, "in", "findings", "a.json")))
            for bad in ("../fora.txt", "/etc/x", "findings/../../fora"):
                with self.assertRaises(RuntimeError):
                    externo.gravar_entrada(d, {bad: "x"})

    def test_saidas_pelos_padroes_sem_sair_da_pasta(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "out")
            os.makedirs(out)
            for name, content in (("results.json", "{}"), ("results.details.json", "[]"), ("lixo.log", "x")):
                with open(os.path.join(out, name), "w") as f:
                    f.write(content)
            os.symlink("/etc/hostname", os.path.join(out, "fuga.json"))
            self.assertEqual(externo.saidas(d, ["results*.json", "fuga.json"]), {"results.details.json": "[]", "results.json": "{}"})

    def test_custo_pela_tabela(self):
        uso = {"anthropic/claude-sonnet-5": {"input": 1_000_000, "cache_read": 1_000_000, "cache_creation": 0, "output": 100_000, "calls": 3}}
        self.assertEqual(externo.custo(uso, {"claude-sonnet-5": [2, 0.2, 2.5, 10]}), 3.2)
        self.assertIsNone(externo.custo(uso, {}))
        self.assertEqual(externo.custo({}, {}), 0.0)

    def test_ambiente_sem_segredo_e_com_o_token_no_lugar_da_chave(self):
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_OAUTH_TOKEN": "sk-real-oauth", "ANTHROPIC_API_KEY": ""}):
            env = externo.ambiente(906, {"JUIZ_MODELO": "claude-sonnet-5", "MEU_TOKEN": "vaza", "OUTRA_API_KEY": "vaza"})
        try:
            self.assertNotIn("sk-real", json.dumps(env))
            self.assertNotIn("vaza", json.dumps(env))
            self.assertEqual(env["JUIZ_MODELO"], "claude-sonnet-5")
            self.assertEqual(env["ANTHROPIC_API_KEY"], gateway.issue(906))
            self.assertTrue(env["ANTHROPIC_BASE_URL"].endswith("/anthropic"))
            self.assertIn(gateway.issue(906), env["HTTPS_PROXY"])
        finally:
            gateway.revoke(906)

    def test_contêiner_como_o_sandbox(self):
        with mock.patch.object(sandbox, "VOLUME", "vvbuilder_worker-data"):
            args = externo.run_args(907, {"imagem": "reviewbench-judge:1", "comando": ["--concurrency", "2"]}, "rede-907", {"A": "1"})
        for flag in ("--rm", "--cap-drop", "no-new-privileges", "--pids-limit", "rede-907"):
            self.assertIn(flag, args)
        self.assertIn("type=volume,src=vvbuilder_worker-data,dst=/work,volume-subpath=work/job-907/externo", args)
        self.assertEqual(args[-3:], ["reviewbench-judge:1", "--concurrency", "2"])
        self.assertNotIn("/var/run/docker.sock", " ".join(args))


if __name__ == "__main__":
    unittest.main()
