"""Conflito só nos arquivos do gerente (conflito_gerente.py): ficam com a versão da principal, sem Coder e sem Revisor;
conflito em código continua com o agente.

    cd worker && python3 -m unittest discover tests
"""

import os
import subprocess
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import conflito_gerente, steps

ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def sh(repo, *args, check=True):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=check, env=ENV).stdout


def grava(repo, nome, texto):
    os.makedirs(os.path.dirname(os.path.join(repo, nome)), exist_ok=True)
    with open(os.path.join(repo, nome), "w") as f:
        f.write(texto)


def ler(repo, nome):
    with open(os.path.join(repo, nome)) as f:
        return f.read()


class ConflitoDoGerente(unittest.TestCase):
    def montar(self, codigo_conflita: bool):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.repo = r = os.path.join(self.dir.name, "repo")  # a marca sem agente fica ao lado, em .vvbuilder/
        os.makedirs(r)
        sh(r, "init", "-q", "-b", "main")
        for n in ("projeto/backlog.json", "AGENTS.md", "docs/adr/0001.md", "item.js"):
            grava(r, n, "base\n")
        sh(r, "add", "-A")
        sh(r, "commit", "-q", "-m", "base")
        sh(r, "checkout", "-q", "-b", "vvbuilder/job-312")
        for n in ("projeto/backlog.json", "AGENTS.md", "docs/adr/0001.md", "item.js"):
            grava(r, n, "do item\n")
        sh(r, "commit", "-qam", "item")
        sh(r, "checkout", "-q", "main")
        for n in ("projeto/backlog.json", "AGENTS.md", "docs/adr/0001.md") + (("item.js",) if codigo_conflita else ()):
            grava(r, n, "do gerente\n")
        sh(r, "commit", "-qam", "gerente")
        sh(r, "checkout", "-q", "vvbuilder/job-312")
        sh(r, "merge", "--no-ff", "--no-commit", "main", check=False)
        self.task = {"key": "code", "step": "code", "prompt": "resolva", "so_conflito": True, "reviewer": {"agent": "codex"},
                     "job": {"id": 313, "agent": "opencode", "issue": "x"}, "repo": {"default_branch": "main"}}

    def patches(self, agente):
        return [mock.patch.object(steps, "workdir", return_value=self.repo), mock.patch.object(steps, "audit"),
                mock.patch.object(steps, "run_agent", side_effect=agente), mock.patch.object(steps, "base_ref", return_value="main"),
                mock.patch.object(steps, "mcp_server", return_value=None), mock.patch.object(steps, "mcp_externos", return_value=None),
                mock.patch.object(steps, "com_entrada", side_effect=lambda p, t: p), mock.patch.object(steps, "with_gates", side_effect=lambda p, t, r: p),
                mock.patch.object(steps.entrada, "guarda", return_value=[])]

    def rodar(self, fn, *args, agente=None):
        ps = self.patches(agente or AssertionError("o agente não devia rodar"))
        for p in ps:
            p.start()
        try:
            return fn(*args)
        finally:
            for p in ps:
                p.stop()

    def test_padroes(self):
        self.assertTrue(conflito_gerente.do_gerente("docs/adr/0010-x.md", None))
        self.assertTrue(conflito_gerente.do_gerente("vvpost/docs/adr/a.md", None))
        self.assertTrue(conflito_gerente.do_gerente("projeto/backlog.json", None))
        self.assertFalse(conflito_gerente.do_gerente("src/AGENTS.ts", None))
        self.assertFalse(conflito_gerente.do_gerente("AGENTS.md", []))

    def test_so_gerente_sem_coder_nem_revisor(self):
        self.montar(codigo_conflita=False)
        out = self.rodar(steps.step_code, self.task, lambda _: None, lambda *a: None)
        self.assertEqual(sorted(out["conflitoGerente"]), ["AGENTS.md", "docs/adr/0001.md", "projeto/backlog.json"])
        self.assertIn("versão da principal", out["summary"])
        self.assertEqual(ler(self.repo, "AGENTS.md"), "do gerente\n")
        self.assertEqual(ler(self.repo, "item.js"), "do item\n")
        self.assertEqual(steps.conflict_markers(self.repo), [])
        crit = self.rodar(steps.step_critique, {**self.task, "key": "critique", "step": "critique", "prompt": "{{diff}}"}, lambda _: None)
        self.assertEqual(crit["veredito"], "aprovar")

    def test_merge_limpo_de_codigo_sem_coder_dispensa_o_revisor_ate_o_fixer_mexer(self):
        # Regressão do job 332 do DW3: o Coder foi pulado e o Revisor ainda gastou 13 min nos arquivos que o git juntou.
        self.montar(codigo_conflita=False)
        out = self.rodar(steps.step_code, self.task, lambda _: None, lambda *a: None)
        self.assertTrue(os.path.exists(steps.marca_sem_agente(self.repo)))
        crit = self.rodar(steps.step_critique, {**self.task, "key": "critique", "step": "critique", "prompt": "{{diff}}"}, lambda _: None)
        self.assertIn("sem agente", crit["resumo"])
        # O Fixer roda (os gates falharam): a marca sai, e o Revisor volta a ler.
        with self.assertRaisesRegex(RuntimeError, "rodou"):
            self.rodar(steps.step_code, {**self.task, "key": "fix-1", "step": "fix", "failures": "x"}, lambda _: None, lambda *a: None,
                       agente=RuntimeError("rodou"))
        self.assertFalse(os.path.exists(steps.marca_sem_agente(self.repo)))
        self.assertTrue(out["summary"])

    def test_codigo_em_conflito_ainda_vai_ao_agente(self):
        self.montar(codigo_conflita=True)
        visto = {}

        def agente(*a, **kw):
            visto["rodou"] = True
            raise RuntimeError("rodou")
        with self.assertRaisesRegex(RuntimeError, "rodou"):
            self.rodar(steps.step_code, self.task, lambda _: None, lambda *a: None, agente=agente)
        self.assertEqual(ler(self.repo, "AGENTS.md"), "do gerente\n")
        self.assertIn("<<<<<<<", ler(self.repo, "item.js"))

    def test_desligado(self):
        self.montar(codigo_conflita=False)
        with self.assertRaisesRegex(RuntimeError, "rodou"):
            self.rodar(steps.step_code, {**self.task, "arquivos_do_gerente": []}, lambda _: None, lambda *a: None,
                       agente=RuntimeError("rodou"))


