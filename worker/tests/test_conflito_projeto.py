"""Conflito de um item de projeto resolvido no PR: o Revisor lê só os arquivos que os dois lados mudaram, e o Coder não
roda quando o merge da principal entrou sem marcador.

    cd worker && python3 -m unittest discover tests
"""

import os
import subprocess
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import steps

ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def sh(repo, *args, check=True):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=check, env=ENV).stdout


def grava(repo, nome, texto):
    with open(os.path.join(repo, nome), "w") as f:
        f.write(texto)


class Conflito(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.repo = r = self.dir.name
        sh(r, "init", "-q", "-b", "main")
        for n in ("doc.md", "item.js", "outro.js"):
            grava(r, n, "base\n")
        sh(r, "add", "-A")
        sh(r, "commit", "-q", "-m", "base")
        # A branch do PR do item: mexe na doc e no código dele.
        sh(r, "checkout", "-q", "-b", "vvbuilder/job-283")
        grava(r, "doc.md", "do item\n")
        grava(r, "item.js", "item\n")
        sh(r, "commit", "-qam", "item")
        # Outro item entrou antes na main: mexeu na mesma doc e em outro arquivo.
        sh(r, "checkout", "-q", "main")
        grava(r, "doc.md", "do outro\n")
        grava(r, "outro.js", "outro\n")
        sh(r, "commit", "-qam", "outro")
        sh(r, "checkout", "-q", "vvbuilder/job-283")
        sh(r, "merge", "--no-ff", "--no-commit", "main", check=False)
        self.task = {"key": "critique", "step": "critique", "prompt": "Revise:\n{{diff}}", "so_conflito": True,
                     "reviewer": {"agent": "codex"}, "job": {"id": 286, "agent": "opencode", "issue": "x"}, "repo": {"default_branch": "main"}}

    def tearDown(self):
        self.dir.cleanup()

    def test_arquivos_dos_dois_lados(self):
        self.assertEqual(steps.arquivos_em_conflito(self.repo, "main"), ["doc.md"])

    def test_revisor_le_so_o_que_o_conflito_mexeu(self):
        grava(self.repo, "doc.md", "do item\ndo outro\n")
        seen = {}

        def agent(*a, **kw):
            seen["prompt"] = a[1]
            return 0, '```json\n{"veredito": "aprovar", "resumo": "ok", "achados": []}\n```'

        with mock.patch.object(steps, "workdir", return_value=self.repo), mock.patch.object(steps, "base_ref", return_value="main"), \
                mock.patch.object(steps, "audit"), mock.patch.object(steps, "run_agent", side_effect=agent):
            out = steps.step_critique(self.task, lambda _: None)
        self.assertEqual(out["veredito"], "aprovar")
        self.assertIn("doc.md", seen["prompt"])
        self.assertIn("Resolução de conflito", seen["prompt"])
        self.assertNotIn("item.js", seen["prompt"].split("principal mudaram:")[1].split(".)")[1])

    def test_coder_nao_roda_sem_marcador(self):
        grava(self.repo, "doc.md", "do item\ndo outro\n")
        task = {**self.task, "key": "code", "step": "code", "prompt": "resolva"}
        with mock.patch.object(steps, "workdir", return_value=self.repo), mock.patch.object(steps, "audit"), \
                mock.patch.object(steps, "run_agent", side_effect=AssertionError("o Coder não devia rodar")), \
                mock.patch.object(steps, "base_ref", return_value="main"), \
                mock.patch.object(steps.entrada, "guarda", return_value=[]), mock.patch.object(steps.entrada, "local", return_value=None), \
                mock.patch.object(steps.entrada, "arquivos", return_value=[]):
            out = steps.step_code(task, lambda _: None, lambda *a: None)
        self.assertIn("nada a resolver", out["summary"])

    def test_coder_roda_com_marcador(self):
        task = {**self.task, "key": "code", "step": "code", "prompt": "resolva"}
        with mock.patch.object(steps, "workdir", return_value=self.repo), mock.patch.object(steps, "audit"), \
                mock.patch.object(steps, "run_agent", side_effect=RuntimeError("rodou")), \
                mock.patch.object(steps, "mcp_server", return_value=None), mock.patch.object(steps, "mcp_externos", return_value=None), \
                mock.patch.object(steps, "com_entrada", side_effect=lambda p, t: p), mock.patch.object(steps, "with_gates", side_effect=lambda p, t, r: p):
            with self.assertRaisesRegex(RuntimeError, "rodou"):
                steps.step_code(task, lambda _: None, lambda *a: None)


if __name__ == "__main__":
    unittest.main()
