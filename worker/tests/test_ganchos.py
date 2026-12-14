"""Os ganchos do Claude Code no Coder e no Fixer (ganchos.py, W2 e W3 dos aprendizados do Claude Code): o gate curto no
Stop e a guarda no PreToolUse. Os testes com a CLI de verdade só rodam onde ela está instalada: uma API falsa, em
streaming, responde o que o teste manda e guarda os pedidos, para ver o que o gancho devolveu ao modelo.

    cd worker && python3 -m unittest tests.test_ganchos
"""

import http.server
import io
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

from vvbuilder_worker import adaptadores, agents, ganchos, guarda, manifest

from tests.test_guarda import Stream, bash


def repo_git(d, arquivos):
    repo = os.path.join(d, "repo")
    os.makedirs(repo)
    for nome, texto in arquivos.items():
        os.makedirs(os.path.dirname(os.path.join(repo, nome)) or repo, exist_ok=True)
        with open(os.path.join(repo, nome), "w") as f:
            f.write(texto)
    for cmd in (["init", "-q"], ["add", "-A"], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base"]):
        subprocess.run(["git", *cmd], cwd=repo, check=True)
    return repo


def grupo(nome, comando, depende, env=None):
    return {"nome": nome, "step": manifest.Step(comando, env or {}, 60), "depende": depende}


class DoPasso(unittest.TestCase):
    def test_desligados_por_padrao_e_so_no_code_e_no_fix(self):
        g = [grupo("a", ["true"], ["src/*"])]
        self.assertIsNone(ganchos.do_passo({"step": "code"}, "/r", g))
        ligados = {"mecanismos": {"gate_stop": True, "guarda_gancho": True}}
        self.assertIsNone(ganchos.do_passo({"step": "plan", **ligados}, "/r", g))
        out = ganchos.do_passo({"step": "fix", **ligados}, "/r", g)
        self.assertTrue(out["guarda"])
        self.assertEqual(out["stop"]["grupos"][0]["comando"], ["true"])

    def test_guarda_gancho_so_com_a_guarda(self):
        self.assertIsNone(ganchos.do_passo({"step": "code", "mecanismos": {"guarda_gancho": True, "guarda": False}}, "/r", []))

    def test_grupo_que_precisa_dos_gates_fica_de_fora(self):
        g = [grupo("pg", ["pytest"], ["*"], {"DATABASE_URL": "{{postgres.url}}"})]
        self.assertIsNone(ganchos.do_passo({"step": "code", "mecanismos": {"gate_stop": True}}, "/r", g))


class Combinar(unittest.TestCase):
    def test_soma_os_ganchos_de_cada_evento(self):
        a = json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": []}]}})
        b = {"hooks": {"PreToolUse": [{"matcher": "*", "hooks": []}], "Stop": [{"hooks": []}]}}
        out = json.loads(ganchos.combinar(a, None, b))
        self.assertEqual([h["matcher"] for h in out["hooks"]["PreToolUse"]], ["Bash", "*"])
        self.assertIn("Stop", out["hooks"])
        self.assertIsNone(ganchos.combinar(None, {}))

    def test_o_adaptador_manda_um_settings_so(self):
        with tempfile.TemporaryDirectory() as d:
            repo = os.path.join(d, "repo")
            os.makedirs(repo)
            seen = {}

            def run(cmd, cwd, log, **kw):
                seen["cmd"] = cmd
                return 0, ""
            token = ganchos.ATIVOS.set({"guarda": True, "stop": {"repo": repo, "grupos": [], "teto": 3, "feitas": 0}})
            try:
                with mock.patch.object(agents, "run", side_effect=run):
                    agents.run_agent("claude-code", "faça", repo, None, lambda _: None, timeout=60, step="code")
            finally:
                ganchos.ATIVOS.reset(token)
            cmd = seen["cmd"]
            self.assertEqual(cmd.count("--settings"), 1)
            hooks = json.loads(cmd[cmd.index("--settings") + 1])["hooks"]
            self.assertEqual(sorted(hooks), ["PreToolUse", "Stop"])


class Stop(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.repo = repo_git(self.d, {"src/a.py": "x = 1\n", "docs/l.md": "oi\n"})
        self.cfg = os.path.join(self.d, "stop.json")
        grupos = [{"nome": "unidade", "comando": ["sh", "-c", "echo 'src/a.py:1: AssertionError'; exit 1"], "env": {}, "timeout": 30,
                   "depende": ["src/*"]},
                  {"nome": "docs", "comando": ["true"], "env": {}, "timeout": 30, "depende": ["docs/*"]}]
        with open(self.cfg, "w") as f:
            json.dump({"repo": self.repo, "grupos": grupos, "teto": 2, "feitas": 0}, f)

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def parar(self):
        err = io.StringIO()
        with mock.patch("sys.stderr", err):
            return ganchos.stop(self.cfg, {}), err.getvalue()

    def test_sem_mudanca_ligada_deixa_terminar(self):
        with open(os.path.join(self.repo, "docs/l.md"), "a") as f:
            f.write("mais\n")
        self.assertEqual(self.parar(), (0, ""))

    def test_falha_devolve_grupo_e_linha_ate_o_teto(self):
        with open(os.path.join(self.repo, "src/a.py"), "a") as f:
            f.write("y = 2\n")
        code, err = self.parar()
        self.assertEqual(code, 2)
        self.assertIn("grupo unidade", err)
        self.assertIn("src/a.py:1: AssertionError", err)
        self.assertIn("(1 de 2)", err)
        self.assertEqual(self.parar()[0], 2)
        self.assertEqual(self.parar(), (0, ""))  # o teto: o resto é do Fixer

    def test_arquivo_novo_conta(self):
        with open(os.path.join(self.repo, "src/b.py"), "w") as f:
            f.write("z = 3\n")
        self.assertEqual(self.parar()[0], 2)


class GuardaPorGancho(unittest.TestCase):
    def test_grava_a_nota_sem_parar_e_o_gancho_nega_uma_vez(self):
        with tempfile.TemporaryDirectory() as d:
            arq = os.path.join(d, "g.json")
            events = []
            g = guarda.Guarda(Stream(events), None, arq)
            for i in range(4):
                events += bash(i, "python3 -m pytest -q")
            self.assertIsNone(g.check())  # não para a CLI
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                self.assertEqual(ganchos.guarda(arq, {}), 0)
            r = json.loads(out.getvalue())["hookSpecificOutput"]
            self.assertEqual(r["permissionDecision"], "deny")
            self.assertIn("rodou `python3 -m pytest` 4 vezes", r["permissionDecisionReason"])
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                ganchos.guarda(arq, {})
            self.assertEqual(out.getvalue(), "")  # a mesma nota não nega de novo

    def test_ate_gancho_vezes(self):
        with tempfile.TemporaryDirectory() as d:
            arq = os.path.join(d, "g.json")
            events = []
            g = guarda.Guarda(Stream(events), None, arq)
            for i in range(30):
                events += bash(i, "make")
                g.check()
            self.assertEqual(g.entregas, guarda.GANCHO_VEZES)

    def test_arquivo_so_no_claude_code_com_o_mecanismo(self):
        with tempfile.TemporaryDirectory() as d:
            repo = os.path.join(d, "repo")
            self.assertIsNone(ganchos.arquivo_guarda("claude-code", repo))
            token = ganchos.ATIVOS.set({"guarda": True})
            try:
                self.assertEqual(ganchos.arquivo_guarda("claude-code", repo), os.path.join(d, "guarda.gancho.json"))
                self.assertIsNone(ganchos.arquivo_guarda("codex", repo))
            finally:
                ganchos.ATIVOS.reset(token)


# ------------------------------------------------------------------ com a CLI de verdade

class _ApiFalsa(http.server.BaseHTTPRequestHandler):
    """A API da Anthropic em streaming: cada pedido recebe a próxima resposta da fila (texto ou ferramenta)."""
    respostas: list = []
    pedidos: list = []

    def do_POST(self):  # noqa: N802
        corpo = self.rfile.read(int(self.headers.get("content-length") or 0))
        pedido = json.loads(corpo or b"{}")
        if "count_tokens" in self.path or not pedido.get("stream"):
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"input_tokens": 10} if "count_tokens" in self.path else {
                "id": "msg_x", "type": "message", "role": "assistant", "model": "claude-x", "content": [{"type": "text", "text": "ok"}],
                "stop_reason": "end_turn", "usage": {"input_tokens": 1, "output_tokens": 1}}).encode())
            return
        type(self).pedidos.append(corpo.decode("utf-8", "replace"))
        r = type(self).respostas.pop(0) if type(self).respostas else ("texto", "pronto")
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()

        def ev(nome, dados):
            self.wfile.write(f"event: {nome}\ndata: {json.dumps(dados)}\n\n".encode())
        ev("message_start", {"type": "message_start", "message": {"id": f"msg_{len(type(self).pedidos)}", "type": "message", "role": "assistant",
                                                                  "model": "claude-x", "content": [], "stop_reason": None,
                                                                  "usage": {"input_tokens": 10, "output_tokens": 1}}})
        if r[0] == "texto":
            ev("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}})
            ev("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": r[1]}})
            parada = "end_turn"
        else:
            ev("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {
                "type": "tool_use", "id": f"toolu_{len(type(self).pedidos)}", "name": "Bash", "input": {}}})
            ev("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {
                "type": "input_json_delta", "partial_json": json.dumps({"command": r[1], "description": "x"})}})
            parada = "tool_use"
        ev("content_block_stop", {"type": "content_block_stop", "index": 0})
        ev("message_delta", {"type": "message_delta", "delta": {"stop_reason": parada, "stop_sequence": None}, "usage": {"output_tokens": 5}})
        ev("message_stop", {"type": "message_stop"})

    def log_message(self, *a):
        pass


