"""O MCP verificar (verificar_mcp.py): os grupos ligados ao que mudou, a porta gerada, o que precisa dos gates fica de fora,
a forma, o pedido pelo nome e a chave do mecanismo só no Coder e no Fixer, com o teto de tempo para o Codex."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

from vvbuilder_worker import mcps, verificar_mcp  # noqa: E402

from test_codigo import repo_com  # noqa: E402

PASSA = ["python3", "-c", "print('ok')"]
FALHA = ["python3", "-c", "import sys; print('linha 1'); print('quebrou em a.py:3'); sys.exit(2)"]


def manifesto(grupos: list[dict], **extra) -> str:
    return json.dumps({"app": {"command": ["true"]}, "test": {"command": PASSA, "grupos": grupos}, **extra})


def chamar(raiz: str, nome: str, args: dict | None = None) -> tuple[str, bool]:
    r = verificar_mcp.responder({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": nome, "arguments": args or {}}}, raiz)
    return r["result"]["content"][0]["text"], bool(r["result"].get("isError"))


class Verificar(unittest.TestCase):
    def setUp(self):
        self.raiz = repo_com({
            "src/a.py": "x = 1\n", "lib/b.py": "y = 2\n",
            "vvbuilder.json": manifesto([
                {"nome": "a", "command": FALHA, "depende": ["src/**"]},
                {"nome": "b", "command": PASSA, "depende": ["lib/**"]},
                {"nome": "porta", "command": ["python3", "-c", "import os; assert os.environ['P'].isdigit()"],
                 "env": {"P": "{{port}}"}, "depende": ["lib/**"]},
                {"nome": "banco", "command": PASSA, "env": {"DB": "{{postgres.url}}"}, "depende": ["lib/**"]},
            ])})

    def test_so_os_grupos_do_que_mudou(self):
        texto, _ = chamar(self.raiz, "verificar")
        self.assertIn("nada mudou", texto)
        with open(os.path.join(self.raiz, "lib/b.py"), "a") as f:
            f.write("z = 3\n")
        texto, erro = chamar(self.raiz, "verificar")
        self.assertFalse(erro)
        self.assertIn("b: passou", texto)
        self.assertIn("porta: passou", texto)
        self.assertIn("banco: pulado, precisa de {{postgres.url}}", texto)
        self.assertNotIn("a", [linha.split(":")[0] for linha in texto.splitlines()])

    def test_falha_traz_o_fim_da_saida(self):
        with open(os.path.join(self.raiz, "src/novo.py"), "w") as f:
            f.write("w = 0\n")
        texto, _ = chamar(self.raiz, "verificar")
        self.assertIn("a: falhou (saiu com 2)", texto)
        self.assertIn("quebrou em a.py:3", texto)

    def test_pelo_nome_e_a_suite(self):
        self.assertIn("b: passou", chamar(self.raiz, "verificar", {"grupos": ["b"]})[0])
        texto, erro = chamar(self.raiz, "verificar", {"grupos": ["x"]})
        self.assertTrue(erro)
        self.assertIn("desconhecido", texto)
        self.assertIn("test: passou", chamar(self.raiz, "verificar", {"tudo": True})[0])
        self.assertIn("- a: `python3", chamar(self.raiz, "grupos")[0])

    def test_forma(self):
        raiz = repo_com({"src/a.py": "x" * 3000 + "\n", "vvbuilder.json": json.dumps(
            {"app": {"command": ["true"]}, "forma": {"tetoKb": 1, "pastas": ["src"], "extensoes": [".py"]}})})
        texto, _ = chamar(raiz, "verificar")
        self.assertIn("forma: falhou", texto)
        self.assertIn("src/a.py", texto)
        self.assertIn("não divide os testes em grupos", texto)

    def test_manifesto_invalido_vira_erro_da_ferramenta(self):
        raiz = repo_com({"vvbuilder.json": "{"})
        texto, erro = chamar(raiz, "verificar")
        self.assertTrue(erro)
        self.assertIn("inválido", texto)


class Mecanismo(unittest.TestCase):
    def test_so_no_coder_e_no_fixer_com_a_chave(self):
        task = {"job": {"id": 7}, "mecanismos": {"verificar": True}}
        self.assertNotIn("verificar", mcps.do_passo({**task, "step": "code", "mecanismos": {}}, ""))
        self.assertNotIn("verificar", mcps.do_passo({**task, "step": "critique"}, ""))
        s = mcps.do_passo({**task, "step": "fix"}, "")["verificar"]
        self.assertTrue(s["env"]["VVBUILDER_VERIFICAR_RAIZ"].endswith("/work/job-7/repo"))
        para = mcps.para("gpt-5", {"verificar": s})["verificar"]
        self.assertEqual(para["timeout_s"], 600)
        self.assertIn("verificar()", mcps.notas(["verificar"], {"verificar": s}))


if __name__ == "__main__":
    unittest.main()
