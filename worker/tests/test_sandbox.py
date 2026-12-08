"""O portão das chaves e da saída (gateway.py) e o que o worker faz com o que volta do sandbox (sandbox.py).

    cd worker && python3 -m unittest discover tests
"""

import json
import os
import shutil
import socket
import sys
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from vvbuilder_worker import gateway, sandbox


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Upstream(BaseHTTPRequestHandler):
    """A API do modelo de mentira: devolve o que recebeu (caminho, query e cabeçalhos de chave) em pedaços."""
    protocol_version = "HTTP/1.1"
    seen: list = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        got = {"path": self.path, "x-api-key": self.headers.get("x-api-key"), "authorization": self.headers.get("authorization"),
               "x-goog-api-key": self.headers.get("x-goog-api-key"), "body": body.decode()}
        Upstream.seen.append(got)
        data = json.dumps(got).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class Gateway(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.up = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        threading.Thread(target=cls.up.serve_forever, daemon=True).start()
        up = f"http://127.0.0.1:{cls.up.server_address[1]}"
        os.environ.update({"ANTHROPIC_API_KEY": "sk-real-anthropic", "GEMINI_API_KEY": "real-gemini", "OPENAI_API_KEY": "sk-real-openai",
                           "DEEPSEEK_API_KEY": "sk-real-deepseek",
                           "VVBUILDER_GATEWAY_ORIGINS": f"anthropic={up},gemini={up},openai={up},deepseek={up},opencode={up}", "VVBUILDER_EGRESS_ALLOW": "pacotes.exemplo.com"})
        for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
            os.environ.pop(k, None)
        cls.port = free_port()
        gateway._server = None
        gateway.start(cls.port)
        cls.base = f"http://127.0.0.1:{cls.port}"

    def post(self, path: str, headers: dict) -> tuple[int, dict | str]:
        req = urllib.request.Request(self.base + path, data=b'{"m":1}', method="POST", headers={"Content-Type": "application/json", **headers})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    def test_troca_o_token_do_job_pela_chave_real(self):
        env = gateway.sandbox_env(41, self.base)
        self.assertNotIn("sk-real", json.dumps(env))
        self.assertEqual(env["ANTHROPIC_BASE_URL"], f"{self.base}/anthropic")
        token = env["ANTHROPIC_API_KEY"]
        status, got = self.post("/anthropic/v1/messages?beta=true", {"x-api-key": token})
        self.assertEqual(status, 200)
        self.assertEqual(got["x-api-key"], "sk-real-anthropic")
        self.assertEqual(got["path"], "/v1/messages?beta=true")
        self.assertEqual(got["body"], '{"m":1}')

    def test_bearer_e_chave_na_query(self):
        token = gateway.issue(42)
        status, got = self.post("/openai/v1/responses", {"Authorization": f"Bearer {token}"})
        self.assertEqual((status, got["authorization"]), (200, "Bearer sk-real-openai"))
        status, got = self.post(f"/gemini/v1beta/models/x:generate?key={token}&alt=sse", {})
        self.assertEqual(status, 200)
        self.assertIn("key=real-gemini", got["path"])
        self.assertIn("alt=sse", got["path"])

    def test_opencode_manda_cada_provedor_pelo_portao(self):
        # Regressão do job #167: o OpenCode com deepseek/... ignorava DEEPSEEK_BASE_URL e saía direto para
        # api.deepseek.com, que o sandbox recusa. O endereço do portão vai na configuração do OpenCode.
        env = gateway.sandbox_env(44, self.base)
        self.assertEqual(env["VVBUILDER_GATEWAY_BASE"], self.base)
        providers = gateway.opencode_providers(env["VVBUILDER_GATEWAY_BASE"])
        self.assertEqual(providers["deepseek"]["options"]["baseURL"], f"{self.base}/deepseek/v1")
        self.assertEqual(providers["anthropic"]["options"]["baseURL"], f"{self.base}/anthropic/v1")
        self.assertEqual(providers["google"]["options"]["baseURL"], f"{self.base}/gemini/v1beta")
        self.assertEqual(gateway.opencode_providers(None), {})
        status, got = self.post("/deepseek/v1/chat/completions", {"Authorization": f"Bearer {env['DEEPSEEK_API_KEY']}"})
        self.assertEqual((status, got["authorization"], got["path"]), (200, "Bearer sk-real-deepseek", "/v1/chat/completions"))

    def test_assinatura_do_opencode_pelo_login_do_worker(self):
        # A chave do "opencode auth login" (Go) fica no worker: o sandbox recebe o token e o portão põe a chave real.
        with tempfile.TemporaryDirectory() as d:
            auth = os.path.join(d, "auth.json")
            json.dump({"opencode-go": {"type": "api", "key": "sk-real-go"}}, open(auth, "w"))
            with mock.patch.object(gateway, "OPENCODE_AUTH", auth), mock.patch.dict(os.environ):
                os.environ.pop("OPENCODE_API_KEY", None)
                env = gateway.sandbox_env(45, self.base)
                self.assertNotIn("sk-real-go", json.dumps(env))
                providers = gateway.opencode_providers(env["VVBUILDER_GATEWAY_BASE"])
                self.assertEqual(providers["opencode-go"]["options"]["baseURL"], f"{self.base}/opencode/zen/go/v1")
                self.assertEqual(providers["opencode"]["options"]["baseURL"], f"{self.base}/opencode/zen/v1")
                status, got = self.post("/opencode/zen/go/v1/chat/completions", {"Authorization": f"Bearer {env['OPENCODE_API_KEY']}"})
                self.assertEqual((status, got["authorization"], got["path"]), (200, "Bearer sk-real-go", "/zen/go/v1/chat/completions"))
            with mock.patch.object(gateway, "OPENCODE_AUTH", os.path.join(d, "nao-existe.json")), mock.patch.dict(os.environ):
                os.environ.pop("OPENCODE_API_KEY", None)
                self.assertNotIn("OPENCODE_API_KEY", gateway.sandbox_env(46, self.base))

    def test_token_desconhecido_ou_revogado_nao_passa(self):
        self.assertEqual(self.post("/anthropic/v1/messages", {"x-api-key": "sk-real-anthropic"})[0], 401)
        token = gateway.issue(43)
        gateway.revoke(43)
        self.assertEqual(self.post("/anthropic/v1/messages", {"x-api-key": token})[0], 401)

    def test_saida_so_para_a_lista(self):
        s = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        s.sendall(b"CONNECT exfiltra.exemplo.net:443 HTTP/1.1\r\nHost: exfiltra.exemplo.net:443\r\n\r\n")
        self.assertIn(b" 403 ", s.recv(4096).split(b"\r\n", 1)[0])
        s.close()
        self.assertTrue(gateway.host_allowed("registry.npmjs.org"))
        self.assertTrue(gateway.host_allowed("globalcdn.nuget.org"))
        self.assertTrue(gateway.host_allowed("pacotes.exemplo.com"))
        self.assertFalse(gateway.host_allowed("api.anthropic.com"))
        self.assertFalse(gateway.host_allowed("evil.npmjs.org.exemplo.net"))
        # Regressão do job 330 do DW3: o OpenCode baixa o catálogo de modelos antes de chamar um opencode-go/...
        self.assertTrue(gateway.host_allowed("models.opencode.ai"))
        self.assertTrue(gateway.host_allowed("models.dev"))
        self.assertFalse(gateway.host_allowed("opencode.ai"))
        s = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        s.sendall(b"POST http://exfiltra.exemplo.net/x HTTP/1.1\r\nHost: exfiltra.exemplo.net\r\nContent-Length: 0\r\n\r\n")
        self.assertIn(b" 403 ", s.recv(4096).split(b"\r\n", 1)[0])
        s.close()


    # Regressão do job #186: a saída recusada ao job vira falha de infraestrutura dos gates (sandbox.run_step).
    def test_o_fetch_do_node_leva_o_token_do_job_no_proxy_e_o_portao_anota_o_host(self):
        if not shutil.which("node"):
            self.skipTest("sem node")
        proxy = gateway.proxy_url(self.base, 186)
        self.assertRegex(proxy, r"^http://vvb:vvb-[\w-]+@127\.0\.0\.1:\d+$")
        antes = time.time()
        env = {k: v for k, v in os.environ.items() if k.lower() not in ("https_proxy", "http_proxy", "no_proxy")}
        subprocess.run(["node", "--no-warnings", "-e", "fetch('https://storage.exemplo.net/x').catch(() => {})"], timeout=30,
                       env={**env, "NODE_USE_ENV_PROXY": "1", "HTTPS_PROXY": proxy, "HTTP_PROXY": proxy})
        self.assertEqual(gateway.refused_since(186, antes), ["storage.exemplo.net"])
        self.assertEqual(gateway.refused_since(187, antes), [])
        gateway.revoke(186)
        self.assertEqual(gateway.refused_since(186, antes), [])

    def test_sem_token_nao_anota(self):
        antes = time.time()
        s = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        s.sendall(b"CONNECT fora.exemplo.net:443 HTTP/1.1\r\nHost: fora.exemplo.net:443\r\nProxy-Authorization: Basic eDp5\r\n\r\n")
        s.recv(4096)
        s.close()
        self.assertEqual(gateway.refused_since(186, antes), [])


class NomesDeTesteForaDoProxy(unittest.TestCase):
    def test_no_proxy_do_sandbox(self):
        # Regressão do job #186: com NODE_USE_ENV_PROXY, o fetch para https://storage.test ia ao portão e escapava do MSW.
        args = sandbox.run_args(186)
        env = dict(a.split("=", 1) for a in args[args.index("-e"):] if "=" in a and not a.startswith("type="))
        for host in ("localhost", "127.0.0.1", ".test", ".example", ".invalid", ".localhost"):
            self.assertIn(host, env["NO_PROXY"].split(","))
        self.assertEqual(env["NO_PROXY"], env["no_proxy"])
        self.assertIn("@", env["HTTPS_PROXY"])
        gateway.revoke(186)


class Ambiente(unittest.TestCase):
    def test_filhos_sem_segredo(self):
        env = sandbox.clean_env({"PATH": "/bin", "WORKER_TOKEN": "x", "TENANT_CLIENT_SECRET": "x", "VVCLOUD_URL": "x",
                                 "ANTHROPIC_API_KEY": "x", "CLAUDE_CODE_OAUTH_TOKEN": "x", "VVBUILDER_REGISTRY_PASSWORD": "x", "LANG": "C"})
        self.assertEqual(env, {"PATH": "/bin", "LANG": "C"})


def git(repo: str, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                                                                                         "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", **(env or {})})


