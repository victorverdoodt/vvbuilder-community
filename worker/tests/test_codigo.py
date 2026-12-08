"""O índice do código (codigo.py) e o MCP codigo (codigo_mcp.py): trechos e símbolos, o índice por blob que só manda o que
falta, as ferramentas na pasta do job, a busca pelo portão com o job do token e a chave do mecanismo.

Sem o tree-sitter (o python dos testes), valem as expressões do mapa; com VVBUILDER_TESTE_TS apontando para um python
com o tree-sitter-language-pack, o teste Arvore roda o mesmo pelo /opt/codigo de mentira.
"""

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from vvbuilder_worker import codigo, codigo_mcp, gateway, mcps  # noqa: E402

PY = """import os


def calcular_frete(cep, peso):
    if peso > 30:
        return 0
    return taxa(cep) * peso


class Carrinho:
    def total(self):
        return calcular_frete(self.cep, self.peso)
"""


def git(args, cwd):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout


def repo_com(arquivos: dict) -> str:
    d = tempfile.mkdtemp()
    for rel, txt in arquivos.items():
        os.makedirs(os.path.dirname(os.path.join(d, rel)) or d, exist_ok=True)
        with open(os.path.join(d, rel), "w", encoding="utf-8") as f:
            f.write(txt)
    git(["init", "-q", "-b", "main"], d)
    git(["add", "-A"], d)
    git(["commit", "-q", "-m", "x"], d)
    return d


class Trechos(unittest.TestCase):
    def test_simbolos_pelas_expressoes_do_mapa(self):
        with mock.patch.object(codigo, "_tags", return_value=None):
            nomes = [(d["nome"], d["inicio"]) for d in codigo.simbolos("loja/frete.py", PY)]
        self.assertEqual(nomes, [("calcular_frete", 4), ("Carrinho", 10), ("total", 11)])

    def test_trechos_cobrem_o_arquivo(self):
        with mock.patch.object(codigo, "_tags", return_value=None):
            ts = codigo.trechos("loja/frete.py", PY)
        self.assertEqual(ts[0]["inicio"], 1)
        self.assertIn("calcular_frete", [t["simbolo"] for t in ts])
        cobertas = {i for t in ts for i in range(t["inicio"], t["fim"] + 1)}
        texto = PY.splitlines()
        self.assertTrue(all(i in cobertas for i, l in enumerate(texto, 1) if l.strip()))

    def test_definicao_grande_vira_janelas(self):
        grande = "def enorme():\n" + "".join(f"    x{i} = {i}\n" for i in range(200))
        with mock.patch.object(codigo, "_tags", return_value=None):
            ts = codigo.trechos("a.py", grande)
        self.assertGreater(len(ts), 2)
        self.assertTrue(all(t["fim"] - t["inicio"] < codigo.JANELA for t in ts))

    def test_fora_do_indice(self):
        for p in ("node_modules/x/a.js", "dist/a.js", "src/a.min.js", "package-lock.json", "imagem.png", "src/types.d.ts"):
            self.assertFalse(codigo.indexavel(p), p)
        for p in ("src/a.ts", "tests/test_a.py", "README.md", "db/001.sql"):
            self.assertTrue(codigo.indexavel(p), p)


