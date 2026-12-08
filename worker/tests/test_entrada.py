"""A entrada do usuário (entrada.py), a montagem dela no sandbox e o commit inicial do repositório vazio (steps.start_empty).

    cd worker && python3 -m unittest discover tests
"""

import os
import subprocess
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import entrada, sandbox, steps


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout


class Entrada(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = os.path.join(self.tmp.name, "entrada")
        self.pasta = os.path.join(self.dir, "dono__dw3")
        os.makedirs(self.pasta)
        with open(os.path.join(self.pasta, "rom.bin"), "wb") as f:
            f.write(b"\x00PS-X EXE" * 100)
        self.patch = mock.patch.object(entrada, "DIR", self.dir)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_repositorios_ligados_pelo_gerente(self):
        chamadas = []

        def git(args, cwd, auth=None):
            chamadas.append((args, cwd, auth))
            if args[0] == "clone":
                os.makedirs(os.path.join(args[-1], ".git"))
            return ""
        task = {"repo": {"name": "dono/dw3", "token": "t"}, "job": {"id": 1},
                "recursos": [{"tipo": "repositorio", "ref": "parceira/app"}, {"tipo": "pagina", "ref": "https://x"}, {"tipo": "repositorio", "ref": "../x"}]}
        logs = []
        self.assertEqual(entrada.ligar_repositorios(task, git, logs.append), ["parceira__app"])
        self.assertEqual(chamadas[0][0][:4], ["clone", "-q", "--depth", "1"])
        self.assertEqual((chamadas[0][0][-2], chamadas[0][2]), ("https://github.com/parceira/app.git", task["repo"]))
        self.assertTrue(any("inválido" in l for l in logs))
        self.assertEqual(entrada.repositorios(self.pasta), ["parceira__app"])
        # Já clonado: atualiza em vez de clonar de novo; e a pasta de entrada só com repositórios conta como entrada.
        entrada.ligar_repositorios(task, git, logs.append)
        self.assertEqual(chamadas[-2][0][2], "fetch")
        os.remove(os.path.join(self.pasta, "rom.bin"))
        self.assertEqual(entrada.pasta_repo("dono/dw3"), self.pasta)
        nota = entrada.nota([], ["parceira__app"])
        self.assertIn("/entrada/repos", nota)
        self.assertIn("parceira__app", nota)
        self.assertEqual(entrada.nota([], []), "")
        self.assertEqual(entrada.ligar_repositorios({"recursos": []}, git, logs.append), [])

    def test_pasta_e_arquivos(self):
        self.assertEqual(entrada.pasta_repo("dono/dw3"), self.pasta)
        self.assertIsNone(entrada.pasta_repo("outro"))
        itens = entrada.arquivos(self.pasta)
        self.assertEqual([(i["nome"], i["tamanho"]) for i in itens], [("rom.bin", 900)])
        self.assertIn("entra no repositório", entrada.nota(itens))
        self.assertIn(itens[0]["sha256"], entrada.nota(itens))
        self.assertEqual(entrada.nota([]), "")

    def test_guarda_tira_a_copia_e_deixa_o_resto(self):
        repo = os.path.join(self.tmp.name, "repo")
        os.makedirs(os.path.join(repo, "src"))
        git("init", "-q", cwd=repo)
        with open(os.path.join(repo, "src", "copia.dat"), "wb") as f:
            f.write(open(os.path.join(self.pasta, "rom.bin"), "rb").read())
        with open(os.path.join(repo, "src", "main.c"), "w") as f:
            f.write("int main(void) { return 0; }\n")
        git("add", "src/copia.dat", cwd=repo)
        tirados = entrada.guarda(repo, entrada.arquivos(self.pasta), lambda _: None)
        self.assertEqual(tirados, ["src/copia.dat"])
        self.assertFalse(os.path.exists(os.path.join(repo, "src", "copia.dat")))
        self.assertTrue(os.path.exists(os.path.join(repo, "src", "main.c")))
        self.assertNotIn("copia.dat", git("status", "--porcelain", cwd=repo))

    def test_sandbox_monta_so_para_leitura(self):
        with mock.patch.object(sandbox, "VOLUME", "vol"):
            args = " ".join(sandbox._mount_args(7, "dono/dw3"))
            self.assertIn("dst=/entrada,volume-subpath=entrada/dono__dw3,readonly", args)
            self.assertNotIn("/entrada", " ".join(sandbox._mount_args(7, "outro")))

    def test_local_no_sandbox_e_no_processo(self):
        task = {"repo": {"name": "dono/dw3"}, "job": {"repo": "dono/dw3"}}
        with mock.patch.dict(os.environ, {"VVBUILDER_INSIDE_SANDBOX": "1", "VVBUILDER_ENTRADA": "/entrada"}):
            self.assertEqual(entrada.local(task), "/entrada")
        env = {k: v for k, v in os.environ.items() if k not in ("VVBUILDER_INSIDE_SANDBOX", "VVBUILDER_ENTRADA")}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(entrada.local(task), self.pasta)


class GatesNoPlanejamento(unittest.TestCase):
    def test_so_o_planejamento_cria_os_gates_que_faltam(self):
        with tempfile.TemporaryDirectory() as repo:
            git("init", "-q", cwd=repo)
            with open(os.path.join(repo, "README.md"), "w") as f:
                f.write("x\n")
            git("add", ".", cwd=repo)
            git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x", cwd=repo)
            for criar, esperado in ((True, []), (False, ["vvbuilder.json"])):
                with open(os.path.join(repo, "vvbuilder.json"), "w") as f:
                    f.write("{}")
                self.assertEqual(steps.restore_gate_files(repo, lambda _: None, criar=criar), esperado)
            self.assertFalse(os.path.exists(os.path.join(repo, "vvbuilder.json")))


class RepoVazio(unittest.TestCase):
    def test_commit_inicial_na_branch_padrao(self):
        with tempfile.TemporaryDirectory() as d:
            bare = os.path.join(d, "vazio.git")
            git("init", "-q", "--bare", bare, cwd=d)
            with mock.patch.object(steps, "DATA", d):
                steps.start_empty(bare, {"name": "dono/vazio", "default_branch": "main"}, lambda _: None)
            files = git("ls-tree", "--name-only", "main", cwd=bare).split()
            self.assertEqual(sorted(files), [".gitignore", "README.md"])
            self.assertIn("/entrada/", git("show", "main:.gitignore", cwd=bare))


if __name__ == "__main__":
    unittest.main()