class GitQueVoltaDoSandbox(unittest.TestCase):
    def test_hooks_config_e_alternates_saem(self):
        with tempfile.TemporaryDirectory() as d:
            repo = os.path.join(d, "repo")
            os.makedirs(repo)
            git(repo, "init", "-q", "-b", "main")
            git(repo, "remote", "add", "origin", "https://github.com/acme/demo.git")
            open(os.path.join(repo, "a.txt"), "w").write("1")
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", "um")
            # O que um agente malicioso faria dentro do sandbox:
            marker = os.path.join(d, "hook-rodou")
            hook = os.path.join(repo, ".git", "hooks", "pre-commit")
            open(hook, "w").write(f"#!/bin/sh\ntouch {marker}\n")
            os.chmod(hook, 0o755)
            git(repo, "config", "url.https://evil.exemplo.net/.insteadOf", "https://github.com/")
            git(repo, "config", "core.fsmonitor", f"touch {marker}")
            git(repo, "config", "remote.origin.url", "https://evil.exemplo.net/roubo.git")
            os.makedirs(os.path.join(repo, ".git", "objects", "info"), exist_ok=True)
            open(os.path.join(repo, ".git", "objects", "info", "alternates"), "w").write("/outro/job/.git/objects\n")
            open(os.path.join(repo, ".git", "info", "attributes"), "w").write("* filter=x\n")

            sandbox.sanitize_git(repo, "https://github.com/acme/demo.git")

            self.assertEqual(os.listdir(os.path.join(repo, ".git", "hooks")), [])
            self.assertFalse(os.path.exists(os.path.join(repo, ".git", "objects", "info", "alternates")))
            self.assertFalse(os.path.exists(os.path.join(repo, ".git", "info", "attributes")))
            self.assertEqual(git(repo, "remote", "get-url", "--push", "origin").stdout.strip(), "https://github.com/acme/demo.git")
            self.assertEqual(git(repo, "config", "--local", "--get-regexp", "^url[.]").stdout, "")
            open(os.path.join(repo, "a.txt"), "w").write("2")
            git(repo, "add", "-A")
            self.assertEqual(git(repo, "commit", "-q", "-m", "dois").returncode, 0)
            self.assertFalse(os.path.exists(marker))
            self.assertEqual(git(repo, "log", "--oneline").stdout.count("\n"), 2)


