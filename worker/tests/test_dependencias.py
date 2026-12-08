"""As pastas de dependências ficam fora do checkpoint e do commit (passo_repo.ignorar_dependencias): o job 520 (vídeo,
09/11) rodou `npm install` num repositório sem .gitignore, o checkpoint de 341 MB passou do CHECKPOINT_MAX e o passo se
perdeu. O que o repositório já versiona segue no diff.

    cd worker && python3 -m unittest discover tests
"""

import os
import subprocess
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import steps
from vvbuilder_worker.passo_repo import ignorar_dependencias


def sh(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout


def grava(repo, nome, texto):
    caminho = os.path.join(repo, nome)
    os.makedirs(os.path.dirname(caminho), exist_ok=True)
    with open(caminho, "w") as f:
        f.write(texto)


class Dependencias(unittest.TestCase):
    def setUp(self):
        self.repo = tempfile.mkdtemp()
        sh(self.repo, "init", "-q", "-b", "main")
        sh(self.repo, "config", "user.email", "t@t")
        sh(self.repo, "config", "user.name", "t")
        grava(self.repo, "vendor/node_modules/fixo.js", "versionado\n")
        sh(self.repo, "add", "-A")
        sh(self.repo, "commit", "-q", "-m", "base")

    def test_checkpoint_sem_as_pastas_de_dependencias(self):
        ignorar_dependencias(self.repo)
        ignorar_dependencias(self.repo)  # a segunda vez não duplica
        with open(os.path.join(self.repo, ".git", "info", "exclude")) as f:
            self.assertEqual(f.read().splitlines().count("node_modules/"), 1)
        grava(self.repo, "kit/filme/node_modules/pacote/index.js", "x\n")
        grava(self.repo, "app/__pycache__/m.pyc", "x\n")
        grava(self.repo, "kit/filme/main.ts", "codigo\n")
        grava(self.repo, "vendor/node_modules/fixo.js", "mudou\n")
        with mock.patch.object(steps, "workdir", return_value=self.repo):
            cp = steps.checkpoint({"step": "code"}, {})
        self.assertIn("kit/filme/main.ts", cp["patch"])
        self.assertIn("vendor/node_modules/fixo.js", cp["patch"])  # versionado: segue no diff
        self.assertNotIn("pacote/index.js", cp["patch"])
        self.assertNotIn("__pycache__", cp["patch"])


    def test_avisa_o_coder_quando_o_gitignore_nao_cobre(self):
        ignorar_dependencias(self.repo)
        self.assertEqual(steps.aviso_dependencias(self.repo), "")  # sem a pasta na árvore, nada a dizer
        grava(self.repo, "kit/filme/node_modules/pacote/index.js", "x\n")
        grava(self.repo, "app/__pycache__/m.pyc", "x\n")
        aviso = steps.aviso_dependencias(self.repo)
        self.assertIn("node_modules/", aviso)
        self.assertNotIn("__pycache__", aviso)  # cache pequeno: não mexe no .gitignore alheio
        grava(self.repo, ".gitignore", "node_modules\n")
        self.assertEqual(steps.aviso_dependencias(self.repo), "")

if __name__ == "__main__":
    unittest.main()
