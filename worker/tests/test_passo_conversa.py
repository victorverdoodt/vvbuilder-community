"""O turno da conversa do painel (passo_conversa.py): no modo leitura o que o agente mudar sai; no modo edição fica, com o
diff desde a base; commit do agente vira mudança na pasta; a sessão volta para o próximo turno.

    cd worker && python3 -m unittest discover tests
"""

import os
import subprocess
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import passo_conversa, steps

ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def sh(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True, env=ENV).stdout


def grava(repo, nome, texto):
    with open(os.path.join(repo, nome), "w") as f:
        f.write(texto)


class Turno(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.repo = r = os.path.join(self.dir.name, "repo")
        os.makedirs(r)
        sh(r, "init", "-q", "-b", "main")
        grava(r, "a.js", "base\n")
        sh(r, "add", "-A")
        sh(r, "commit", "-q", "-m", "base")
        self.base = sh(r, "rev-parse", "HEAD").strip()
        self.chamadas = []

    def tearDown(self):
        self.dir.cleanup()

    def turno(self, modo, comitar=False, **task):
        def agente(agent, prompt, repo, mcp, log, **kw):
            self.chamadas.append({"prompt": prompt, **kw})
            grava(self.repo, "a.js", "mudado\n")
            grava(self.repo, "b.js", "novo\n")
            if comitar:
                sh(self.repo, "add", "-A")
                sh(self.repo, "commit", "-q", "-m", "do agente")
            kw["info"]["session"] = "s-nova"
            return 0, "Pronto, troquei o a.js."

        t = {"key": "turno-1", "step": "conversa", "prompt": "troque", "modo": modo, "turno": 1,
             "job": {"id": 9, "agent": "claude"}, **task}
        with mock.patch.object(steps, "workdir", return_value=self.repo), mock.patch.object(steps, "audit"), \
                mock.patch.object(steps, "mcp_server", return_value=None), mock.patch.object(steps, "mcp_externos", return_value=None), \
                mock.patch.object(steps, "base_do_item", return_value=self.base), mock.patch.object(steps, "run_agent", side_effect=agente):
            return passo_conversa.step_conversa(t, lambda _: None)

    def test_leitura_desfaz(self):
        out = self.turno("leitura")
        self.assertEqual((out["resposta"], out["session"], out.get("desfeito")), ("Pronto, troquei o a.js.", "s-nova", True))
        self.assertEqual(sh(self.repo, "status", "--porcelain"), "")

    def test_edicao_guarda_e_devolve_o_diff(self):
        out = self.turno("edicao")
        self.assertEqual(sorted(out["arquivos"]), ["a.js", "b.js"])
        self.assertIn("a.js", out["diff_stat"])
        self.assertTrue(os.path.exists(os.path.join(self.repo, "b.js")))

    def test_delegacao_devolve_so_o_que_a_tarefa_mudou(self):
        # A pasta já vem com o que o job tinha mudado (o checkpoint): o diff da tarefa não leva isso, só o turno.
        grava(self.repo, "c.js", "do job\n")
        out = self.turno("delegacao", comitar=True)
        self.assertIn("a.js", out["diff_stat"])
        self.assertNotIn("c.js", out["patch"])
        self.assertIn("+mudado", out["patch"])
        # O diff aplica na pasta de quem delegou, que está como estava antes do turno.
        sh(self.repo, "reset", "-q", "--hard", self.base)
        grava(self.repo, "c.js", "do job\n")
        subprocess.run(["git", "apply"], input=out["patch"], text=True, cwd=self.repo, check=True)
        with open(os.path.join(self.repo, "b.js")) as f:
            self.assertEqual(f.read(), "novo\n")
        self.assertEqual(self.chamadas[-1]["step"], steps.tools_step({}, "code"))

    def test_commit_do_agente_vira_mudanca_na_pasta(self):
        out = self.turno("edicao", comitar=True)
        self.assertEqual(sh(self.repo, "rev-parse", "HEAD").strip(), self.base)
        self.assertEqual(sorted(out["arquivos"]), ["a.js", "b.js"])

    def test_sessao_retomada_leva_o_completo(self):
        self.turno("edicao", resume="s-velha", completo="historico + troque")
        self.assertEqual((self.chamadas[0]["resume"], self.chamadas[0]["completo"]), ("s-velha", "historico + troque"))

    def test_sem_sessao_nao_manda_completo(self):
        self.turno("edicao", completo="x")
        self.assertNotIn("completo", self.chamadas[0])

    def test_simulado(self):
        with mock.patch.object(steps, "workdir", return_value=self.repo), mock.patch.object(steps, "audit"):
            out = passo_conversa.step_conversa({"prompt": "oi", "modo": "leitura", "job": {"id": 1, "agent": "simulado"}}, lambda _: None)
        self.assertIn("simulado", out["resposta"])


    def test_anexos_da_pessoa_na_pasta_fora_do_git(self):
        conteudo = b"\x89PNG\r\n\x1a\nimagem"
        import hashlib
        sha = hashlib.sha256(conteudo).hexdigest()
        baixados = []
        avisos = passo_conversa.cache_dos_anexos(self.dir.name, [{"sha256": sha}, {"sha256": "f" * 64}],
                                                 lambda s: baixados.append(s) or (conteudo if s == sha else None), lambda _: None)
        self.assertEqual(len(avisos), 1)
        # Baixado uma vez só: a segunda chamada (outro turno) acha no cache.
        passo_conversa.cache_dos_anexos(self.dir.name, [{"sha256": sha}], lambda s: self.fail("baixou de novo"), lambda _: None)
        anexos = [{"sha256": sha, "caminho": ".vvbuilder-anexos/turno-1/tela.png"},
                  {"sha256": sha, "caminho": "../fora.png"}, {"sha256": "f" * 64, "caminho": ".vvbuilder-anexos/turno-1/x.png"}]
        out = self.turno("edicao", anexos=anexos)
        with open(os.path.join(self.repo, ".vvbuilder-anexos/turno-1/tela.png"), "rb") as f:
            self.assertEqual(f.read(), conteudo)
        self.assertFalse(os.path.exists(os.path.join(self.dir.name, "fora.png")))
        # Fora do diff da conversa (e do checkpoint), e fica para o turno seguinte mesmo no modo leitura.
        self.assertEqual(sorted(out["arquivos"]), ["a.js", "b.js"])
        self.turno("leitura", anexos=anexos)
        self.assertTrue(os.path.exists(os.path.join(self.repo, ".vvbuilder-anexos/turno-1/tela.png")))


if __name__ == "__main__":
    unittest.main()