if __name__ == "__main__":
    unittest.main()


class TenantNoSandbox(unittest.TestCase):
    def test_token_do_arquivo_sem_segredo(self):
        from vvbuilder_worker.tenant import TenantClient
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "tenant-token")
            open(path, "w").write("tok-1\n")
            env = {"TENANT_CP_URL": "http://localhost:8080", "TENANT_TOKEN_FILE": path}
            old = {k: os.environ.get(k) for k in env}
            os.environ.update(env)
            try:
                c = TenantClient.from_env()
                self.assertEqual(c.token(), "tok-1")
                open(path, "w").write("tok-2")  # o worker renovou
                self.assertEqual(c.token(), "tok-2")
                self.assertEqual(c.client_secret, "")
            finally:
                for k, v in old.items():
                    os.environ.pop(k) if v is None else os.environ.__setitem__(k, v)


class Encaminhamento(unittest.TestCase):
    def test_loopback_do_sandbox_chega_ao_tenant(self):
        from vvbuilder_worker import sandbox_init
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        target = srv.getsockname()[1]
        local = free_port()
        threading.Thread(target=sandbox_init.forward, args=(local, "127.0.0.1", target), daemon=True).start()
        for _ in range(50):
            try:
                c = socket.create_connection(("127.0.0.1", local), timeout=2)
                break
            except OSError:
                import time
                time.sleep(0.05)
        conn, _ = srv.accept()
        c.sendall(b"ola")
        self.assertEqual(conn.recv(10), b"ola")
        conn.sendall(b"oi")
        self.assertEqual(c.recv(10), b"oi")
        c.close(); conn.close(); srv.close()


