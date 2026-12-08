"""O tenant na máquina pareada: o token vem do orquestrador, a ponte local leva ao Control Plane pelo canal do
orquestrador com o token de quem chamou, o sandbox chega à ponte pelo localhost:8080 e o segredo do client não passa
de um worker para outro. Sem Docker e sem rede:

    cd worker && python3 -m unittest discover tests
"""

import json
import os
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from vvbuilder_worker import machine, ponte, sandbox, tenant


class OrquestradorFalso:
    def __init__(self):
        self.pedidos: list[dict] = []
        dono = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _tratar(self):
                corpo = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                dono.pedidos.append({"metodo": self.command, "path": self.path, "auth": self.headers.get("Authorization"),
                                     "corpo": corpo.decode(), "cookie": self.headers.get("Cookie")})
                dados = json.dumps({"ok": True}).encode()
                self.send_response(201 if self.command == "POST" else 200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(dados)))
                self.end_headers()
                self.wfile.write(dados)

            do_GET = do_POST = _tratar

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_port}"

    def fechar(self):
        self.srv.shutdown()
        self.srv.server_close()


class PonteLocal(unittest.TestCase):
    def setUp(self):
        self.orq = OrquestradorFalso()
        self.env = mock.patch.dict(os.environ, {"ORCHESTRATOR_URL": self.orq.url, "TENANT_PONTE": "true"})
        self.env.start()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), ponte.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_port}"

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.orq.fechar()
        self.env.stop()

    def test_leva_ao_canal_do_orquestrador_com_o_token_de_quem_chamou(self):
        req = urllib.request.Request(self.base + "/api/v1/audit/events?x=1", data=b'{"events": []}', method="POST",
                                     headers={"Authorization": "Bearer tok", "Content-Type": "application/json", "Cookie": "c=1"})
        with urllib.request.urlopen(req, timeout=10) as r:
            self.assertEqual(r.status, 201)
            self.assertEqual(json.loads(r.read()), {"ok": True})
        p = self.orq.pedidos[-1]
        self.assertEqual((p["metodo"], p["path"], p["auth"]), ("POST", "/api/worker/tenant/cp/api/v1/audit/events?x=1", "Bearer tok"))
        self.assertEqual(p["corpo"], '{"events": []}')
        self.assertIsNone(p["cookie"])

    def test_orquestrador_fora_vira_502(self):
        with mock.patch.dict(os.environ, {"ORCHESTRATOR_URL": "http://127.0.0.1:9"}):
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(self.base + "/healthz", timeout=10)
        self.assertEqual(e.exception.code, 502)


class TokenDoOrquestrador(unittest.TestCase):
    def test_maquina_pareada_pede_o_token_ao_orquestrador(self):
        env = {"VVBUILDER_URL": "https://painel", "ORCHESTRATOR_URL": "https://orq:8443", "TENANT_TOKEN_DO_ORQUESTRADOR": "true",
               "TENANT_CP_URL": "http://localhost:8080"}
        with mock.patch.dict(os.environ, env), mock.patch.dict(os.environ, {}, clear=False) as e:
            for k in ("TENANT_TOKEN_FILE", "TENANT_TOKEN_URL", "TENANT_CLIENT_ID", "TENANT_CLIENT_SECRET"):
                e.pop(k, None)
            c = tenant.TenantClient.from_env()
            with mock.patch.object(machine, "context", return_value="ctx"), \
                    mock.patch.object(tenant, "http_json", return_value={"access_token": "tok-1", "expires_in": 300}) as h:
                self.assertEqual(c.token(), "tok-1")
                self.assertEqual(c.token(), "tok-1")
        h.assert_called_once()
        self.assertEqual(h.call_args.args[:2], ("GET", "https://orq:8443/api/worker/tenant/token"))
        self.assertEqual(h.call_args.kwargs["context"], "ctx")
        self.assertEqual(c.cp_url, "http://localhost:8080")

    def test_no_sandbox_vale_o_arquivo_do_token(self):
        with mock.patch.dict(os.environ, {"VVBUILDER_URL": "https://painel", "TENANT_TOKEN_DO_ORQUESTRADOR": "true",
                                          "TENANT_TOKEN_FILE": "/tmp/x", "TENANT_CP_URL": "http://localhost:8080"}):
            c = tenant.TenantClient.from_env()
        self.assertEqual(c.token_file, "/tmp/x")
        self.assertFalse(c.do_orquestrador)

    def test_segredo_do_tenant_nao_passa_de_um_worker_para_outro(self):
        for k in ("TENANT_CLIENT_SECRET", "TENANT_CLIENT_ID", "VVPOST_SERVICE_CLIENT_SECRET", "VVPOST_SERVICE_CLIENT_ID"):
            self.assertNotIn(k, machine.SHARED)


class SandboxNaPonte(unittest.TestCase):
    def test_localhost_8080_do_sandbox_vai_a_ponte(self):
        with mock.patch.dict(os.environ, {"TENANT_PONTE": "true", "VVBUILDER_SANDBOX_GATEWAY_HOST": "vvbuilder-worker",
                                          "VVBUILDER_SANDBOX_FORWARD": ""}):
            self.assertEqual(ponte.forward(), "8080=vvbuilder-worker:8080")
        with mock.patch.dict(os.environ, {"TENANT_PONTE": "true", "VVBUILDER_SANDBOX_GATEWAY_HOST": "w",
                                          "VVBUILDER_SANDBOX_FORWARD": "8080=tenant-net:8080"}):
            self.assertEqual(ponte.forward(), "8080=tenant-net:8080")
        with mock.patch.dict(os.environ, {"TENANT_PONTE": "", "VVBUILDER_SANDBOX_FORWARD": "9=x:9"}):
            self.assertEqual(ponte.forward(), "9=x:9")

    def test_ambiente_do_sandbox(self):
        with mock.patch.dict(os.environ, {"TENANT_PONTE": "true", "TENANT_ENABLED": "true", "TENANT_CP_URL": "http://localhost:8080",
                                          "VVPOST_SERVICE_CONTROL_PLANE": "http://localhost:8080",
                                          "VVBUILDER_SANDBOX_GATEWAY_HOST": "vvbuilder-worker", "VVBUILDER_SANDBOX_FORWARD": ""}):
            args = sandbox._env_args(7)
        env = dict(a.split("=", 1) for a in args[1::2])
        self.assertEqual(env["VVBUILDER_SANDBOX_FORWARD"], "8080=vvbuilder-worker:8080")
        self.assertEqual(env["TENANT_PONTE"], "true")
        self.assertEqual(env["TENANT_CP_URL"], "http://localhost:8080")
        self.assertEqual(env["VVPOST_SERVICE_TOKEN_FILE"], sandbox.token_file(7))
        self.assertFalse(any("SECRET" in k for k in env))


if __name__ == "__main__":
    unittest.main()