class Indice(unittest.TestCase):
    def test_so_manda_os_blobs_que_faltam(self):
        d = repo_com({"loja/frete.py": PY, "README.md": "# Loja\n", "logo.png": "x"})
        tem: set[str] = set()
        chamadas = []

        def api(method, path, body):
            chamadas.append((path, body))
            if path == "/codigo/arquivos":
                return {"pronto": False, "faltam": [b for _, b in body["arquivos"] if b not in tem]}
            if path == "/codigo/trechos":
                tem.update(i["blob"] for i in body["itens"])
            return {}

        with mock.patch.object(codigo, "PY", "/nao/existe"):
            r = codigo.indexar("loja", d, api, lambda m: None)
            self.assertEqual(r["novos"], 2)
            arquivos = dict(chamadas[0][1]["arquivos"])
            self.assertEqual(set(arquivos), {"loja/frete.py", "README.md"})
            enviados = [i for p, b in chamadas if p == "/codigo/trechos" for i in b["itens"]]
            frete = next(i for i in enviados if i["caminho"] == "loja/frete.py")
            self.assertIn("return taxa(cep) * peso", "\n".join(t["texto"] for t in frete["trechos"]))
            self.assertEqual(chamadas[-1], ("/codigo/pronto", {"repo": "loja", "commit": r["commit"]}))

            # O commit seguinte muda um arquivo: só ele é cortado de novo.
            with open(os.path.join(d, "README.md"), "a") as f:
                f.write("Mais.\n")
            git(["commit", "-qam", "y"], d)
            chamadas.clear()
            self.assertEqual(codigo.indexar("loja", d, api, lambda m: None)["novos"], 1)
            self.assertEqual([i["caminho"] for p, b in chamadas if p == "/codigo/trechos" for i in b["itens"]], ["README.md"])

    def test_le_do_git_e_nao_da_pasta(self):
        d = repo_com({"a.py": "def a():\n    return 1\n"})
        with open(os.path.join(d, "a.py"), "w") as f:
            f.write("def mudado():\n    pass\n")
        pares = codigo.arquivos(d)
        cortados = codigo.cortar(d, pares)
        self.assertIn("return 1", cortados[pares[0][1]][0]["texto"])

    def test_pronto_nao_manda_nada(self):
        d = repo_com({"a.py": "x = 1\n"})
        chamadas = []
        codigo.indexar("r", d, lambda m, p, b: chamadas.append(p) or {"pronto": True}, lambda m: None)
        self.assertEqual(chamadas, ["/codigo/arquivos"])


