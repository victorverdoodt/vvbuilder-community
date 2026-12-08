"""O que os gates gravam nos arquivos versionados volta ao que o agente deixou (gravados_gates.py). Regressão do DW3
(job 314): a recomp dos gates regravou o slus01436.json e o evidencias/recomp.json, e o Revisor barrou por escopo.

    cd worker && python3 -m unittest discover tests
"""

import json
import os
import pathlib
import subprocess
import tempfile
import unittest

from vvbuilder_worker import gravados_gates


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout


class Desfazer(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        r = self.repo = self.d.name
        git(r, "init", "-q", "-b", "main")
        git(r, "config", "user.email", "t@t")
        git(r, "config", "user.name", "t")
        for nome, texto in {"slus01436.json": "{}", "evidencias/recomp.json": '{"sha": "x86"}', "spec.json": "1",
                            ".gitignore": "build/\n", "src/a.c": "int a;"}.items():
            p = pathlib.Path(r, nome)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(texto)
        git(r, "add", "-A")
        git(r, "commit", "-q", "-m", "base")
        pathlib.Path(r, "src/a.c").write_text("int a = 1;")  # o trabalho do agente, fora do índice
        pathlib.Path(r, "src/b.c").write_text("int b;")

    def tearDown(self):
        self.d.cleanup()

    def ler(self, nome):
        return pathlib.Path(self.repo, nome).read_text()

    def test_volta_o_que_os_gates_gravaram_e_fica_o_do_agente(self):
        indice = git(self.repo, "status", "--porcelain")
        antes = gravados_gates.foto(self.repo)
        r = self.repo
        pathlib.Path(r, "slus01436.json").write_text('{"arm64": 1}')
        pathlib.Path(r, "evidencias/recomp.json").unlink()
        pathlib.Path(r, "gerado.txt").write_text("novo")
        pathlib.Path(r, "build").mkdir()
        pathlib.Path(r, "build/o.bin").write_text("ignorado")
        linhas = []
        feitos = gravados_gates.desfazer(r, antes, linhas.append)
        self.assertEqual(sorted(feitos), ["evidencias/recomp.json", "gerado.txt", "slus01436.json"])
        self.assertEqual((self.ler("slus01436.json"), self.ler("evidencias/recomp.json")), ("{}", '{"sha": "x86"}'))
        self.assertFalse(os.path.exists(os.path.join(r, "gerado.txt")))
        self.assertTrue(os.path.exists(os.path.join(r, "build/o.bin")))  # ignorado pelo .gitignore: fica
        self.assertEqual((self.ler("src/a.c"), self.ler("src/b.c")), ("int a = 1;", "int b;"))
        self.assertEqual(git(r, "status", "--porcelain"), indice)  # o índice do repositório não mudou
        self.assertIn("voltaram ao que o agente deixou", linhas[0])

    def test_gates_gravam_fica(self):
        pathlib.Path(self.repo, "vvbuilder.json").write_text(json.dumps({"app": {"command": ["x"]}, "gates_gravam": ["spec.json"]}))
        antes = gravados_gates.foto(self.repo)
        pathlib.Path(self.repo, "spec.json").write_text("2")
        pathlib.Path(self.repo, "slus01436.json").write_text("mudou")
        self.assertEqual(gravados_gates.desfazer(self.repo, antes, lambda _: None), ["slus01436.json"])
        self.assertEqual(self.ler("spec.json"), "2")

    def test_nada_mudou(self):
        antes = gravados_gates.foto(self.repo)
        self.assertEqual(gravados_gates.desfazer(self.repo, antes, lambda _: None), [])
        self.assertEqual(gravados_gates.desfazer(self.repo, None, lambda _: None), [])


if __name__ == "__main__":
    unittest.main()
