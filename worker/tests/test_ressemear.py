"""Ressemear antes dos gates (DW3, 04/11: o 388 e o 390 semearam o /build-cache antes do preparo com as variantes de GPU
ficar pronto e compilaram tudo a frio nos gates, 17 min cada): a semente velha é trocada pela geração nova, e os arquivos
do job que diferem da fonte dela ficam com a data de agora (preparo.semear com antes_dos_gates).

    cd worker && python3 -m unittest tests.test_ressemear
"""

import os
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from vvbuilder_worker import preparo, sandbox

ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def sh(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True, env=ENV).stdout.strip()


def grava(p, texto):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        f.write(texto)


class Ressemear(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.data = d.name
        self.ps = [mock.patch.object(preparo, "DATA", self.data), mock.patch.object(sandbox, "DATA", self.data)]
        for p in self.ps:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in self.ps])
        self.task = {"repo": {"name": "dw3"}, "job": {"id": 388}}
        self.base = os.path.join(self.data, preparo.sub_pronto("dw3"))
        # O repositório do job: a.c e b.c da principal; o job muda o b.c e cria o c.c.
        self.repo = os.path.join(self.data, "work", "job-388", "repo")
        os.makedirs(self.repo)
        sh(self.repo, "init", "-q", "-b", "main")
        grava(os.path.join(self.repo, "a.c"), "a\n")
        grava(os.path.join(self.repo, "b.c"), "b\n")
        sh(self.repo, "add", "-A")
        sh(self.repo, "commit", "-qm", "base")
        self.principal = sh(self.repo, "rev-parse", "HEAD")
        grava(os.path.join(self.repo, "b.c"), "b do job\n")
        grava(os.path.join(self.repo, "c.c"), "c\n")
        velho = time.time() - 3600
        for n in ("a.c", "b.c", "c.c"):
            os.utime(os.path.join(self.repo, n), (velho, velho))
        self.geracao("gen-a", "sem gpu")
        self.preparo = {"itens": ["build"], "semear": ["build"]}

    def geracao(self, gen, texto, commit=None):
        grava(os.path.join(self.base, gen, "obj.txt"), texto)
        if commit:
            grava(os.path.join(self.base, f".{gen}.commit"), commit)
        link = os.path.join(self.base, "build")
        if os.path.lexists(link):
            os.remove(link)
        os.symlink(gen, link)

    def semear(self, **kw):
        logs = []
        return preparo.semear(self.task, self.preparo, logs.append, **kw), logs

    def copia(self):
        return open(os.path.join(sandbox.build_cache_dir(388), "build", "obj.txt")).read()

    def test_geracao_nova_troca_a_semente_antes_dos_gates(self):
        self.assertEqual(self.semear()[0], ["build"])
        self.geracao("gen-b", "com gpu", commit=self.principal)
        # Num passo de agente, a semente do job fica.
        self.assertEqual(self.semear()[0], [])
        self.assertEqual(self.copia(), "sem gpu")
        feitos, logs = self.semear(antes_dos_gates=True, repo_dir=self.repo)
        self.assertEqual(feitos, ["build"])
        self.assertEqual(self.copia(), "com gpu")
        self.assertTrue(any("ressemeado antes dos gates com gen-b" in l and "gen-a" in l for l in logs), logs)
        # O que o job mudou (b.c) e criou (c.c) fica mais novo que a geração; o a.c, igual à fonte dela, fica como estava.
        agora = time.time() - 60
        self.assertGreater(os.path.getmtime(os.path.join(self.repo, "b.c")), agora)
        self.assertGreater(os.path.getmtime(os.path.join(self.repo, "c.c")), agora)
        self.assertLess(os.path.getmtime(os.path.join(self.repo, "a.c")), agora)
        # A mesma geração não ressemeia de novo.
        self.assertEqual(self.semear(antes_dos_gates=True, repo_dir=self.repo)[0], [])

    def test_sem_o_commit_da_geracao_toca_todos_os_arquivos(self):
        self.semear()
        self.geracao("gen-b", "com gpu")
        self.assertEqual(self.semear(antes_dos_gates=True, repo_dir=self.repo)[0], ["build"])
        agora = time.time() - 60
        self.assertGreater(os.path.getmtime(os.path.join(self.repo, "a.c")), agora)

    def test_mesma_geracao_fica_com_a_build_do_job(self):
        self.semear()
        with open(os.path.join(sandbox.build_cache_dir(388), "build", "obj.txt"), "w") as f:
            f.write("do job")
        self.assertEqual(self.semear(antes_dos_gates=True, repo_dir=self.repo)[0], [])
        self.assertEqual(self.copia(), "do job")

    def test_git_que_nao_responde_mantem_a_semente(self):
        self.semear()
        self.geracao("gen-b", "com gpu")
        feitos, logs = self.semear(antes_dos_gates=True, repo_dir=os.path.join(self.data, "nao-e-repo"))
        self.assertEqual(feitos, [])
        self.assertEqual(self.copia(), "sem gpu")
        self.assertTrue(any("não ressemeei" in l for l in logs))


if __name__ == "__main__":
    unittest.main()
