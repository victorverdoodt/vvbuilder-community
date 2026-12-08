"""A rodada do Coder e do Fixer medida contra o começo do passo (rodada.py): o job 420 do DW3 (04/11) teve o fix-1 pausado
para trocar o worker depois de mexer em quatro arquivos; a volta só escreveu o resumo, o passo terminou "(nenhuma mudança
nesta rodada)" e a esteira nova fix_exige_diff mandou para o replan. E o replan não descarta o que o job já tem.

    cd worker && python3 -m unittest discover tests
"""

import os
import unittest
from unittest import mock

from vvbuilder_worker import main, rodada, steps, util

from tests import test_tempo_esgotado as tempo
from tests.test_tempo_esgotado import grava, le, sh


class Rodada(unittest.TestCase):
    def setUp(self):
        tempo.PlanoNoTempo.setUp(self)
        self.addCleanup(tempo.PlanoNoTempo.tearDown, self)
        sh(self.repo, "add", "-A")
        sh(self.repo, "commit", "-q", "-m", "o Coder")  # o que o item já tem antes do Fixer
        self.task = {"id": 77, "key": "fix-1", "step": "fix", "iteration": 1, "prompt": "Corrija",
                     "job": {"id": 420, "agent": "claude", "issue": "x"}}
        self.logs: list[str] = []

    def passo(self, agente, task=None):
        enviados = []
        with mock.patch.object(steps, "workdir", return_value=self.repo), mock.patch.object(steps, "audit"), \
                mock.patch.object(steps, "mcp_server", return_value=None), mock.patch.object(steps, "mcp_externos", return_value=None), \
                mock.patch.object(steps, "run_agent", side_effect=agente), mock.patch.object(steps, "base_ref", return_value="main"), \
                mock.patch.object(steps, "com_entrada", side_effect=lambda p, t: p), mock.patch.object(steps, "with_gates", side_effect=lambda p, t, r: p), \
                mock.patch.object(steps.entrada, "guarda", return_value=[]), mock.patch.object(steps.caderno, "receber"), \
                mock.patch.object(steps.caderno, "podar"), mock.patch.object(steps.caderno, "enviar"):
            out = steps.step_code(task or self.task, self.logs.append, lambda *a: enviados.append(a))
        return out, enviados

    def test_a_volta_da_pausa_conta_o_que_mudou_antes(self):
        def antes_da_pausa(*a, **kw):
            grava(self.repo, "a.c", "o Fixer mexeu\n")
            grava(self.repo, "teste.c", "teste novo\n")
            e = util.Pausado("o worker vai ser atualizado")
            e.session = "ses-1"
            raise e
        with self.assertRaises(util.Pausado):
            self.passo(antes_da_pausa)
        # O que o worker faz ao pausar: o checkpoint põe tudo no índice; e manda os arquivos da rodada.
        with mock.patch.object(steps, "workdir", return_value=self.repo):
            steps.checkpoint(self.task, {})
        with mock.patch.object(steps, "workdir_path", return_value=self.repo):
            self.assertEqual(main.arquivos_da_rodada(self.task, self.logs.append), ["a.c", "teste.c"])
        # A volta (o mesmo passo, a mesma pasta) só escreve o resumo.
        out, enviados = self.passo(lambda *a, **kw: (0, "pronto: corrigi o teste"))
        self.assertEqual(out["roundFiles"], ["a.c", "teste.c"])
        self.assertIn("a.c", out["roundStat"])
        self.assertNotIn("(nenhuma mudança nesta rodada)", self.logs)
        self.assertTrue(any("antes da pausa" in x for x in self.logs))
        patch = dict((n, c) for n, k, c in enviados)["fix-1.patch"]
        self.assertIn("+o Fixer mexeu", patch)
        # O passo terminou: o próximo (outro passo, ou o mesmo de novo do zero) mede da pasta dele.
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".git", "vvbuilder", "rodada-77")))

    def test_rodada_sem_mudanca_continua_vazia(self):
        out, _ = self.passo(lambda *a, **kw: (0, "nada a mudar"))
        self.assertEqual((out["roundFiles"], out["roundStat"]), ([], ""))
        self.assertIn("(nenhuma mudança nesta rodada)", self.logs)

    def test_o_que_ja_estava_mudado_antes_do_passo_nao_conta(self):
        grava(self.repo, "a.c", "do Coder, sem commit\n")
        out, _ = self.passo(lambda *a, **kw: (grava(self.repo, "b.c", "do Fixer\n"), (0, "ok"))[1])
        self.assertEqual(out["roundFiles"], ["b.c"])

    def test_commit_do_agente_conta(self):
        def agente(*a, **kw):
            grava(self.repo, "a.c", "comitado pelo Fixer\n")
            sh(self.repo, "commit", "-qam", "fix")
            return 0, "comitei"
        out, _ = self.passo(agente)
        self.assertEqual(out["roundFiles"], ["a.c"])

    def test_a_volta_em_outra_maquina_conta_os_arquivos_do_passo(self):
        # A pasta refeita do checkpoint não tem o começo gravado: os arquivos vêm da pausa (drenagem.pausar_passo).
        out, _ = self.passo(lambda *a, **kw: (grava(self.repo, "b.c", "depois\n"), (0, "ok"))[1],
                            {**self.task, "_rodada_pausada": ["a.c", "b.c"]})
        self.assertEqual(sorted(out["roundFiles"]), ["a.c", "b.c"])
        self.assertIn("antes da pausa, em outra máquina: a.c", out["roundStat"])

    def test_comeco_gravado_sem_o_objeto_mede_da_pasta(self):
        p = os.path.join(self.repo, ".git", "vvbuilder")
        os.makedirs(p)
        grava(p, "rodada-77", "0" * 40 + "\n")
        self.assertEqual(rodada.comecar(self.task, self.repo, self.logs.append), rodada.arvore(self.repo))
        self.assertEqual(self.logs, [])

    def test_o_replan_nao_descarta_o_que_o_job_ja_tem(self):
        # O Fixer deixou um commit na branch do job e uma mudança sem commit; o Planner do replan tenta comitar.
        grava(self.repo, "a.c", "fix comitado\n")
        sh(self.repo, "commit", "-qam", "fix")
        ponta = sh(self.repo, "rev-parse", "HEAD").strip()
        grava(self.repo, "b.c", "fix sem commit\n")

        def planner(*a, **kw):
            grava(self.repo, "a.c", "o Planner mexeu\n")
            sh(self.repo, "commit", "-qam", "plano")
            return 0, "plano novo"
        plano = {**self.task, "key": "replan-1", "step": "plan", "prompt": "Replaneje"}
        with mock.patch.object(steps, "workdir", return_value=self.repo), mock.patch.object(steps, "audit"), \
                mock.patch.object(steps, "mcp_server", return_value=None), mock.patch.object(steps, "mcp_externos", return_value=None), \
                mock.patch.object(steps, "run_agent", side_effect=planner):
            self.assertEqual(steps.step_plan(plano, self.logs.append)["plan"], "plano novo")
        self.assertEqual(sh(self.repo, "rev-parse", "HEAD").strip(), ponta)
        self.assertEqual((le(self.repo, "a.c"), le(self.repo, "b.c")), ("fix comitado\n", "fix sem commit\n"))



if __name__ == "__main__":
    unittest.main()
