"""O PR do item não juntou porque o gerente gravou o backlog na principal depois dos gates (jobs 332 e 337 do DW3): o
deliver junta a principal na branch sem agente nem gates, só quando a principal mudou nos arquivos do gerente ou nos
de acréscimo (steps.juntar_principal_no_deliver).

    cd worker && python3 -m unittest tests.test_atualizar_no_deliver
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
    os.makedirs(os.path.dirname(os.path.join(repo, nome)) or repo, exist_ok=True)
    with open(os.path.join(repo, nome), "w") as f:
        f.write(texto)


class AtualizarNoDeliver(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.origem = os.path.join(d.name, "origem.git")
        self.principal = os.path.join(d.name, "principal")
        self.repo = os.path.join(d.name, "job-337", "repo")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", self.origem], check=True)
        subprocess.run(["git", "clone", "-q", self.origem, self.principal], check=True, capture_output=True)
        p = self.principal
        grava(p, "projeto/backlog.json", '{"itens": [1]}\n')
        grava(p, "evidencias/rodadas.jsonl", '{"r": 1}\n')
        grava(p, "src/m3.c", "int m3;\n")
        sh(p, "add", "-A")
        sh(p, "commit", "-qm", "base")
        sh(p, "push", "-q", "origin", "HEAD:main")
        subprocess.run(["git", "clone", "-q", self.origem, self.repo], check=True, capture_output=True)
        r = self.repo
        sh(r, "checkout", "-q", "-b", "vvbuilder/job-337")
        grava(r, "projeto/backlog.json", '{"itens": [1, "item 20 feito"]}\n')
        grava(r, "evidencias/rodadas.jsonl", '{"r": 1}\n{"r": "item 20"}\n')
        grava(r, "src/item20.c", "int item20;\n")
        sh(r, "add", "-A")
        sh(r, "commit", "-qm", "item 20")
        sh(r, "push", "-q", "origin", "HEAD:vvbuilder/job-337")
        self.task = {"step": "deliver", "juntar_principal": True, "job": {"id": 337, "title": "item 20", "agent": "opencode"},
                     "repo": {"default_branch": "main", "name": "dw3"}}
        self.ps = [mock.patch.object(steps, "workdir", return_value=self.repo), mock.patch.object(steps, "audit")]
        for x in self.ps:
            x.start()
        self.addCleanup(lambda: [x.stop() for x in self.ps])

    def principal_muda(self, arquivos: dict):
        sh(self.principal, "pull", "-q", "origin", "main")
        for nome, texto in arquivos.items():
            grava(self.principal, nome, texto)
        sh(self.principal, "add", "-A")
        sh(self.principal, "commit", "-qm", "gerente")
        sh(self.principal, "push", "-q", "origin", "HEAD:main")

    def test_so_o_backlog_e_o_acrescimo_mudaram_junta_e_envia(self):
        self.principal_muda({"projeto/backlog.json": '{"itens": [1, "item 37"]}\n',
                             "evidencias/rodadas.jsonl": '{"r": 1}\n{"r": "M3"}\n'})
        out = steps.step_deliver(self.task, lambda _: None, lambda *a: None)
        self.assertTrue(out["atualizado"], out)
        self.assertEqual(sorted(out["arquivos"]), ["evidencias/rodadas.jsonl", "projeto/backlog.json"])
        # O que foi para a branch do PR: a principal é ancestral (o PR junta), o backlog da principal, as duas linhas.
        remoto = sh(self.origem, "rev-parse", "vvbuilder/job-337").strip()
        self.assertEqual(remoto, out["commit"])
        self.assertEqual(subprocess.run(["git", "merge-base", "--is-ancestor", "main", "vvbuilder/job-337"], cwd=self.origem).returncode, 0)
        self.assertEqual(sh(self.origem, "show", "vvbuilder/job-337:projeto/backlog.json"), '{"itens": [1, "item 37"]}\n')
        self.assertEqual(sh(self.origem, "show", "vvbuilder/job-337:evidencias/rodadas.jsonl"), '{"r": 1}\n{"r": "item 20"}\n{"r": "M3"}\n')
        self.assertEqual(sh(self.origem, "show", "vvbuilder/job-337:src/item20.c"), "int item20;\n")

    def test_codigo_mudou_na_principal_nao_mexe(self):
        self.principal_muda({"projeto/backlog.json": '{"itens": [1, "item 37"]}\n', "src/m3.c": "int m3 = 2;\n"})
        antes = sh(self.origem, "rev-parse", "vvbuilder/job-337").strip()
        out = steps.step_deliver(self.task, lambda _: None, lambda *a: None)
        self.assertFalse(out["atualizado"])
        self.assertIn("src/m3.c", out["motivo"])
        self.assertEqual(sh(self.origem, "rev-parse", "vvbuilder/job-337").strip(), antes)
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".git", "MERGE_HEAD")))


    def test_com_gates_codigo_da_principal_junta_sem_enviar_e_envia_depois(self):
        # DW3, 03/11: item aprovado desatualizado porque outro entrou antes; o job de conflito custava 20 a 40 min.
        self.principal_muda({"projeto/backlog.json": '{"itens": [1, "item 37"]}\n', "src/m3.c": "int m3 = 2;\n",
                             "evidencias/rodadas.jsonl": '{"r": 1}\n{"r": "M3"}\n'})
        antes = sh(self.origem, "rev-parse", "vvbuilder/job-337").strip()
        out = steps.step_deliver({**self.task, "com_gates": True}, lambda _: None, lambda *a: None)
        self.assertFalse(out["atualizado"])
        self.assertEqual(out["codigo"], ["src/m3.c"])
        sha = out["juntado"]
        self.assertEqual(sh(self.repo, "rev-parse", "HEAD").strip(), sha)
        self.assertEqual(sh(self.origem, "rev-parse", "vvbuilder/job-337").strip(), antes)  # nada enviado antes dos gates
        self.assertEqual(sh(self.repo, "show", "HEAD:src/m3.c"), "int m3 = 2;\n")
        self.assertEqual(sh(self.repo, "show", "HEAD:evidencias/rodadas.jsonl"), '{"r": 1}\n{"r": "item 20"}\n{"r": "M3"}\n')
        # Os gates só valem sobre o merge; outro HEAD é recusado.
        with mock.patch.object(steps, "_step_gates", return_value={"ok": True, "gates": {}}):
            self.assertTrue(steps.step_gates({**self.task, "step": "gates", "exige_head": sha}, lambda _: None, lambda *a: None)["ok"])
            with self.assertRaises(RuntimeError):
                steps.step_gates({**self.task, "step": "gates", "exige_head": "0" * 40}, lambda _: None, lambda *a: None)
        env = steps.step_deliver({**self.task, "enviar_juntado": sha}, lambda _: None, lambda *a: None)
        self.assertEqual(env, {"atualizado": True, "commit": sha})
        self.assertEqual(sh(self.origem, "rev-parse", "vvbuilder/job-337").strip(), sha)
        self.assertEqual(subprocess.run(["git", "merge-base", "--is-ancestor", "main", "vvbuilder/job-337"], cwd=self.origem).returncode, 0)

    def test_com_gates_conflito_em_codigo_fica_para_o_agente(self):
        grava(self.repo, "src/m3.c", "int m3 = 1;\n")
        sh(self.repo, "commit", "-qam", "item mexe no m3")
        self.principal_muda({"src/m3.c": "int m3 = 2;\n"})
        out = steps.step_deliver({**self.task, "com_gates": True}, lambda _: None, lambda *a: None)
        self.assertFalse(out["atualizado"])
        self.assertNotIn("juntado", out)
        self.assertIn("src/m3.c", out["motivo"])
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".git", "MERGE_HEAD")))

    def test_enviar_juntado_sem_o_merge_na_pasta_nao_envia(self):
        antes = sh(self.origem, "rev-parse", "vvbuilder/job-337").strip()
        out = steps.step_deliver({**self.task, "enviar_juntado": "f" * 40}, lambda _: None, lambda *a: None)
        self.assertFalse(out["atualizado"])
        self.assertEqual(sh(self.origem, "rev-parse", "vvbuilder/job-337").strip(), antes)


if __name__ == "__main__":
    unittest.main()
