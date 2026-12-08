"""O guia de revisão (guia.py): os hunks do diff, o trecho conferido contra eles e contra o arquivo, o arquivo que nenhuma
parada cita no fim, e o passo do Revisor que só pede o guia quando aprova, sem cair se o guia falhar.

    cd worker && python3 -m unittest discover tests
"""

import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import guia, steps


def sh(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True,
                          env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}).stdout


class Repo(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.repo = self.dir.name
        sh(self.repo, "init", "-q", "-b", "main")
        self.escrever("a.py", "".join(f"linha {i}\n" for i in range(1, 41)))
        self.escrever("velho.txt", "sai\n")
        sh(self.repo, "add", "-A")
        sh(self.repo, "commit", "-q", "-m", "base")
        self.base = sh(self.repo, "rev-parse", "HEAD").strip()
        linhas = [f"linha {i}\n" for i in range(1, 41)]
        linhas[19:21] = ["nova 20\n", "nova 21\n", "nova 22\n"]
        self.escrever("a.py", "".join(linhas))
        self.escrever("b.py", "x = 1\ny = 2\nz = 3\n")
        os.remove(os.path.join(self.repo, "velho.txt"))
        sh(self.repo, "add", "-A")
        self.diff = sh(self.repo, "diff", "--cached", self.base)

    def escrever(self, nome, texto):
        with open(os.path.join(self.repo, nome), "w") as f:
            f.write(texto)

    def tearDown(self):
        self.dir.cleanup()


class Normalizar(Repo):
    def test_hunks_do_lado_novo_e_o_arquivo_apagado(self):
        h = guia.hunks(self.diff)
        self.assertEqual(h["b.py"], [(1, 3)])
        self.assertEqual(h["velho.txt"], [])
        (a, b), = h["a.py"]
        self.assertTrue(a <= 20 and b >= 22)

    def test_trecho_fora_do_hunk_sai_e_o_arquivo_esquecido_vai_para_o_fim(self):
        bruto = {"paradas": [
            {"titulo": "O valor novo", "resumo": "Antes x, agora y.", "atencao": {"tipo": "contrato", "nota": "muda a API"},
             "trechos": [{"arquivo": "a.py", "inicio": 20, "fim": 22, "legenda": "o meio"},
                         {"arquivo": "a.py", "inicio": 1, "fim": 3, "legenda": "fora do hunk"},
                         {"arquivo": "../fora.py", "inicio": 1, "fim": 3, "legenda": "fora do repositório"}],
             "arquivos": []},
            {"titulo": "", "resumo": "sem título sai", "atencao": None, "trechos": [], "arquivos": []},
            {"titulo": "Mecânico", "resumo": "", "atencao": {"tipo": "defeito", "nota": "não é tipo"},
             "trechos": [], "arquivos": [{"arquivo": "a.py", "nota": "repetido sai"}, {"arquivo": "b.py", "nota": "constantes"}]}]}
        g = guia.normalizar(bruto, self.diff, self.repo)
        p1, p2, resto = g["paradas"]
        self.assertEqual([t["legenda"] for t in p1["trechos"]], ["o meio"])
        self.assertEqual(p1["trechos"][0]["codigo"], "nova 20\nnova 21\nnova 22")
        self.assertEqual(p1["atencao"]["tipo"], "contrato")
        self.assertIsNone(p2["atencao"])
        self.assertEqual([a["arquivo"] for a in p2["arquivos"]], ["b.py"])
        self.assertEqual([a["arquivo"] for a in resto["arquivos"]], ["velho.txt"])
        self.assertEqual((g["arquivos"], g["faltaram"]), (3, 1))

    def test_resposta_sem_parada_nao_vira_guia(self):
        for bruto in (None, {}, {"paradas": []}, {"paradas": [{"titulo": ""}]}, ["x"]):
            self.assertIsNone(guia.normalizar(bruto, self.diff, self.repo))


class NoRevisor(Repo):
    def rodar(self, respostas, **task):
        chamadas = []

        def agent(agent_id, prompt, repo, mcp, log, timeout=0, model=None, limits=None, step=None, envelope=None, schema=None, externos=None, **kw):
            chamadas.append({"agent": agent_id, "model": model, "schema": schema, "prompt": prompt})
            r = respostas[len(chamadas) - 1]
            if isinstance(r, Exception):
                raise r
            return 0, "```json\n" + json.dumps(r) + "\n```"
        t = {"key": "critique", "step": "critique", "prompt": "Revise:\n{{diff}}", "diff_max": 60000, "limits": {"max_turns": 10},
             "reviewer": {"agent": "codex", "model": "gpt-5"}, "job": {"id": 7, "agent": "claude-code", "issue": "x", "title": "Valor"}, **task}
        with mock.patch.object(steps, "workdir", return_value=self.repo), mock.patch.object(steps, "base_ref", return_value=self.base), \
                mock.patch.object(steps, "audit"), mock.patch.object(steps, "run_agent", side_effect=agent):
            return steps.step_critique(t, lambda _: None), chamadas

    APROVA = {"veredito": "aprovar", "resumo": "ok", "achados": []}
    GUIA = {"paradas": [{"titulo": "O valor novo", "resumo": "r", "atencao": None,
                         "trechos": [{"arquivo": "b.py", "inicio": 1, "fim": 3, "legenda": "l"}], "arquivos": []}]}

    def test_aprovado_traz_o_guia_do_modelo_barato(self):
        out, chamadas = self.rodar([self.APROVA, self.GUIA], guia={"agent": "codex", "model": "barato"})
        self.assertEqual((chamadas[1]["model"], chamadas[1]["schema"] is not None), ("barato", True))
        self.assertIn("Valor", chamadas[1]["prompt"])
        self.assertEqual(out["guia"]["paradas"][0]["trechos"][0]["codigo"], "x = 1\ny = 2\nz = 3")
        self.assertEqual(out["veredito"], "aprovar")

    def test_mudar_nao_pede_guia_e_guia_que_falha_nao_derruba(self):
        mudar = {"veredito": "mudar", "resumo": "x", "achados": [{"gravidade": "bloqueante", "arquivo": "b.py", "linha": 1, "texto": "t"}]}
        out, chamadas = self.rodar([mudar], guia={"agent": "codex"})
        self.assertEqual((len(chamadas), "guia" in out), (1, False))
        out, chamadas = self.rodar([self.APROVA, RuntimeError("caiu")], guia={"agent": "codex"})
        self.assertEqual((len(chamadas), out["veredito"], "guia" in out), (2, "aprovar", False))
        out, chamadas = self.rodar([self.APROVA])
        self.assertEqual((len(chamadas), "guia" in out), (1, False))


if __name__ == "__main__":
    unittest.main()
