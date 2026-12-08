"""O ciclo curto do Fixer (ciclo_curto.py): os testes ligados ao que ele corrige, a suíte inteira só no fim."""

import json
import os
import subprocess
import tempfile
import unittest

from vvbuilder_worker import ciclo_curto, manifest
from vvbuilder_worker.steps import git


class CicloCurto(unittest.TestCase):
    def setUp(self):
        self.repo = tempfile.mkdtemp()
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        subprocess.run(["git", "-C", self.repo, "commit", "-q", "--allow-empty", "-m", "base", "--no-verify"], check=True,
                       env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})
        with open(os.path.join(self.repo, "vvbuilder.json"), "w") as f:
            json.dump({"app": {"command": ["true"]}, "test": {"command": ["pytest"], "grupos": [
            {"nome": "m1-ram", "command": ["python3", "-m", "pytest", "tests/test_m1.py"], "depende": ["src/m1/*", "tests/test_m1.py"]},
            {"nome": "m2-clone", "command": ["python3", "-m", "pytest", "tests/test_m2.py"], "depende": ["src/m2/*"],
             "env": {"DB": "{{postgres.url}}"}}]}}, f)

    def grupos(self):
        return manifest.load(self.repo).grupos

    def test_grupo_do_arquivo_citado_no_achado(self):
        t = ciclo_curto.bloco(self.repo, "- src/m2/clone.c:41: o clone segue o jogador", ["src/m1/ram.c", "src/m2/clone.c"], self.grupos())
        self.assertIn("m2-clone", t)
        self.assertNotIn("m1-ram", t)
        self.assertIn("das falhas", t)
        self.assertIn("precisa de DB", t)
        self.assertIn("suíte inteira, uma vez, no fim", t)

    def test_sem_citado_vale_o_diff(self):
        t = ciclo_curto.bloco(self.repo, "o teste falhou", ["src/m1/ram.c"], self.grupos())
        self.assertIn("m1-ram", t)
        self.assertIn("que o item mudou", t)

    def test_sem_grupos_cita_os_arquivos_de_teste(self):
        t = ciclo_curto.bloco(self.repo, "FAILED tests/test_m3.py::test_x - assert 1 == 2\n em https://x.io/a.py", [], [])
        self.assertIn("tests/test_m3.py", t)
        self.assertNotIn("x.io", t)

    def test_prompt_sem_marcador_fica_igual(self):
        self.assertEqual(ciclo_curto.com_ciclo_curto("sem", self.repo, "", git, self.grupos), "sem")
        t = ciclo_curto.com_ciclo_curto("Ciclo curto:\n{{ciclo_curto}}", self.repo, "src/m1/ram.c:3 quebrou", git, self.grupos)
        self.assertIn("m1-ram", t)
        self.assertNotIn("{{", t)


if __name__ == "__main__":
    unittest.main()