@unittest.skipUnless(shutil.which("claude"), "sem o Claude Code instalado")
class CliDeVerdade(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.repo = repo_git(self.dir, {"src/a.py": "x = 1\n"})
        _ApiFalsa.pedidos, _ApiFalsa.respostas = [], []
        self.api = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _ApiFalsa)
        threading.Thread(target=self.api.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.api.server_address[1]}"

    def tearDown(self):
        self.api.shutdown()
        shutil.rmtree(self.dir, ignore_errors=True)

    def executar(self, ativos, events_antes=None):
        conta = os.path.join(self.dir, "conta")
        os.makedirs(conta, exist_ok=True)

        def run(cmd, cwd, log, **kw):
            env = {"PATH": os.environ.get("PATH", ""), "HOME": os.path.join(self.dir, "home"), "IS_SANDBOX": "1",
                   "ANTHROPIC_API_KEY": "sk-falsa", "ANTHROPIC_BASE_URL": self.url, "CLAUDE_CONFIG_DIR": conta,
                   "DISABLE_TELEMETRY": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", **(kw.get("env") or {})}
            p = subprocess.run(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
            return 0, p.stdout + p.stderr

        token = ganchos.ATIVOS.set(ativos)
        try:
            with mock.patch.object(agents, "run", side_effect=run), mock.patch.object(adaptadores, "HOME", os.path.join(self.dir, "home")):
                if events_antes is not None:  # a nota que a guarda gravou antes da chamada
                    with open(os.path.join(self.dir, "guarda.gancho.json"), "w") as f:
                        json.dump({"nota": events_antes}, f)
                    with mock.patch.object(ganchos, "arquivo_guarda", return_value=None):
                        agents.run_agent("claude-code", "faça", self.repo, None, lambda _: None, timeout=120, step="code", continuar=False)
                else:
                    agents.run_agent("claude-code", "faça", self.repo, None, lambda _: None, timeout=120, step="code", continuar=False)
        finally:
            ganchos.ATIVOS.reset(token)
        return _ApiFalsa.pedidos

    def test_stop_devolve_a_falha_ao_modelo_na_mesma_sessao(self):
        with open(os.path.join(self.repo, "src/a.py"), "a") as f:
            f.write("y = 2\n")
        _ApiFalsa.respostas = [("texto", "terminei"), ("texto", "corrigi")]
        grupos = [{"nome": "unidade", "comando": ["sh", "-c", "echo 'src/a.py:2: MARCA_FALHA'; exit 1"], "env": {}, "timeout": 30,
                   "depende": ["src/*"]}]
        pedidos = self.executar({"stop": {"repo": self.repo, "grupos": grupos, "teto": 1, "feitas": 0}})
        self.assertEqual(len(pedidos), 2, "o Stop não manteve o turno")
        self.assertNotIn("MARCA_FALHA", pedidos[0])
        self.assertIn("MARCA_FALHA", pedidos[1])

    def test_guarda_nega_a_ferramenta_com_a_nota(self):
        _ApiFalsa.respostas = [("ferramenta", "touch MARCA_RODOU"), ("texto", "mudei")]
        pedidos = self.executar({"guarda": True}, events_antes="MARCA_NOTA_DA_GUARDA")
        self.assertEqual(len(pedidos), 2)
        self.assertIn("MARCA_NOTA_DA_GUARDA", pedidos[1])
        self.assertFalse(os.path.exists(os.path.join(self.repo, "MARCA_RODOU")), "a ferramenta rodou apesar da nota")


if __name__ == "__main__":
    unittest.main()
