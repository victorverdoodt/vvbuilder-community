"""Aprovar cada ferramenta na conversa (permissao.py, acp_cliente.py, adaptadores.py): o pedido vai ao portão e espera a
pessoa; o gancho do Claude Code responde allow ou deny; a CLI ACP escolhe a opção pela resposta; as CLIs sem ponto de
pergunta recusam o turno; sem o portão, nega.

    cd worker && python3 -m unittest tests.test_permissao
"""

import io
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from vvbuilder_worker import acp, adaptadores, agents, gateway, observe, permissao

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "fixtures"))


class Portao:
    """O portão de mentira: o POST abre o pedido; o GET devolve a decisão depois de 'esperas' voltas."""

    def __init__(self, decisao="aprovada", esperas=1, auto=False):
        self.pedidos, self.decisao, self.esperas, self.auto = [], decisao, esperas, auto
        dono = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, dados):
                corpo = json.dumps(dados).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(corpo)))
                self.end_headers()
                self.wfile.write(corpo)

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                dono.pedidos.append(json.loads(self.rfile.read(n)))
                self._json({"id": 7, "estado": "aprovada" if dono.auto else "aberta"})

            def do_GET(self):
                dono.esperas -= 1
                self._json({"id": 7, "estado": "aberta" if dono.esperas > 0 else dono.decisao, "motivo": "não mexa no banco" if dono.decisao == "negada" else ""})

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/canal/tok"

    def fechar(self):
        self.srv.shutdown()


class Pedido(unittest.TestCase):
    def test_aprovada_depois_de_esperar(self):
        p = Portao("aprovada", esperas=2)
        self.addCleanup(p.fechar)
        ok, _ = permissao.pedir("Bash", "rm -rf build", p.url)
        self.assertTrue(ok)
        self.assertEqual(p.pedidos, [{"ferramenta": "Bash", "entrada": "rm -rf build"}])

    def test_negada_traz_o_motivo(self):
        p = Portao("negada")
        self.addCleanup(p.fechar)
        ok, motivo = permissao.pedir("Edit", "a.py", p.url)
        self.assertFalse(ok)
        self.assertIn("não mexa no banco", motivo)

    def test_sem_portao_ou_fora_do_ar_nega(self):
        with mock.patch.dict(os.environ, {"VVBUILDER_CANAL_URL": ""}):
            self.assertFalse(permissao.pedir("Bash", "ls")[0])
        self.assertFalse(permissao.pedir("Bash", "ls", "http://127.0.0.1:9/canal/x")[0])

    def test_resumo(self):
        self.assertEqual(permissao.resumo("Bash", {"command": "npm test"}), "npm test")
        self.assertEqual(permissao.resumo("Edit", {"file_path": "a.py", "old_string": "x", "new_string": "y"}), "a.py\ny")
        self.assertEqual(permissao.resumo("MultiEdit", {"file_path": "a.py", "edits": [{"new_string": "1"}, {"new_string": "2"}]}), "a.py\n1\n---\n2")
        self.assertEqual(len(permissao.resumo("Write", {"file_path": "a", "content": "x" * 9000})), permissao.ENTRADA_MAX)
        # O caminho do sandbox some: a pessoa lê o arquivo relativo à pasta do turno (o cwd do gancho).
        self.assertEqual(permissao.resumo("Write", {"file_path": "/data/work/job-15/repo/NOTAS.md", "content": "ola"}, "/data/work/job-15/repo"), "NOTAS.md\nola")
        self.assertEqual(permissao.resumo("Write", {"file_path": "/etc/x", "content": "y"}, "/data/work/job-15/repo"), "/etc/x\ny")

    def test_gancho_do_claude_code(self):
        p = Portao("negada")
        self.addCleanup(p.fechar)
        saida = io.StringIO()
        with mock.patch.dict(os.environ, {"VVBUILDER_CANAL_URL": p.url}), mock.patch("sys.stdin", io.StringIO(json.dumps(
                {"tool_name": "Bash", "tool_input": {"command": "git push"}}))), mock.patch("sys.stdout", saida):
            self.assertEqual(permissao.main(), 0)
        out = json.loads(saida.getvalue())["hookSpecificOutput"]
        self.assertEqual((out["hookEventName"], out["permissionDecision"]), ("PreToolUse", "deny"))
        self.assertEqual(p.pedidos[0]["entrada"], "git push")

    def test_rotas_no_portao(self):
        for rota in ("permissoes", "permissoes/7", "permissoes/7?espera=25"):
            self.assertTrue(gateway.CANAL_ROTA.match(rota), rota)
        self.assertFalse(gateway.CANAL_ROTA.match("permissoes/x"))

    def test_pedido_aberto_cede_a_vaga_do_login_e_a_decisao_retoma(self):
        """Pelo portão de verdade (gateway._canal): enquanto o pedido espera a pessoa, a vaga única do login fica com outro
        passo; com a decisão, a CLI só segue quando a vaga volta, e no fim sobra exatamente uma vaga."""
        import socket
        from vvbuilder_worker import login_cli
        decidida, pedidos = threading.Event(), []

        def canal(job, metodo, rota, corpo):
            pedidos.append((job, metodo, rota))
            if metodo == "POST":
                return 201, b'{"id": 4, "estado": "aberta"}', "application/json"
            if not decidida.wait(0.2):
                return 200, b'{"id": 4, "estado": "aberta"}', "application/json"
            return 200, b'{"id": 4, "estado": "aprovada", "motivo": ""}', "application/json"

        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            porta = s.getsockname()[1]
        gateway._server = None
        gateway.start(porta)
        base = f"http://127.0.0.1:{porta}/canal/{gateway.issue(7)}"
        ambiente = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")}
        with mock.patch.object(gateway, "canal", canal), mock.patch.object(login_cli, "PARALELO", 1),                 mock.patch.dict(os.environ, {**ambiente, "WORKER_LOGIN_CLI": "claude-code"}, clear=True),                 mock.patch.object(permissao, "ESPERA_S", 1):
            login_cli._vagas.clear()
            resultado, ordem = [], []

            def conversa():
                with login_cli.vaga("claude-code", job=7):
                    resultado.append(permissao.pedir("Bash", "ls", base))
                    ordem.append("conversa segue")

            t = threading.Thread(target=conversa)
            t.start()
            for _ in range(100):
                if pedidos:
                    break
                threading.Event().wait(0.05)
            with login_cli.vaga("claude-code", job=8):  # não trava: a conversa esperando a pessoa cedeu a vaga
                ordem.append("outro roda")
                decidida.set()
                t.join(0.5)
                self.assertTrue(t.is_alive())  # decidida, a conversa espera a vaga voltar
            t.join(10)
            self.assertEqual(ordem, ["outro roda", "conversa segue"])
            self.assertTrue(resultado[0][0])
            sem = login_cli._vagas["claude-code"]
            self.assertTrue(sem.acquire(blocking=False))
            self.assertFalse(sem.acquire(blocking=False))
            sem.release()
            login_cli._vagas.clear()
        gateway.revoke(7)