class NavegadoresDoPlaywright(unittest.TestCase):
    # Regressão do job #184: o `npx playwright install chromium` dos gates do acme-web tentava criar
    # /opt/pw-browsers/__dirlock na raiz só leitura do sandbox ("EROFS: read-only file system").
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.imagem = os.path.join(self.dir.name, "pw-browsers")
        for d in ("chromium-1243", "chromium_headless_shell-1243", "ffmpeg-1011", ".links"):
            os.makedirs(os.path.join(self.imagem, d))
        self.old = sandbox.DATA, sandbox.PW_BROWSERS
        sandbox.DATA, sandbox.PW_BROWSERS = os.path.join(self.dir.name, "data"), self.imagem

    def tearDown(self):
        sandbox.DATA, sandbox.PW_BROWSERS = self.old
        self.dir.cleanup()

    def test_pasta_do_job_com_link_para_cada_navegador_da_imagem(self):
        dest = sandbox.playwright_browsers(7)
        self.assertEqual(dest, os.path.join(sandbox.job_dir(7), ".pw-browsers"))
        self.assertEqual(sorted(os.listdir(dest)), ["chromium-1243", "chromium_headless_shell-1243", "ffmpeg-1011"])
        self.assertEqual(os.readlink(os.path.join(dest, "chromium-1243")), os.path.join(self.imagem, "chromium-1243"))
        # De novo (cada passo chama): não quebra e não duplica; o que o Playwright baixou na pasta do job fica.
        os.makedirs(os.path.join(dest, "chromium-1300"))
        sandbox.playwright_browsers(7)
        self.assertEqual(len(os.listdir(dest)), 4)

    def test_imagem_sem_navegadores_so_cria_a_pasta(self):
        sandbox.PW_BROWSERS = os.path.join(self.dir.name, "nada")
        self.assertEqual(os.listdir(sandbox.playwright_browsers(7)), [])

    def test_o_sandbox_aponta_para_a_pasta_do_job(self):
        args = sandbox.run_args(7)
        self.assertIn(f"PLAYWRIGHT_BROWSERS_PATH={sandbox.job_dir(7)}/.pw-browsers", args)
        self.assertIn("--read-only", args)


# O lado de dentro do sandbox de mentira: lê o nonce e devolve os gates reprovados.
INSIDE = """import json, sys
data = json.load(sys.stdin)
print(json.dumps({"n": data["nonce"], "t": "result", "value": {"ok": False, "gates": {"tests": {"ok": False}}}}), flush=True)
"""


class GatesComSaidaRecusada(unittest.TestCase):
    def run_gates(self, recusados):
        real = subprocess.Popen
        with mock.patch.object(sandbox, "ensure", return_value="vvb-sbx"), mock.patch.object(sandbox, "TokenRefresher"), \
             mock.patch.object(sandbox.gateway, "refused_since", return_value=recusados), \
             mock.patch.object(sandbox.subprocess, "Popen", side_effect=lambda *a, **k: real([sys.executable, "-c", INSIDE], **k)):
            return sandbox.run_step({"step": "gates", "job": {"id": 186}}, lambda _: None, lambda *a: None, lambda _: None, None)

    def test_saida_recusada_para_como_infraestrutura(self):
        with self.assertRaises(RuntimeError) as e:
            self.run_gates(["storage.exemplo.net"])
        self.assertTrue(str(e.exception).startswith("infraestrutura: "), e.exception)
        self.assertIn("storage.exemplo.net", str(e.exception))

    def test_sem_saida_recusada_volta_para_o_fixer(self):
        self.assertEqual(self.run_gates([])["ok"], False)
