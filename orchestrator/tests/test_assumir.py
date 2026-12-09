"""Assumir um job no terminal e devolver à esteira (assumir.py e o script terminal/assumir.py).

O lado do orquestrador roda contra Postgres (VVBUILDER_TEST_DB); o script roda contra um repositório Git de verdade num
diretório temporário, com o orquestrador simulado (a mesma resposta que assumir.pacote monta):

    cd orchestrator && VVBUILDER_TEST_DB=... python3 -m unittest tests.test_assumir
"""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from fastapi import HTTPException

import importlib.util

# O script do terminal mora fora do pacote (app/terminal/), sem import do orquestrador: carregado pelo caminho.
_spec = importlib.util.spec_from_file_location("assumir_terminal", os.path.join(os.path.dirname(__file__), "..", "app", "terminal", "assumir.py"))
terminal = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(terminal)

PATCH = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1,2 @@\n-x\n+y\n+z\n"


@unittest.skipUnless(os.environ.get("VVBUILDER_TEST_DB"), "precisa do Postgres (VVBUILDER_TEST_DB)")
class Orquestrador(unittest.TestCase):
    def setUp(self):
        from app import api_jobs, api_worker, assumir, db, leases, rodadas
        from tests.test_cache_por_cli import CachePorCli
        CachePorCli.setUp(self)
        db.script(leases.SCHEMA)
        self.db, self.api, self.assumir, self.api_jobs, self.rodadas = db, api_worker, assumir, api_jobs, rodadas
        self.job = db.one("""INSERT INTO jobs (title, issue, repo, agent, status) VALUES ('Corrige a soma', 'A soma erra com negativos.',
                             'loja', 'claude-code', 'gates_failed') RETURNING id""")["id"]
        t = db.one("INSERT INTO tasks (job_id, key, step, payload, worker) VALUES (%s, 'fix-1', 'fix', '{}', 'pc') RETURNING id", self.job)["id"]
        self.api.task_checkpoint(t, self.api.Checkpoint(base="b" * 40, patch=PATCH))

    def pegar(self, por="ana"):
        with mock.patch.object(self.assumir, "_estado", return_value={"plan": "1. somar com sinal", "session": "s-1"}):
            return self.assumir.assumir_job(self.job, None, self.assumir.Pessoa(por=por))

    def test_assumir_leva_o_checkpoint_e_o_contexto(self):
        p = self.pegar()
        self.assertEqual((p["checkpoint"]["base"], p["checkpoint"]["patch"], p["checkpoint"]["task_key"]), ("b" * 40, PATCH, "fix-1"))
        self.assertEqual((p["agente"], p["cli"], p["sessao_worker"]), ("claude-code", "claude", "s-1"))
        self.assertIn("A soma erra com negativos.", p["contexto"])
        self.assertIn("somar com sinal", p["contexto"])
        self.assertEqual(self.assumir.assumido(self.job)["por"], "ana")
        # A mesma pessoa pega de novo (outra máquina, a pasta se perdeu); outra pessoa não.
        self.assertEqual(self.pegar()["checkpoint"]["versao"], p["checkpoint"]["versao"])
        with self.assertRaises(HTTPException) as e:
            self.pegar("bia")
        self.assertEqual(e.exception.status_code, 409)

    def test_so_job_parado_e_com_checkpoint(self):
        self.db.q("UPDATE jobs SET status = 'running' WHERE id = %s", self.job)
        with self.assertRaises(HTTPException) as e:
            self.pegar()
        self.assertEqual(e.exception.status_code, 409)
        self.db.q("UPDATE jobs SET status = 'failed' WHERE id = %s", self.job)
        self.db.q("DELETE FROM job_checkpoints WHERE job_id = %s", self.job)
        with self.assertRaises(HTTPException) as e:
            self.pegar()
        self.assertIn("checkpoint", e.exception.detail)

    def test_com_a_pessoa_o_painel_nao_mexe(self):
        self.pegar()
        for chamar in (lambda: self.api_jobs.retry(self.job), lambda: self.rodadas.voltar(self.job, "fix-1")):
            with self.assertRaises(HTTPException) as e:
                chamar()
            self.assertIn("terminal", e.exception.detail)
        self.db.q("UPDATE jobs SET status = 'awaiting_approval' WHERE id = %s", self.job)
        with self.assertRaises(HTTPException) as e:
            self.api_jobs.decide(self.job, self.api_jobs.Decision(approved=True))
        self.assertIn("terminal", e.exception.detail)
        self.assumir.soltar_job(self.job)
        self.assertIsNone(self.assumir.assumido(self.job))

    def test_devolver_vira_checkpoint_e_volta_nos_gates(self):
        p = self.pegar()
        novo = PATCH.replace("+z", "+w")
        with mock.patch("app.api_jobs.retomar_nos_gates") as retomar:
            r = self.assumir.devolver_job(self.job, self.assumir.Devolucao(por="ana", versao=p["checkpoint"]["versao"], base="b" * 40, patch=novo))
        retomar.assert_called_once_with(self.job)
        self.assertEqual((r["mudou"], r["arquivos"]), (True, 1))
        cp = self.db.one("SELECT patch, task_key, forcar FROM job_checkpoints WHERE job_id = %s", self.job)
        self.assertEqual((cp["patch"], cp["task_key"], cp["forcar"]), (novo, "terminal", True))
        self.assertIsNone(self.assumir.assumido(self.job))

    def test_devolver_sem_mudanca_solta(self):
        p = self.pegar()
        with mock.patch("app.api_jobs.retomar_nos_gates") as retomar:
            r = self.assumir.devolver_job(self.job, self.assumir.Devolucao(versao=p["checkpoint"]["versao"], base="b" * 40, patch=PATCH))
        retomar.assert_not_called()
        self.assertFalse(r["mudou"])
        self.assertIsNone(self.assumir.assumido(self.job))

    def test_checkpoint_que_mudou_recusa_a_devolucao(self):
        p = self.pegar()
        self.db.q("UPDATE job_checkpoints SET updated_at = now() + interval '1 second' WHERE job_id = %s", self.job)
        with mock.patch("app.api_jobs.retomar_nos_gates") as retomar, self.assertRaises(HTTPException) as e:
            self.assumir.devolver_job(self.job, self.assumir.Devolucao(versao=p["checkpoint"]["versao"], base="b" * 40, patch="x"))
        self.assertEqual(e.exception.status_code, 409)
        retomar.assert_not_called()
        self.assertEqual(self.db.one("SELECT patch FROM job_checkpoints WHERE job_id = %s", self.job)["patch"], PATCH)


