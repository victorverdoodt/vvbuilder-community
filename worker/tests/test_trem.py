"""O trem de merge no worker (trem.py): os grupos "lote" saem dos gates do item e rodam na integração, que junta a
principal com os PRs do lote na ordem e tira do lote o PR que conflita:

    cd worker && python3 -m unittest discover tests
"""

import json
import os
import subprocess
import tempfile
import unittest

from vvbuilder_worker import manifest, steps, trem

VVB = {"app": {"command": ["true"]}, "test": {"command": ["python3", "-c", "import sys; sys.exit(3)"], "grupos": [
    {"nome": "rapido", "command": ["python3", "-c", "pass"], "depende": ["src/**"]},
    {"nome": "pesado", "command": ["python3", "-c", "import sys; sys.exit(1)"], "depende": ["src/**"], "lote": True}]}}


def sh(*args, cwd):
    subprocess.run(args, cwd=cwd, check=True, capture_output=True, env={**os.environ, **steps.GIT_ENV})


class Lote(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = self.tmp.name
        with open(os.path.join(self.repo, "vvbuilder.json"), "w") as f:
            json.dump(VVB, f)

    def tearDown(self):
        self.tmp.cleanup()

    def test_lote_precisa_ser_booleano(self):
        dados = json.loads(json.dumps(VVB))
        dados["test"]["grupos"][1]["lote"] = "sim"
        with open(os.path.join(self.repo, "vvbuilder.json"), "w") as f:
            json.dump(dados, f)
        with self.assertRaisesRegex(manifest.ManifestError, "lote deve ser true ou false"):
            manifest.load(self.repo)

    def test_sem_trem_o_grupo_de_lote_fica_nos_gates(self):
        spec = manifest.load(self.repo)
        self.assertEqual(trem.adiar_lote(spec, {}, lambda _: None), [])
        self.assertEqual([g["nome"] for g in spec.grupos], ["rapido", "pesado"])

    def test_com_trem_o_item_roda_so_os_outros_grupos_e_nao_o_comando_inteiro(self):
        spec = manifest.load(self.repo)
        linhas = []
        self.assertEqual(trem.adiar_lote(spec, {"trem": True}, linhas.append), ["pesado"])
        r = steps.testes_inteiros(self.repo, spec, manifest.Context(0), linhas.append)
        self.assertTrue(r["ok"])  # o pesado (que falha) e o test.command (que sai com 3) não rodaram
        self.assertEqual(list(r["grupos"]), ["rapido"])
        self.assertTrue(any("ficam para o lote" in l or "fica(m) para o lote" in l for l in linhas))


class Integrar(unittest.TestCase):
    """Um "origin" local com refs/pull/<n>/head, como o GitHub."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = self.tmp.name
        self.origin = os.path.join(base, "origin.git")
        sem = os.path.join(base, "sem")
        sh("git", "init", "-q", "--bare", "-b", "main", self.origin, cwd=base)
        sh("git", "clone", "-q", self.origin, sem, cwd=base)
        self.escrever(sem, "a.txt", "um\n")
        self.escrever(sem, "b.txt", "um\n")
        sh("git", "add", ".", cwd=sem)
        sh("git", "commit", "-q", "-m", "inicio", cwd=sem)
        sh("git", "push", "-q", "origin", "HEAD:main", cwd=sem)
        for n, arquivo, texto in ((1, "a.txt", "pr1\n"), (2, "b.txt", "pr2\n"), (3, "a.txt", "pr3\n")):
            sh("git", "checkout", "-q", "-B", f"pr{n}", "origin/main", cwd=sem)
            self.escrever(sem, arquivo, texto)
            sh("git", "commit", "-q", "-am", f"pr {n}", cwd=sem)
            sh("git", "push", "-q", "origin", f"HEAD:refs/pull/{n}/head", cwd=sem)
        self.repo = os.path.join(base, "job")
        sh("git", "clone", "-q", self.origin, self.repo, cwd=base)

    def tearDown(self):
        self.tmp.cleanup()

    def escrever(self, pasta, nome, texto):
        with open(os.path.join(pasta, nome), "w") as f:
            f.write(texto)

    def ler(self, nome):
        with open(os.path.join(self.repo, nome)) as f:
            return f.read()

    def integrar(self, prs, base=None):
        task = {"integrar": {"prs": prs, "base": base}, "repo": {"default_branch": "main"}}
        return trem.integrar(self.repo, task, steps.git, "vvbuilder/job-9", steps.GIT_ENV, lambda _: None)

    def test_junta_os_prs_na_ordem_e_tira_o_que_conflita(self):
        r = self.integrar([1, 2, 3])
        self.assertEqual(r["incluidos"], [1, 2])
        self.assertEqual([c["pr"] for c in r["conflitados"]], [3])
        self.assertEqual(r["conflitados"][0]["arquivos"], ["a.txt"])
        # O #3 junta limpo na principal: o conflito é só com o #1, antes no lote (DW3, trem 457).
        self.assertTrue(r["conflitados"][0]["com_lote"])
        self.assertEqual((self.ler("a.txt"), self.ler("b.txt")), ("pr1\n", "pr2\n"))
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".git", "MERGE_HEAD")))
        self.assertEqual(trem.lida(self.repo), r)

    def test_o_prefixo_parte_da_mesma_base_e_o_mesmo_pedido_nao_refaz(self):
        r = self.integrar([1, 2, 3])
        self.escrever(self.repo, "b.txt", "mexido pelos gates\n")
        de_novo = self.integrar([1, 2, 3], r["base"])
        self.assertEqual(de_novo["head"], r["head"])
        self.assertEqual(self.ler("b.txt"), "mexido pelos gates\n")  # o mesmo pedido: a pasta fica como está
        p = self.integrar([2], r["base"])
        self.assertEqual((p["incluidos"], p["base"]), ([2], r["base"]))
        self.assertEqual((self.ler("a.txt"), self.ler("b.txt")), ("um\n", "pr2\n"))

    def test_conflito_com_a_principal_nao_e_so_com_o_lote(self):
        outro = os.path.join(self.tmp.name, "outro")
        sh("git", "clone", "-q", self.origin, outro, cwd=self.tmp.name)
        self.escrever(outro, "a.txt", "main mudou\n")
        sh("git", "commit", "-q", "-am", "main", cwd=outro)
        sh("git", "push", "-q", "origin", "HEAD:main", cwd=outro)
        r = self.integrar([2, 3])
        self.assertEqual(r["incluidos"], [2])
        self.assertEqual([c["pr"] for c in r["conflitados"]], [3])
        self.assertNotIn("com_lote", r["conflitados"][0])

    def test_pr_que_nao_existe_sai_do_lote(self):
        r = self.integrar([7, 1])
        self.assertEqual(r["incluidos"], [1])
        self.assertIn("não foi buscado", r["conflitados"][0]["motivo"])


if __name__ == "__main__":
    unittest.main()