class ConflitoDeAcrescimo(ConflitoDoGerente):
    """O índice de evidências e o changelog em que os dois lados acrescentaram linhas: ficam com as duas, sem agente."""

    def montar_acrescimo(self, codigo_conflita: bool = False, uniao_no_json: bool = True):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.repo = r = os.path.join(self.dir.name, "repo")  # a marca sem agente fica ao lado, em .vvbuilder/
        os.makedirs(r)
        sh(r, "init", "-q", "-b", "main")
        grava(r, "evidencias/INDICE.md", "# Evidências\n- item 1\n")
        grava(r, "CHANGELOG.md", "# Mudanças\n")
        grava(r, "item.js", "base\n")
        if uniao_no_json:
            grava(r, "vvbuilder.json", '{"app": {"command": ["true"]}, "conflitos": {"uniao": ["evidencias/INDICE.md"]}}')
        sh(r, "add", "-A")
        sh(r, "commit", "-q", "-m", "base")
        sh(r, "checkout", "-q", "-b", "vvbuilder/job-320")
        grava(r, "evidencias/INDICE.md", "# Evidências\n- item 1\n- item 20\n")
        grava(r, "CHANGELOG.md", "# Mudanças\n- item 20\n")
        grava(r, "item.js", "do item\n")
        sh(r, "commit", "-qam", "item 20")
        sh(r, "checkout", "-q", "main")
        grava(r, "evidencias/INDICE.md", "# Evidências\n- item 1\n- M3\n")
        grava(r, "CHANGELOG.md", "# Mudanças\n- M3\n")
        if codigo_conflita:
            grava(r, "item.js", "do M3\n")
        sh(r, "commit", "-qam", "M3")
        sh(r, "checkout", "-q", "vvbuilder/job-320")
        sh(r, "merge", "--no-ff", "--no-commit", "main", check=False)
        self.task = {"key": "code", "step": "code", "prompt": "resolva", "so_conflito": True, "reviewer": {"agent": "codex"},
                     "job": {"id": 335, "agent": "opencode", "issue": "x"}, "repo": {"default_branch": "main"}}

    def test_padroes_de_uniao(self):
        self.montar_acrescimo()
        padroes = conflito_gerente.padroes_uniao(self.repo)
        self.assertTrue(conflito_gerente.em_uniao("evidencias/INDICE.md", padroes))
        self.assertTrue(conflito_gerente.em_uniao("docs/CHANGELOG.md", padroes))
        self.assertTrue(conflito_gerente.em_uniao("logs/rodadas.jsonl", padroes))
        self.assertFalse(conflito_gerente.em_uniao("src/item.js", padroes))

    def test_acrescimo_fica_com_os_dois_lados_sem_coder_nem_revisor(self):
        self.montar_acrescimo()
        self.assertEqual(steps.conflict_markers(self.repo), ["CHANGELOG.md", "evidencias/INDICE.md"])
        out = self.rodar(steps.step_code, self.task, lambda _: None, lambda *a: None)
        self.assertEqual(sorted(out["conflitoUniao"]), ["CHANGELOG.md", "evidencias/INDICE.md"])
        self.assertIn("dois lados", out["summary"])
        self.assertEqual(ler(self.repo, "evidencias/INDICE.md"), "# Evidências\n- item 1\n- item 20\n- M3\n")
        self.assertEqual(ler(self.repo, "CHANGELOG.md"), "# Mudanças\n- item 20\n- M3\n")
        self.assertEqual(steps.conflict_markers(self.repo), [])
        crit = self.rodar(steps.step_critique, {**self.task, "key": "critique", "step": "critique", "prompt": "{{diff}}"}, lambda _: None)
        self.assertEqual(crit["veredito"], "aprovar")
        self.assertIn("sem agente", crit["resumo"])

    def test_sem_o_padrao_no_vvbuilder_json_o_indice_vai_ao_agente(self):
        self.montar_acrescimo(uniao_no_json=False)
        with self.assertRaisesRegex(RuntimeError, "rodou"):
            self.rodar(steps.step_code, self.task, lambda _: None, lambda *a: None, agente=RuntimeError("rodou"))
        # O changelog (padrão) já ficou resolvido; o índice segue com os marcadores para o agente.
        self.assertEqual(ler(self.repo, "CHANGELOG.md"), "# Mudanças\n- item 20\n- M3\n")
        self.assertIn("<<<<<<<", ler(self.repo, "evidencias/INDICE.md"))

    def test_codigo_em_conflito_ainda_vai_ao_agente_com_o_acrescimo_resolvido(self):
        self.montar_acrescimo(codigo_conflita=True)
        with self.assertRaisesRegex(RuntimeError, "rodou"):
            self.rodar(steps.step_code, self.task, lambda _: None, lambda *a: None, agente=RuntimeError("rodou"))
        self.assertNotIn("<<<<<<<", ler(self.repo, "evidencias/INDICE.md"))
        self.assertIn("<<<<<<<", ler(self.repo, "item.js"))


if __name__ == "__main__":
    unittest.main()