def ler(*caminho):
    with open(os.path.join(*caminho)) as f:
        return f.read()


def git(args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


class Terminal(unittest.TestCase):
    """O script na máquina da pessoa: a pasta de trabalho do checkpoint, o contexto fora do Git e a devolução."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = os.path.join(self.tmp, "loja")
        os.makedirs(self.repo)
        git(["init", "-q", "-b", "main"], self.repo)
        git(["config", "user.email", "t@t"], self.repo)
        git(["config", "user.name", "Ana"], self.repo)
        with open(os.path.join(self.repo, "a.py"), "w") as f:
            f.write("x\n")
        git(["add", "."], self.repo)
        git(["commit", "-qm", "base"], self.repo)
        self.base = git(["rev-parse", "HEAD"], self.repo).strip()
        self.chamadas = []

    def falso(self, url, metodo, caminho, corpo=None):
        self.chamadas.append((metodo, caminho, corpo))
        if caminho.endswith("/assumir") and metodo == "POST":
            return {"job": {"id": 7, "title": "t", "repo": "loja", "status": "gates_failed"}, "repo": {"name": "loja"},
                    "checkpoint": {"base": self.base, "patch": PATCH, "task_key": "fix-1", "versao": "v1"},
                    "agente": "claude-code", "cli": "claude", "contexto": "# Job #7\n\nO contexto."}
        if caminho.endswith("/devolver"):
            return {"ok": True, "mudou": True, "arquivos": 2}
        return {"ok": True}

    def rodar(self, *args, cwd):
        with mock.patch.object(terminal, "api", self.falso), mock.patch("builtins.print"):
            return terminal.main([*args, "--repo", cwd, "--url", "http://orq"])

    def test_assume_trabalha_e_devolve(self):
        self.assertEqual(self.rodar("7", "--cli", "nenhuma", cwd=self.repo), 0)
        pasta = os.path.join(self.tmp, "loja-job-7")
        self.assertEqual(ler(pasta, "a.py"), "y\nz\n")
        self.assertEqual(git(["branch", "--show-current"], pasta).strip(), "vvbuilder/job-7")
        self.assertIn("O contexto.", ler(pasta, ".vvbuilder", "job-7.md"))
        self.assertEqual(self.chamadas[0][2]["por"], "Ana")
        # O contexto não entra no Git, e a pasta do repositório não mudou.
        self.assertNotIn(".vvbuilder", git(["status", "--porcelain"], pasta))
        self.assertEqual(ler(self.repo, "a.py"), "x\n")
        # A pessoa muda um arquivo, cria outro e até faz commit: vai tudo, sobre a base do checkpoint.
        with open(os.path.join(pasta, "a.py"), "a") as f:
            f.write("w\n")
        with open(os.path.join(pasta, "b.py"), "w") as f:
            f.write("novo\n")
        git(["commit", "-qam", "meu"], pasta)
        self.assertEqual(self.rodar("devolver", cwd=pasta), 0)
        metodo, caminho, corpo = self.chamadas[-1]
        self.assertEqual((metodo, caminho, corpo["base"], corpo["versao"]), ("POST", "/api/jobs/7/devolver", self.base, "v1"))
        self.assertIn("+w", corpo["patch"])
        self.assertIn("b/b.py", corpo["patch"])
        self.assertNotIn(".vvbuilder", corpo["patch"])
        # O patch aplica na base, como o worker faz ao refazer a pasta.
        limpo = os.path.join(self.tmp, "limpo")
        git(["worktree", "add", "-q", "--detach", limpo, self.base], self.repo)
        subprocess.run(["git", "apply", "--index", "--binary"], cwd=limpo, input=corpo["patch"].encode(), check=True)
        self.assertEqual(ler(limpo, "a.py"), "y\nz\nw\n")

    def test_abre_a_cli_do_job_na_pasta(self):
        real = subprocess.run

        def run(cmd, *a, **kw):  # a CLI não roda de verdade no teste; o git sim
            return subprocess.CompletedProcess(cmd, 0) if cmd[0] == "claude" else real(cmd, *a, **kw)
        with mock.patch.object(terminal.shutil, "which", return_value="/bin/claude"), \
                mock.patch.object(terminal.subprocess, "run", side_effect=run) as run:
            self.rodar("7", cwd=self.repo)
        cli = [c for c in run.call_args_list if c.args and c.args[0][0] == "claude"]
        self.assertEqual(len(cli), 1)
        self.assertIn(".vvbuilder/job-7.md", cli[0].args[0][1])
        self.assertEqual(cli[0].kwargs["cwd"], os.path.join(self.tmp, "loja-job-7"))
        # Sem variável de ambiente nova: a CLI roda com o login que a pessoa já fez nela.
        self.assertNotIn("env", cli[0].kwargs)

    def test_comando_de_cada_cli(self):
        self.assertEqual(terminal.comando_cli("gemini", "p"), ["gemini", "-i", "p"])
        self.assertEqual(terminal.comando_cli("opencode", "p"), ["opencode", "--prompt", "p"])
        self.assertEqual(terminal.comando_cli("codex", "p"), ["codex", "p"])

    def test_devolver_fora_da_pasta_do_job(self):
        with mock.patch("sys.stderr"):
            self.assertEqual(self.rodar("devolver", cwd=self.repo), 1)


if __name__ == "__main__":
    unittest.main()
