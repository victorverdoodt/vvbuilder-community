"""Job em andamento com a principal à frente (steps.atualizar_da_principal): antes do code, do fix e dos gates, o
trabalho da pasta (sem commit) vai para a ponta da principal quando aplica limpo; senão fica na base dele.

    cd worker && python3 -m unittest discover tests
"""

import os
import subprocess
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import steps

ENV = {**os.environ, **steps.GIT_ENV}


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True, env=ENV).stdout


def escreve(repo, nome, texto):
    with open(os.path.join(repo, nome), "w") as f:
        f.write(texto)


def le(repo, nome):
    with open(os.path.join(repo, nome)) as f:
        return f.read()


class PrincipalNoJob(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = self.tmp.name
        patcher = mock.patch.object(steps, "DATA", t)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.makedirs(os.path.join(t, "repos"))
        self.origem = os.path.join(t, "repos", "dw3.git")
        git("init", "-q", "--bare", "-b", "main", self.origem, cwd=t)
        self.autor = os.path.join(t, "autor")
        git("clone", "-q", self.origem, self.autor, cwd=t)
        escreve(self.autor, "item.txt", "a\n")
        escreve(self.autor, "test_skeleton.py", "quebrado\n")
        git("add", "-A", cwd=self.autor)
        git("commit", "-qm", "base", cwd=self.autor)
        git("push", "-q", "origin", "HEAD:main", cwd=self.autor)
        self.base = git("rev-parse", "HEAD", cwd=self.autor).strip()
        self.task = {"step": "gates", "job": {"id": 316}, "repo": {"name": "dw3", "default_branch": "main", "kind": "local"}}
        self.repo = steps.workdir(self.task)
        # O trabalho do job, sem commit: um arquivo mudado e um novo.
        escreve(self.repo, "item.txt", "a\nb\n")
        escreve(self.repo, "novo.txt", "n\n")
        self.logs = []

    def principal_anda(self, nome, texto):
        escreve(self.autor, nome, texto)
        git("commit", "-qam", f"main muda {nome}", cwd=self.autor)
        git("push", "-q", "origin", "HEAD:main", cwd=self.autor)
        return git("rev-parse", "HEAD", cwd=self.autor).strip()

    def atualiza(self):
        return steps.atualizar_da_principal(self.task, self.logs.append)

    def test_o_trabalho_segue_sobre_a_ponta_da_principal(self):
        ponta = self.principal_anda("test_skeleton.py", "corrigido\n")
        self.assertTrue(self.atualiza())
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.repo).strip(), ponta)
        self.assertEqual(le(self.repo, "test_skeleton.py"), "corrigido\n")
        self.assertEqual(le(self.repo, "item.txt"), "a\nb\n")
        self.assertEqual(le(self.repo, "novo.txt"), "n\n")
        self.assertEqual(git("rev-parse", "--abbrev-ref", "HEAD", cwd=self.repo).strip(), "vvbuilder/job-316")
        diff = git("diff", "--cached", "--name-only", steps.base_do_item(self.task, self.repo), cwd=self.repo)
        self.assertEqual(sorted(diff.split()), ["item.txt", "novo.txt"])
        self.assertTrue(any("a principal andou" in l for l in self.logs))

    def test_trabalho_que_conflita_vai_em_tres_vias_sobre_a_principal(self):
        """DW3, job 471: o #99 mudou os mesmos arquivos e o job seguia na base velha até a entrega."""
        ponta = self.principal_anda("item.txt", "x\n")
        self.assertTrue(self.atualiza())
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.repo).strip(), ponta)
        item = le(self.repo, "item.txt")
        self.assertIn("<<<<<<<", item)
        self.assertIn("x", item)
        self.assertIn("b", item)
        self.assertEqual(le(self.repo, "novo.txt"), "n\n")
        self.assertEqual(git("diff", "--name-only", "--diff-filter=U", cwd=self.repo).strip(), "")
        self.assertTrue(any("três vias" in l and "item.txt" in l for l in self.logs))
        arquivos, info = steps.conflitos_pendentes(self.repo)
        self.assertEqual(arquivos, ["item.txt"])
        self.assertEqual((info["de"], info["para"]), (self.base, ponta))
        self.assertIn("item.txt", steps.aviso_conflito(arquivos, info))
        # A próxima volta com a principal parada não mexe; resolvido o conflito, o registro sai.
        self.assertFalse(self.atualiza())
        escreve(self.repo, "item.txt", "x\nb\n")
        self.assertEqual(steps.conflitos_pendentes(self.repo)[0], [])
        self.assertIsNone(steps.conflitos_pendentes(self.repo))

    def test_os_gates_param_no_conflito_com_a_principal(self):
        self.principal_anda("item.txt", "x\n")
        self.atualiza()
        with mock.patch.object(steps, "project_of", return_value={}), mock.patch.object(steps, "run") as run, \
                mock.patch.object(steps, "audit"):
            r = steps._step_gates(self.task, self.logs.append, lambda *a: None)
        run.assert_not_called()
        self.assertFalse(r["ok"])
        self.assertIn("item.txt", r["gates"]["merge_conflicts"]["output"])

    def test_binario_em_conflito_fica_na_base(self):
        """Sem marcador, o add gravaria a versão da principal e a mudança do job sumiria."""
        with open(os.path.join(self.autor, "img.png"), "wb") as f:
            f.write(b"\x89PNG\x00base")
        git("add", "img.png", cwd=self.autor)
        git("commit", "-qm", "img", cwd=self.autor)
        git("push", "-q", "origin", "HEAD:main", cwd=self.autor)
        git("fetch", "-q", "origin", cwd=self.repo)
        git("reset", "-q", "--keep", "origin/main", cwd=self.repo)
        inicio = git("rev-parse", "HEAD", cwd=self.repo).strip()
        with open(os.path.join(self.repo, "img.png"), "wb") as f:
            f.write(b"\x89PNG\x00job")
        with open(os.path.join(self.autor, "img.png"), "wb") as f:
            f.write(b"\x89PNG\x00main")
        git("commit", "-qam", "main muda img", cwd=self.autor)
        git("push", "-q", "origin", "HEAD:main", cwd=self.autor)
        self.assertFalse(self.atualiza())
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.repo).strip(), inicio)
        with open(os.path.join(self.repo, "img.png"), "rb") as f:
            self.assertEqual(f.read(), b"\x89PNG\x00job")
        self.assertIsNone(steps.conflitos_pendentes(self.repo))

    def test_trabalho_que_nem_em_tres_vias_entra_fica_na_base(self):
        git("rm", "-q", "item.txt", cwd=self.autor)
        git("commit", "-qm", "main apaga item.txt", cwd=self.autor)
        git("push", "-q", "origin", "HEAD:main", cwd=self.autor)
        self.assertFalse(self.atualiza())
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.repo).strip(), self.base)
        self.assertEqual(le(self.repo, "item.txt"), "a\nb\n")
        self.assertEqual(le(self.repo, "novo.txt"), "n\n")
        self.assertTrue(any("não aplica" in l for l in self.logs))
        self.assertIsNone(steps.conflitos_pendentes(self.repo))

    def test_principal_parada_nada_muda(self):
        self.assertFalse(self.atualiza())
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.repo).strip(), self.base)
        self.assertEqual(le(self.repo, "item.txt"), "a\nb\n")

    def test_branch_com_commits_proprios_nao_muda(self):
        git("add", "-A", cwd=self.repo)
        git("commit", "-qm", "commit da continuação", cwd=self.repo)
        proprio = git("rev-parse", "HEAD", cwd=self.repo).strip()
        self.principal_anda("test_skeleton.py", "corrigido\n")
        self.assertFalse(self.atualiza())
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.repo).strip(), proprio)

    def test_o_revisor_nao_muda_a_base(self):
        self.principal_anda("test_skeleton.py", "corrigido\n")
        self.task["step"] = "critique"
        self.assertFalse(self.atualiza())
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.repo).strip(), self.base)


if __name__ == "__main__":
    unittest.main()
