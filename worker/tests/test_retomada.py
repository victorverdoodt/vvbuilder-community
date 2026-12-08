"""Job retomado noutra máquina com a principal à frente (steps.restore e steps.base_do_item): o trabalho segue sobre a
ponta da principal quando o patch aplica limpo, e o diff do item sai do ponto comum, sem desfazer a principal.

    cd worker && python3 -m unittest discover tests
"""

import os
import subprocess
import tempfile
import unittest

from vvbuilder_worker import steps

ENV = {**os.environ, **steps.GIT_ENV}


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True, env=ENV).stdout


def escreve(repo, nome, texto):
    with open(os.path.join(repo, nome), "w") as f:
        f.write(texto)


class Retomada(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = self.tmp.name
        self.origem = os.path.join(t, "origem.git")
        git("init", "-q", "--bare", "-b", "main", self.origem, cwd=t)
        self.autor = os.path.join(t, "autor")
        git("clone", "-q", self.origem, self.autor, cwd=t)
        escreve(self.autor, "item.txt", "a\n")
        escreve(self.autor, "config.json", "velho\n")
        git("add", "-A", cwd=self.autor)
        git("commit", "-qm", "base", cwd=self.autor)
        git("push", "-q", "origin", "HEAD:main", cwd=self.autor)
        self.base = git("rev-parse", "HEAD", cwd=self.autor).strip()
        # O checkpoint do job: o item mudou item.txt sobre a base.
        escreve(self.autor, "item.txt", "a\nb\n")
        git("add", "-A", cwd=self.autor)
        self.cp = {"base": self.base, "patch": git("diff", "--cached", "--binary", "HEAD", cwd=self.autor), "merge_head": None}
        git("reset", "-q", "--hard", cwd=self.autor)
        self.task = {"job": {"id": 313}, "repo": {"default_branch": "main", "kind": "local"}}

    def principal_anda(self, nome, texto):
        escreve(self.autor, nome, texto)
        git("commit", "-qam", f"main muda {nome}", cwd=self.autor)
        git("push", "-q", "origin", "HEAD:main", cwd=self.autor)
        return git("rev-parse", "HEAD", cwd=self.autor).strip()

    def retoma(self):
        repo = os.path.join(self.tmp.name, "repo")
        git("clone", "-q", "--branch", "main", self.origem, repo, cwd=self.tmp.name)
        git("checkout", "-q", "-b", "vvbuilder/job-313", cwd=repo)
        steps.restore(repo, self.cp, self.task)
        return repo

    def test_segue_sobre_a_ponta_da_principal(self):
        ponta = self.principal_anda("config.json", "novo\n")
        repo = self.retoma()
        self.assertEqual(git("rev-parse", "HEAD", cwd=repo).strip(), ponta)
        self.assertEqual(open(os.path.join(repo, "config.json")).read(), "novo\n")
        diff = git("diff", "--cached", "--name-only", steps.base_do_item(self.task, repo), cwd=repo)
        self.assertEqual(diff.split(), ["item.txt"])

    def test_patch_que_nao_aplica_fica_na_base_e_o_diff_nao_desfaz_a_principal(self):
        self.principal_anda("config.json", "novo\n")
        self.principal_anda("item.txt", "x\n")
        repo = self.retoma()
        self.assertEqual(git("rev-parse", "HEAD", cwd=repo).strip(), self.base)
        self.assertEqual(open(os.path.join(repo, "item.txt")).read(), "a\nb\n")
        # Contra a ponta da principal o diff "desfaria" o config.json; do ponto comum, é só o item.
        self.assertIn("config.json", git("diff", "--cached", "--name-only", "origin/main", cwd=repo).split())
        self.assertEqual(git("diff", "--cached", "--name-only", steps.base_do_item(self.task, repo), cwd=repo).split(), ["item.txt"])

    def test_principal_parada_nada_muda(self):
        repo = self.retoma()
        self.assertEqual(git("rev-parse", "HEAD", cwd=repo).strip(), self.base)
        self.assertEqual(steps.base_do_item(self.task, repo), self.base)



class CheckpointQueNaoAplica(unittest.TestCase):
    """A base do checkpoint não está na origem (um commit só da pasta antiga) e o patch não aplica sobre a principal."""

    setUp_retomada, retoma = Retomada.setUp, Retomada.retoma

    def setUp(self):
        self.setUp_retomada()
        self.cp = {**self.cp, "base": "0" * 40, "patch": self.cp["patch"].replace("item.txt", "sumiu.txt")}

    def test_do_proprio_job_falha_como_antes(self):
        self.task = {**self.task, "step": "code"}
        with self.assertRaisesRegex(RuntimeError, "o checkpoint não aplicou"):
            self.retoma()

    def test_herdado_da_tentativa_anterior_parte_da_principal(self):
        self.task = {**self.task, "step": "code"}
        self.cp["task_key"] = "herdado:fix-2"
        repo = self.retoma()
        self.assertEqual(git("rev-parse", "HEAD", cwd=repo).strip(), self.base)
        self.assertEqual(git("rev-parse", "--abbrev-ref", "HEAD", cwd=repo).strip(), "vvbuilder/job-313")
        self.assertEqual(git("status", "--porcelain", cwd=repo), "")

    def test_no_plano_tambem_parte_do_zero(self):
        self.task = {**self.task, "step": "plan"}
        repo = self.retoma()
        self.assertEqual(git("status", "--porcelain", cwd=repo), "")


if __name__ == "__main__":
    unittest.main()
