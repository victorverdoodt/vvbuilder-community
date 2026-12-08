"""Passo no tempo máximo (jobs 351, 352 e 358 do DW3): o agente morto com -9 depois das continuações não joga fora o
que fez. O plano segue com o que o Planner escreveu e devolve a pasta herdada; o código segue para os gates.

    cd worker && python3 -m unittest discover tests
"""

import os
import signal
import subprocess
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import steps

ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def sh(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True, env=ENV).stdout


def grava(repo, nome, texto):
    with open(os.path.join(repo, nome), "w") as f:
        f.write(texto)


def le(repo, nome):
    with open(os.path.join(repo, nome)) as f:
        return f.read()


class PlanoNoTempo(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.repo = r = self.dir.name
        sh(r, "init", "-q", "-b", "main")
        grava(r, "a.c", "base\n")
        sh(r, "add", "-A")
        sh(r, "commit", "-q", "-m", "base")
        # O que a tentativa anterior do item deixou (o checkpoint herdado): um arquivo mudado e um novo.
        grava(r, "a.c", "da tentativa anterior\n")
        grava(r, "novo.c", "novo\n")
        self.task = {"key": "plan", "step": "plan", "prompt": "Planeje", "job": {"id": 358, "agent": "claude", "issue": "x"}}

    def tearDown(self):
        self.dir.cleanup()

    def plano(self, resposta):
        def agente(*a, **kw):
            grava(self.repo, "a.c", "o Planner mexeu\n")
            grava(self.repo, "lixo.txt", "x\n")
            return resposta

        with mock.patch.object(steps, "workdir", return_value=self.repo), mock.patch.object(steps, "audit"), \
                mock.patch.object(steps, "mcp_server", return_value=None), mock.patch.object(steps, "mcp_externos", return_value=None), \
                mock.patch.object(steps, "run_agent", side_effect=agente):
            return steps.step_plan(self.task, lambda _: None)

    def test_plano_parcial_segue_e_a_pasta_herdada_volta(self):
        out = self.plano((-signal.SIGKILL, "1. ler a RAM\n2. "))
        self.assertIn("1. ler a RAM", out["plan"])
        self.assertIn("tempo máximo", out["plan"])
        self.assertEqual(le(self.repo, "a.c"), "da tentativa anterior\n")
        self.assertEqual(le(self.repo, "novo.c"), "novo\n")
        self.assertFalse(os.path.exists(os.path.join(self.repo, "lixo.txt")))

    def test_sem_plano_escrito_falha_dizendo_o_tempo(self):
        with self.assertRaisesRegex(RuntimeError, "saiu com -9 no plano .tempo esgotado"):
            self.plano((-signal.SIGKILL, "  "))

    def test_plano_normal_tambem_devolve_a_pasta(self):
        out = self.plano((0, "plano"))
        self.assertEqual(out["plan"], "plano")
        self.assertEqual(le(self.repo, "a.c"), "da tentativa anterior\n")


class CodigoNoTempo(unittest.TestCase):
    setUp, tearDown = PlanoNoTempo.setUp, PlanoNoTempo.tearDown

    def codigo(self, resposta):
        def agente(*a, **kw):
            grava(self.repo, "a.c", "o Coder mexeu\n")
            return resposta

        task = {**self.task, "key": "code", "step": "code", "job": {"id": 351, "agent": "claude", "issue": "x"}}
        enviados = []
        with mock.patch.object(steps, "workdir", return_value=self.repo), mock.patch.object(steps, "audit"), \
                mock.patch.object(steps, "mcp_server", return_value=None), mock.patch.object(steps, "mcp_externos", return_value=None), \
                mock.patch.object(steps, "run_agent", side_effect=agente), mock.patch.object(steps, "base_ref", return_value="main"), \
                mock.patch.object(steps, "com_entrada", side_effect=lambda p, t: p), mock.patch.object(steps, "with_gates", side_effect=lambda p, t, r: p), \
                mock.patch.object(steps.entrada, "guarda", return_value=[]), mock.patch.object(steps.caderno, "receber"), \
                mock.patch.object(steps.caderno, "podar"), mock.patch.object(steps.caderno, "enviar"):
            return steps.step_code(task, lambda _: None, lambda *a: enviados.append(a[0])), enviados

    def test_o_passo_termina_com_o_que_mudou(self):
        out, enviados = self.codigo((-signal.SIGKILL, "li o HP"))
        self.assertTrue(out["tempo_esgotado"])
        self.assertIn("tempo máximo", out["summary"])
        self.assertIn("a.c", out["diffstat"])
        self.assertEqual(out["roundFiles"], ["a.c"])  # a esteira nova fix_exige_diff confere a rodada por estes
        self.assertIn("code.patch", enviados)
        self.assertEqual(le(self.repo, "a.c"), "o Coder mexeu\n")

    def test_outra_saida_ainda_falha(self):
        with self.assertRaisesRegex(RuntimeError, "saiu com 2"):
            self.codigo((2, ""))


if __name__ == "__main__":
    unittest.main()