class Ferramentas(unittest.TestCase):
    def setUp(self):
        self.d = repo_com({"loja/frete.py": PY, "loja/pedido.py": "from loja.frete import calcular_frete\n\nvalor = calcular_frete('1', 2)\n"})
        self.patch = mock.patch.object(codigo, "_tags", return_value=None)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()

    def chamar(self, nome, args):
        r = codigo_mcp.responder({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": nome, "arguments": args}}, self.d)
        return r["result"]["content"][0]["text"], r["result"].get("isError", False)

    def test_simbolos(self):
        texto, _ = self.chamar("simbolos", {"caminho": "loja/frete.py"})
        self.assertIn("4-9 definicao calcular_frete", texto)
        self.assertIn("11-12 definicao total", texto)
        texto, _ = self.chamar("simbolos", {"filtro": "calc*"})
        self.assertEqual(texto.splitlines(), ["loja/frete.py:4-9 definicao calcular_frete"])

    def test_definicao_e_referencias(self):
        texto, _ = self.chamar("definicao", {"nome": "calcular_frete"})
        self.assertIn("loja/frete.py:4-", texto)
        self.assertIn("return taxa(cep) * peso", texto)
        texto, _ = self.chamar("referencias", {"nome": "calcular_frete"})
        linhas = texto.splitlines()
        self.assertIn("loja/pedido.py:3: valor = calcular_frete('1', 2)", linhas)
        self.assertNotIn("loja/frete.py:4", " ".join(linhas))  # a definição não é referência

    def test_le_a_pasta_como_esta(self):
        with open(os.path.join(self.d, "loja/novo.py"), "w") as f:
            f.write("def calcular_juros():\n    pass\n")
        self.assertIn("loja/novo.py:1", self.chamar("simbolos", {"filtro": "calcular_*"})[0])

    def test_fora_da_pasta(self):
        texto, erro = self.chamar("simbolos", {"caminho": "../../etc/passwd"})
        self.assertTrue(erro)
        self.assertIn("fora do repositório", texto)

    def test_protocolo(self):
        nomes = [t["name"] for t in codigo_mcp.responder({"id": 1, "method": "tools/list"}, self.d)["result"]["tools"]]
        self.assertEqual(nomes, ["buscar_codigo", "simbolos", "definicao", "referencias"])
        self.assertIsNone(codigo_mcp.responder({"method": "notifications/initialized"}, self.d))

    def test_busca_sem_portao(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("VVBUILDER_CODIGO_URL", None)
            texto, erro = self.chamar("buscar_codigo", {"consulta": "frete"})
        self.assertTrue(erro)

    def test_busca_pelo_portao_com_o_job_do_token(self):
        recebidos = []
        srv = ThreadingHTTPServer(("127.0.0.1", 0), gateway.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        token = gateway.issue(777)

        def buscar(pedido):
            recebidos.append(pedido)
            return {"commit": "abc1234", "aviso": "", "resultados": [
                {"caminho": "loja/frete.py", "inicio": 4, "fim": 9, "simbolo": "calcular_frete", "trecho": "def calcular_frete(cep, peso):"}]}

        try:
            with mock.patch.object(gateway, "buscar_codigo", buscar), \
                    mock.patch.dict(os.environ, {"VVBUILDER_CODIGO_URL": f"http://127.0.0.1:{srv.server_address[1]}/codigo/{token}"}):
                with open(os.path.join(self.d, "loja/frete.py"), "a") as f:
                    f.write("# mudou\n")
                texto, erro = self.chamar("buscar_codigo", {"consulta": "onde o frete é calculado", "n": 3, "job_id": 1})
            self.assertFalse(erro, texto)
            self.assertIn("loja/frete.py:4-9 (calcular_frete) (você mudou este arquivo depois do índice)", texto)
            self.assertEqual(recebidos[0]["job_id"], 777)  # do token, nunca do pedido
            self.assertEqual(recebidos[0]["commit"], git(["rev-parse", "HEAD"], self.d).strip())
            abrir = urllib.request.build_opener(urllib.request.ProxyHandler({})).open
            with self.assertRaises(urllib.error.HTTPError) as e:
                abrir(urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}/codigo/errado", b"{}", method="POST"), timeout=10)
            self.assertEqual(e.exception.code, 401)
        finally:
            srv.shutdown()
            gateway.revoke(777)


class Mecanismo(unittest.TestCase):
    def test_so_com_a_chave(self):
        task = {"job": {"id": 5}, "mecanismos": {}}
        self.assertNotIn("codigo", mcps.do_passo(task, ""))
        s = mcps.do_passo({**task, "mecanismos": {"codigo": True}}, "")["codigo"]
        self.assertTrue(s["env"]["VVBUILDER_CODIGO_RAIZ"].endswith("/work/job-5/repo"))
        # Vale para qualquer modelo, como o oráculo.
        self.assertIn("codigo", mcps.para("claude-sonnet-5-5", {"codigo": s}))
        self.assertIn("buscar_codigo", mcps.notas(["codigo"], {"codigo": s}))

    def test_portao_manda_o_endereco(self):
        self.assertTrue(gateway.sandbox_env(98, "http://gw:8399")["VVBUILDER_CODIGO_URL"].startswith("http://gw:8399/codigo/vvb-"))
        gateway.revoke(98)


TS_PY = os.environ.get("VVBUILDER_TESTE_TS")


@unittest.skipUnless(TS_PY, "VVBUILDER_TESTE_TS: um python com o tree-sitter-language-pack")
class Arvore(unittest.TestCase):
    def test_corte_pelo_tree_sitter(self):
        d = repo_com({"a.ts": "export class A {\n  m(x: number) { return f(x) }\n}\nfunction g() {}\n", "b.py": PY})
        with mock.patch.object(codigo, "PY", TS_PY):
            cortados = codigo.cortar_pela_imagem(d, codigo.arquivos(d))
        simbolos = {t["simbolo"] for ts in cortados.values() for t in ts}
        self.assertTrue({"A", "g", "calcular_frete", "Carrinho"} <= simbolos, simbolos)


if __name__ == "__main__":
    unittest.main()
