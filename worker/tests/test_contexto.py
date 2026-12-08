"""O mecanismo contexto: as linhas que as falhas citam no prompt do Fixer (trechos.py), com a pilha de caminho absoluto
virando relativa e a função inteira em volta, e o diff com a função inteira para o Revisor (revisao.com_funcoes)."""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from vvbuilder_worker import mecanismos, revisao, trechos  # noqa: E402

CODIGO = "import os\n\n\ndef dividir(a, b):\n    c = a\n    return c / b\n\n\ndef outra():\n    pass\n"


class TrechosDaFalha(unittest.TestCase):
    def setUp(self):
        self.repo = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.repo, "app"))
        os.makedirs(os.path.join(self.repo, "tests"))
        with open(os.path.join(self.repo, "app", "conta.py"), "w") as f:
            f.write(CODIGO)
        with open(os.path.join(self.repo, "tests", "test_conta.py"), "w") as f:
            f.write("\n".join(f"linha {i}" for i in range(1, 40)))

    FALHA = ('Traceback (most recent call last):\n  File "/work/job-3/repo/tests/test_conta.py", line 20, in test_x\n'
             '  File "/work/job-3/repo/app/conta.py", line 6, in dividir\n  File "/usr/lib/python3.13/json/__init__.py", line 3\n'
             "ZeroDivisionError\n   at Conta.Dividir() in /src/app/conta.py:line 5\n")

    def test_pilha_vira_caminho_do_repositorio_com_a_funcao(self):
        citadas = trechos.citacoes_das_falhas(self.repo, self.FALHA).splitlines()
        self.assertEqual(citadas[0], "tests/test_conta.py:20")
        self.assertTrue(citadas[1].startswith("app/conta.py:4-"), citadas)
        self.assertFalse(any("json" in c for c in citadas))

    def test_no_prompt_so_com_a_chave(self):
        prompt = "Falhas:\nx\n\n{{trechos_falha}}\n\nCiclo"
        com = trechos.com_trechos_da_falha(prompt, self.repo, self.FALHA, True)
        self.assertIn("Linhas que as falhas citam", com)
        self.assertIn("return c / b", com)
        self.assertIn("linha 20", com)
        sem = trechos.com_trechos_da_falha(prompt, self.repo, self.FALHA, False)
        self.assertNotIn("{{trechos_falha}}", sem)
        self.assertNotIn("Linhas que", sem)

    def test_mecanismo_desligado_por_padrao(self):
        self.assertFalse(mecanismos.ligado({}, "contexto"))
        self.assertTrue(mecanismos.ligado({"mecanismos": {"contexto": True}}, "contexto"))


class DiffComFuncoes(unittest.TestCase):
    def test_largo_so_quando_cabe(self):
        self.assertEqual(revisao.com_funcoes("d" * 100, lambda: "l" * 250), "l" * 250)
        self.assertEqual(revisao.com_funcoes("d" * 100, lambda: "l" * 400), "d" * 100)
        self.assertEqual(revisao.com_funcoes("", lambda: "l"), "")

        def falha():
            raise RuntimeError("git")
        self.assertEqual(revisao.com_funcoes("d", falha), "d")


if __name__ == "__main__":
    unittest.main()
