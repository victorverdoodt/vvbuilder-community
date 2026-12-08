"""Segredos dos cenários pelo Secret Engine do VVPost (modo local): o worker lê só o que o ambiente pede e a rodada não
gerou, manda o token, não troca o que foi gerado e não escreve valor no log."""
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from vvbuilder_worker import segredos_vvpost

COFRE = {"API_TOKEN": "tok-cofre-81", "DB": '{"user":"u","pass":"p"}'}
TOKEN = "engine-token-7"


class Cofre(BaseHTTPRequestHandler):
    vistos: list = []

    def do_GET(self):  # noqa: N802
        Cofre.vistos.append((self.path, self.headers.get("X-Vault-Token")))
        nome = self.path.removeprefix("/v1/secret/data/")
        if self.headers.get("X-Vault-Token") != TOKEN:
            return self._json(403, {"errors": ["permission denied"]})
        if nome not in COFRE:
            return self._json(404, {"errors": []})
        valor = COFRE[nome]
        data = json.loads(valor) if valor.startswith("{") else {"value": valor}
        self._json(200, {"data": {"data": data, "metadata": {"version": 1}}})

    def _json(self, code, body):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *_):
        pass


def workspace(obk: bool) -> str:
    ws = tempfile.mkdtemp()
    os.makedirs(os.path.join(ws, "environments"))
    if obk:
        with open(os.path.join(ws, "environments", "vvbuilder.env.obk"), "w") as f:
            f.write("openbackend 1 vvbuilder\n\nenvironment vvbuilder \"VVB\"\n  variables\n"
                    "    BASE_URL type=string value=http://x\n"
                    "    API_TOKEN type=string value=__REQUIRED_SECRET__ isSecret=true\n"
                    "    DB type=secret value=__REQUIRED_SECRET__\n"
                    "    FALTA type=secret value=__REQUIRED_SECRET__\n")
        with open(os.path.join(ws, "environments", "outro.env.obk"), "w") as f:
            f.write("openbackend 1 outro\n\nenvironment outro \"Outro\"\n  variables\n    ALHEIO type=secret value=__REQUIRED_SECRET__\n")
    else:
        with open(os.path.join(ws, "environments", "vvbuilder.env.json"), "w") as f:
            json.dump({"id": "vvbuilder", "name": "VVB", "variables": {
                "BASE_URL": {"type": "string", "value": "http://x"},
                "API_TOKEN": {"type": "string", "value": "__REQUIRED_SECRET__", "isSecret": True},
                "DB": {"type": "secret", "value": "__REQUIRED_SECRET__"},
                "FALTA": {"type": "secret", "value": "__REQUIRED_SECRET__"}}}, f)
    return ws


class SegredosDoVVPost(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), Cofre)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        Cofre.vistos = []

    def test_pedidos_nos_dois_formatos_so_do_ambiente(self):
        for obk in (True, False):
            self.assertEqual(segredos_vvpost.pedidos(workspace(obk), "vvbuilder"), ["API_TOKEN", "DB", "FALTA"])

    def test_sem_token_nada_muda(self):
        with mock.patch.dict(os.environ, {"VVPOST_SECRETS_ENGINE_TOKEN": ""}), mock.patch.object(segredos_vvpost, "ENDERECO", self.url):
            self.assertEqual(segredos_vvpost.buscar(workspace(True), "vvbuilder", lambda _: None), {})
        self.assertEqual(Cofre.vistos, [])

    def test_le_o_que_falta_com_o_token_e_pula_o_gerado(self):
        logs: list[str] = []
        with mock.patch.dict(os.environ, {"VVPOST_SECRETS_ENGINE_TOKEN": TOKEN}), mock.patch.object(segredos_vvpost, "ENDERECO", self.url):
            out = segredos_vvpost.buscar(workspace(True), "vvbuilder", logs.append, ja=["API_TOKEN"])
        self.assertEqual(out, {"DB": '{"user":"u","pass":"p"}'})
        self.assertEqual(sorted(p for p, _ in Cofre.vistos), ["/v1/secret/data/DB", "/v1/secret/data/FALTA"])
        self.assertTrue(all(t == TOKEN for _, t in Cofre.vistos))
        texto = "\n".join(logs)
        self.assertIn("DB", texto)
        self.assertIn("sem valor no cofre: FALTA", texto)
        for valor in (*COFRE.values(), "u", TOKEN):
            self.assertNotIn(valor, texto.replace("DB", ""))

    def test_engine_fora_do_ar_ou_token_errado_segue_sem(self):
        logs: list[str] = []
        with mock.patch.dict(os.environ, {"VVPOST_SECRETS_ENGINE_TOKEN": "outro"}), mock.patch.object(segredos_vvpost, "ENDERECO", self.url):
            self.assertEqual(segredos_vvpost.buscar(workspace(False), "vvbuilder", logs.append), {})
        self.assertIn("HTTP 403", logs[0])
        with mock.patch.dict(os.environ, {"VVPOST_SECRETS_ENGINE_TOKEN": TOKEN}), mock.patch.object(segredos_vvpost, "ENDERECO", "http://127.0.0.1:9"):
            self.assertEqual(segredos_vvpost.buscar(workspace(False), "vvbuilder", logs.append, timeout=1), {})
        self.assertIn("não respondeu", logs[-1])


class NoContrato(unittest.TestCase):
    def test_vindos_do_worker_entram_no_vvpost_run_e_na_mascara_e_o_gerado_ganha(self):
        from vvbuilder_worker import manifest, steps
        d = tempfile.mkdtemp()
        repo = os.path.join(d, "repo")
        os.makedirs(os.path.join(repo, "vvpost", "flows"))
        with open(os.path.join(repo, "vvpost", "flows", "a.flow.obk"), "w") as f:
            f.write("openbackend 1 a\n")
        with open(os.path.join(repo, manifest.FILE), "w") as f:
            json.dump({"app": {"command": ["python3", "-m", "http.server", "{{port}}", "--bind", "127.0.0.1"], "health": "/"},
                       "contract": {"secrets": {"API_TOKEN": "gerado-{{port}}"}}}, f)
        spec = manifest.load(repo)
        port = steps.free_port()
        ctx = manifest.Context(port)
        task = {"_segredos_vvpost": {"DB": "do-cofre-55", "API_TOKEN": "nao-usa"}}
        with mock.patch.object(steps, "contract_local", return_value={"ok": True}) as local, mock.patch.object(steps, "tenant", return_value=None), \
             mock.patch("vvbuilder_worker.passo_gates.screenshots.capture", return_value=None):
            out, _ = steps.contract_against_app(task, {}, repo, "vvpost", "vvbuilder", port, spec, ctx, lambda _: None, lambda *a: None)
        self.assertTrue(out["ok"])
        valores = local.call_args.args[4]
        self.assertEqual(valores, {"DB": "do-cofre-55", "API_TOKEN": f"gerado-{port}"})
        self.assertIn("do-cofre-55", ctx.secret_values)
        self.assertEqual(ctx.mask("log com do-cofre-55"), "log com ***")


if __name__ == "__main__":
    unittest.main()
