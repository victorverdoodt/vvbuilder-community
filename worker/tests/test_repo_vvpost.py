"""Repositório que vem do VVPost (repo_vvpost.py): os bundles do orquestrador entram no bare na ordem e uma vez só, o job
clona dele como de um repositório local, e a branch entregue volta num bundle só com o que o job fez."""

import os
import subprocess
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import repo_vvpost, steps


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


class RepoDoVvpost(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        dados = mock.patch.object(steps, "DATA", os.path.join(self.tmp.name, "data"))
        dados.start()
        self.addCleanup(dados.stop)
        self.origem = os.path.join(self.tmp.name, "workspace")
        os.makedirs(self.origem)
        git(self.origem, "init", "-q", "-b", "main")
        self.commit("a.txt", "um\n")
        self.servidor: dict[int, tuple[dict, bytes]] = {}
        self.pedidos: list[str] = []
        self.guardado: dict = {}
        self.task = {"repo": {"name": "projeto", "kind": "vvpost", "default_branch": "main"}, "job": {"id": 7}}

    def commit(self, nome, texto):
        with open(os.path.join(self.origem, nome), "w") as f:
            f.write(texto)
        git(self.origem, "add", "-A")
        git(self.origem, "commit", "-q", "-m", nome)
        return git(self.origem, "rev-parse", "HEAD")

    def publicar(self, *revs):
        """O que a página do VVPost faz: um bundle da principal no orquestrador."""
        arquivo = os.path.join(self.tmp.name, "x.bundle")
        git(self.origem, "bundle", "create", "-q", arquivo, "refs/heads/main", *revs)
        with open(arquivo, "rb") as f:
            n = len(self.servidor) + 1
            self.servidor[n] = ({"id": n, "ref": "main", "head": git(self.origem, "rev-parse", "main")}, f.read())

    def api(self, metodo, caminho, corpo=None):
        self.pedidos.append(f"{metodo} {caminho}")
        depois = int(caminho.split("after=")[1])
        return {"bundles": [meta for n, (meta, _) in sorted(self.servidor.items()) if n > depois]}

    def api_bytes(self, metodo, caminho, dados=None):
        self.pedidos.append(f"{metodo} {caminho.split('?')[0]}")
        if metodo == "PUT":
            self.guardado = {"caminho": caminho, "dados": dados}
            return b"{}"
        return self.servidor[int(caminho.rsplit("/", 1)[1])][1]

    def test_sem_nada_do_vvpost_o_passo_para_com_o_caminho(self):
        with self.assertRaisesRegex(RuntimeError, "ainda não mandou o repositório projeto"):
            repo_vvpost.sincronizar(self.task, self.api, self.api_bytes, lambda _: None)

    def test_bundles_na_ordem_uma_vez_so_e_a_branch_volta_so_com_o_job(self):
        logs = []
        self.publicar()
        self.assertEqual(repo_vvpost.sincronizar(self.task, self.api, self.api_bytes, logs.append), 1)
        head1 = git(self.origem, "rev-parse", "HEAD")
        head2 = self.commit("a.txt", "dois\n")
        self.publicar(f"^{head1}")
        self.assertEqual(repo_vvpost.sincronizar(self.task, self.api, self.api_bytes, logs.append), 1)
        self.assertEqual(repo_vvpost.sincronizar(self.task, self.api, self.api_bytes, logs.append), 0)
        bare = repo_vvpost.bare(self.task["repo"])
        self.assertEqual(git(bare, "rev-parse", "main"), head2)
        self.assertIn("GET /repos/projeto/bundles?after=2", self.pedidos)

        # O job clona do bare (como um repositório local), commita e o deliver empurra a branch para ele.
        job = os.path.join(self.tmp.name, "job")
        git(self.tmp.name, "clone", "-q", "--branch", "main", bare, job)
        git(job, "switch", "-q", "-c", "vvbuilder/job-7")
        with open(os.path.join(job, "b.txt"), "w") as f:
            f.write("do job\n")
        git(job, "add", "-A")
        git(job, "commit", "-q", "-m", "job")
        git(job, "push", "-q", "origin", "HEAD:refs/heads/vvbuilder/job-7")
        head_job = git(job, "rev-parse", "HEAD")

        r = repo_vvpost.entregar(self.task, {"branch": "vvbuilder/job-7", "commit": head_job}, self.api_bytes, logs.append)
        self.assertEqual(r["vvpost"]["head"], head_job)
        self.assertIn("/jobs/7/vvpost?branch=vvbuilder%2Fjob-7&head=" + head_job, self.guardado["caminho"])
        # O workspace do VVPost traz a branch: o bundle só pede o que ele já tem.
        arquivo = os.path.join(self.tmp.name, "volta.bundle")
        with open(arquivo, "wb") as f:
            f.write(self.guardado["dados"])
        git(self.origem, "bundle", "verify", "-q", arquivo)
        git(self.origem, "fetch", "-q", arquivo, "refs/heads/vvbuilder/job-7:refs/heads/vvbuilder/job-7")
        self.assertEqual(git(self.origem, "show", "vvbuilder/job-7:b.txt"), "do job")

    def test_outros_repositorios_nao_mudam(self):
        task = {"repo": {"name": "x", "kind": "github"}, "job": {"id": 1}}
        self.assertEqual(repo_vvpost.sincronizar(task, self.api, self.api_bytes, print), 0)
        self.assertEqual(repo_vvpost.entregar(task, {"branch": "b"}, self.api_bytes, print), {"branch": "b"})
        self.assertEqual(self.pedidos, [])


if __name__ == "__main__":
    unittest.main()