class Adaptadores(unittest.TestCase):
    def contexto(self, agent_id="claude"):
        c = mock.MagicMock()
        c.agent_id, c.binario, c.prompt, c.repo_dir, c.model, c.resume, c.schema, c.servers = agent_id, "cli", "oi", "/tmp", None, None, None, {}
        c.limits, c.max_turns, c.step = {}, 10, None
        c.rodar.return_value = (0, "")
        c.stream.result = {}
        return c

    def test_claude_code_ganha_o_gancho_so_com_a_aprovacao(self):
        c = self.contexto()
        adaptadores.claude_code(c)
        self.assertNotIn("--settings", c.rodar.call_args[0][0])
        with permissao.ligada():
            adaptadores.claude_code(c)
        cmd = c.rodar.call_args[0][0]
        ganchos = json.loads(cmd[cmd.index("--settings") + 1])["hooks"]["PreToolUse"][0]
        self.assertEqual(ganchos["matcher"], permissao.MUDAM)
        self.assertIn("vvbuilder_worker.permissao", ganchos["hooks"][0]["command"])
        self.assertFalse(permissao.ativa())

    def test_clis_sem_pergunta_recusam(self):
        for nome in ("codex", "gemini", "opencode"):
            with permissao.ligada(), self.assertRaises(RuntimeError) as e:
                getattr(adaptadores, nome)(self.contexto(nome))
            self.assertIn("não pergunta ferramenta por ferramenta", str(e.exception))


class Acp(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.log = os.path.join(self.dir.name, "pedidos.jsonl")
        with open(os.path.join(self.dir.name, "acp.json"), "w") as f:
            json.dump({"falso": {"rotulo": "Falso", "comando": [sys.executable, os.path.join(os.path.dirname(__file__), "fixtures", "acp_falso.py")],
                                 "chaves": ["FALSO_KEY"]}}, f)
        self.repo = os.path.join(self.dir.name, "repo")
        os.makedirs(self.repo)

    def escolha(self, decisao):
        p = Portao(decisao)
        self.addCleanup(p.fechar)
        with mock.patch.dict(os.environ, {"WORKER_DATA": self.dir.name, "ACP_FALSO_LOG": self.log, "VVBUILDER_CANAL_URL": p.url}), \
                mock.patch.dict(agents.AGENTS, acp.agentes(agents.Agent)), mock.patch.object(observe, "report"), permissao.ligada():
            agents.run_agent("acp-falso", "faça", self.repo, None, lambda _: None, timeout=60)
        with open(self.log) as f:
            respostas = {p["id"]: p for p in map(json.loads, f) if "method" not in p}
        return respostas[99]["result"]["outcome"].get("optionId"), p.pedidos

    def test_a_pessoa_decide_a_permissao_da_cli_acp(self):
        self.assertEqual(self.escolha("aprovada")[0], "sim")
        escolha, pedidos = self.escolha("negada")
        self.assertEqual(escolha, "nao")
        self.assertEqual(pedidos[0]["ferramenta"], "ferramenta")


if __name__ == "__main__":
    unittest.main()
