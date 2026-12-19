"""O MCP canal (canal_mcp.py) contra um portão de mentira: postar com anexo da pasta do job, ler, responder e baixar;
o caminho fora da pasta é recusado. E o repasse do portão (main.canal_do_portao) escreve com o passo do job, não com o
que o agente mandou.

    cd worker && python3 -m unittest tests.test_canal_mcp
"""

import hashlib
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from vvbuilder_worker import canal_mcp, gateway

GIF = b"GIF89a" + b"\x01" * 30


class Portao(BaseHTTPRequestHandler):
    mensagens: list = []
    anexos: dict = {}

    def log_message(self, *a):
        pass

    def _ok(self, corpo: bytes, tipo="application/json", status=200):
        self.send_response(status)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)

    def do_POST(self):
        corpo = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path.startswith("/canal/tok/anexos?"):
            sha = hashlib.sha256(corpo).hexdigest()
            Portao.anexos[sha] = corpo
            self._ok(json.dumps({"sha256": sha}).encode())
        else:
            m = json.loads(corpo)
            Portao.mensagens.append({"id": len(Portao.mensagens) + 1, "de": "coder", "para": m.get("para", "todos"), "tipo": m.get("tipo", "texto"),
                                     "estado": None, "responde_a": m.get("responde_a"), "criado_em": "2026-11-25T20:00:00",
                                     "texto": m["texto"], "anexos": [{"sha256": s, "nome": "x.gif"} for s in m.get("anexos", [])]})
            self._ok(json.dumps({"id": len(Portao.mensagens)}).encode())

    def do_GET(self):
        if self.path.startswith("/canal/tok/anexos/"):
            sha = self.path.rsplit("/", 1)[1]
            if sha in Portao.anexos:
                self._ok(Portao.anexos[sha], "image/gif")
            else:
                self._ok(json.dumps({"detail": "o anexo não está no canal"}).encode(), status=404)
        else:
            self._ok(json.dumps(Portao.mensagens).encode())


class MCP(unittest.TestCase):
    def setUp(self):
        Portao.mensagens, Portao.anexos = [], {}
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Portao)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        env = mock.patch.dict(os.environ, {"VVBUILDER_CANAL_URL": f"http://127.0.0.1:{self.srv.server_port}/canal/tok"})
        env.start()
        self.addCleanup(env.stop)
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.raiz = self.dir.name

    def chamar(self, nome, args):
        r = canal_mcp.responder({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": nome, "arguments": args}}, self.raiz)
        return r["result"]["content"][0]["text"], r["result"].get("isError", False)

    def test_postar_com_anexo_ler_e_baixar(self):
        os.makedirs(os.path.join(self.raiz, "cap"))
        with open(os.path.join(self.raiz, "cap", "tela.gif"), "wb") as f:
            f.write(GIF)
        texto, erro = self.chamar("canal_postar", {"texto": "a tela do menu", "para": "revisor", "anexos": ["cap/tela.gif"]})
        self.assertFalse(erro, texto)
        sha = hashlib.sha256(GIF).hexdigest()
        self.assertEqual(Portao.mensagens[0]["anexos"][0]["sha256"], sha)
        lido, _ = self.chamar("canal_ler", {})
        self.assertIn(f"sha256={sha}", lido)
        self.assertIn("coder → revisor", lido)
        baixado, erro = self.chamar("canal_anexo", {"sha256": sha, "nome": "menu.gif"})
        self.assertFalse(erro, baixado)
        with open(os.path.join(self.raiz, "evidencias", "midia", "menu.gif"), "rb") as f:
            self.assertEqual(f.read(), GIF)

    def test_fora_da_pasta_e_recusado(self):
        texto, erro = self.chamar("canal_postar", {"texto": "x", "anexos": ["../../etc/passwd"]})
        self.assertTrue(erro)
        self.assertIn("fora da pasta", texto)
        texto, erro = self.chamar("canal_anexo", {"sha256": "ab" * 32, "destino": "../fora"})
        self.assertTrue(erro)

    def test_responder_e_anexo_ausente(self):
        self.chamar("canal_postar", {"texto": "por que trocou o 500?", "tipo": "pergunta"})
        texto, erro = self.chamar("canal_responder", {"id": 1, "texto": "a issue pede 400", "estado": "resolvida"})
        self.assertFalse(erro, texto)
        self.assertEqual(Portao.mensagens[1]["responde_a"], 1)
        texto, erro = self.chamar("canal_anexo", {"sha256": "cd" * 32})
        self.assertTrue(erro)
        self.assertIn("404", texto)

    def test_sem_o_canal_ligado(self):
        with mock.patch.dict(os.environ, {"VVBUILDER_CANAL_URL": ""}):
            texto, erro = self.chamar("canal_ler", {})
        self.assertTrue(erro)
        self.assertIn("não está ligado", texto)


class Perguntar(unittest.TestCase):
    """canal_perguntar (fase 3): pergunta, espera em pedidos curtos e devolve a resposta, ou desiste e deixa aberta."""

    def rodar(self, respostas, args=None, espera_max=600):
        pedidos, fila, relogio = [], list(respostas), [0.0]

        def pedir(metodo, rota, corpo=None, tipo="application/json", timeout=300):
            pedidos.append((metodo, rota, json.loads(corpo) if corpo else None))
            if metodo == "POST":
                return json.dumps({"id": 9, "espera": 31, "espera_max_s": espera_max} if fila[0] != "sem" else
                                  {"id": 9, "espera": None, "motivo": "este passo já fez 2 perguntas com espera"}).encode()
            relogio[0] += 30
            return json.dumps(fila.pop(0)).encode()
        with mock.patch.object(canal_mcp, "_pedir", side_effect=pedir):
            texto = canal_mcp.perguntar(args or {"para": "revisor", "texto": "o achado 2 vale no multi?"}, "/tmp",
                                        dormir=lambda s: None, agora=lambda: relogio[0])
        return texto, pedidos

    def test_espera_a_resposta(self):
        texto, pedidos = self.rodar([{"resposta": None, "status": "running"},
                                     {"resposta": {"id": 11, "de": "revisor", "texto": "Vale, cada acerto conta."}}])
        self.assertIn("Vale, cada acerto conta.", texto)
        self.assertEqual(pedidos[0], ("POST", "perguntas", {"texto": "o achado 2 vale no multi?", "para": "revisor", "esperar": True, "anexos": []}))
        self.assertEqual(pedidos[1][1], "mensagens/9/resposta?espera=30")
        self.assertEqual(len(pedidos), 3)

    def test_sem_espera_ou_sem_resposta_fica_aberta(self):
        texto, _ = self.rodar(["sem"])
        self.assertIn("fica aberta", texto)
        self.assertIn("2 perguntas", texto)
        texto, _ = self.rodar([{"resposta": None, "status": "encerrada"}])
        self.assertIn("não respondeu", texto)
        texto, pedidos = self.rodar([{"resposta": None, "status": "running"}] * 5, espera_max=60)
        self.assertIn("passou do tempo", texto)
        self.assertEqual(len(pedidos), 3)

    def test_ferramenta_no_catalogo(self):
        nomes = [f["name"] for f in canal_mcp.FERRAMENTAS]
        self.assertIn("canal_perguntar", nomes)
        self.assertIn("canal_perguntar", canal_mcp.ACOES)


class Delegar(unittest.TestCase):
    """canal_delegar: a tarefa vai pela mesma rota da pergunta, com delegar, e o diff que volta desce para a pasta."""

    def test_tarefa_e_diff_na_pasta(self):
        patch = b"diff --git a/x.py b/x.py\n"
        sha = hashlib.sha256(patch).hexdigest()
        pedidos, raiz = [], tempfile.mkdtemp()

        def pedir(metodo, rota, corpo=None, tipo="application/json", timeout=300):
            pedidos.append((metodo, rota, json.loads(corpo) if corpo and metodo == "POST" else None))
            if metodo == "POST":
                return json.dumps({"id": 9, "espera": 31, "espera_max_s": 1200}).encode()
            if rota.startswith("anexos/"):
                return patch
            return json.dumps({"resposta": {"id": 12, "de": "coder", "texto": "Testes do carrinho escritos.", "anexos": [sha]}}).encode()
        with mock.patch.object(canal_mcp, "_pedir", side_effect=pedir):
            texto = canal_mcp.ACOES["canal_delegar"]({"para": "coder", "tarefa": "escreva os testes do carrinho"}, raiz)
        self.assertEqual(pedidos[0][2], {"texto": "escreva os testes do carrinho", "para": "coder", "esperar": True, "anexos": [], "delegar": True})
        self.assertIn("Testes do carrinho escritos.", texto)
        self.assertIn("git apply evidencias/midia/tarefa-9.patch", texto)
        with open(os.path.join(raiz, "evidencias", "midia", "tarefa-9.patch"), "rb") as f:
            self.assertEqual(f.read(), patch)

    def test_sem_vaga_nao_delega(self):
        with mock.patch.object(canal_mcp, "_pedir", return_value=json.dumps({"id": 9, "espera": None, "motivo": "sem aninhamento"}).encode()):
            texto = canal_mcp.delegar({"para": "coder", "tarefa": "x"}, "/tmp")
        self.assertIn("não foi delegada (sem aninhamento)", texto)
        self.assertIn("canal_delegar", [f["name"] for f in canal_mcp.FERRAMENTAS])


class Portao2(unittest.TestCase):
    def test_rotas_do_canal(self):
        for rota in ("mensagens", "mensagens?desde=3", "anexos?nome=tela.gif", "anexos/" + "a" * 64, "perguntas",
                     "mensagens/12/resposta?espera=30", "mensagens/12/resposta"):
            self.assertTrue(gateway.CANAL_ROTA.match(rota), rota)
        for rota in ("../jobs", "anexos/xyz", "mensagens/1/apagar", "anexos?nome=a/../../b", "perguntas?x=1", "mensagens/1/resposta?espera=1&x=2"):
            self.assertFalse(gateway.CANAL_ROTA.match(rota), rota)

    def test_o_repasse_escreve_com_o_passo_do_job(self):
        from vvbuilder_worker import main
        pedidos = []
        with mock.patch.object(main, "api_bruto", side_effect=lambda *a, **k: pedidos.append(a) or (200, b"{}", "application/json")), \
                mock.patch.dict(main._passo_do_job, {7: "fix-2"}):
            main.canal_do_portao(7, "POST", "mensagens", json.dumps({"texto": "oi", "passo": "critique-9"}).encode())
            main.canal_do_portao(7, "POST", "anexos?nome=a.gif", GIF)
            main.canal_do_portao(7, "POST", "perguntas", json.dumps({"texto": "?", "para": "revisor", "passo": "plan-1"}).encode())
        self.assertEqual(json.loads(pedidos[0][2])["passo"], "fix-2")
        self.assertEqual((pedidos[2][1], json.loads(pedidos[2][2])["passo"]), ("/canal/7/perguntas", "fix-2"))
        self.assertEqual(pedidos[0][1], "/canal/7/mensagens")
        self.assertEqual(pedidos[1][1], "/canal/7/anexos?nome=a.gif&passo=fix-2")


if __name__ == "__main__":
    unittest.main()


class TesteEditor(unittest.TestCase):
    def test_pedido_sem_comandos(self):
        args = {"operation": "test", "scene": "level.tscn", "revision": "a" * 40}
        with mock.patch.object(canal_mcp, "perguntar") as enviar:
            canal_mcp.solicitar_editor(args, ".")
            enviado = enviar.call_args.args[0]
            self.assertEqual(enviado["para"], "central")
            self.assertEqual(json.loads(enviado["texto"].split(" ", 1)[1]), args)
            for extra in [{"scene": "../fora"}, {"operation": "shell"}, {"cmd": "x"}]:
                with self.assertRaises(ValueError):
                    canal_mcp.solicitar_editor({**args, **extra}, ".")
            enviar.assert_called_once()
