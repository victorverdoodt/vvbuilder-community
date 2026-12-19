"""Repositório que vem do VVPost (repo_vvpost.py): os bundles do orquestrador entram no bare na ordem e uma vez só, o job
clona dele como de um repositório local, e a branch entregue volta num bundle só com o que o job fez."""

import os
import subprocess
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import repo_vvpost, steps


def git(cwd, *args):
    r = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, capture_output=True, text=True)
    if r.returncode != 0:  # o erro do git no relatório do teste, não só o código de saída
        raise AssertionError(f"git {' '.join(args)} saiu com {r.returncode}: {r.stderr.strip()[-1500:]}")
    return r.stdout.strip()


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
        with mock.patch.object(repo_vvpost, "ESPERA_PRIMEIRO_S", 0),                 self.assertRaisesRegex(RuntimeError, "ainda não mandou o repositório projeto"):
            repo_vvpost.sincronizar(self.task, self.api, self.api_bytes, lambda _: None)

    def test_o_primeiro_envio_que_chega_logo_depois_vale(self):
        """O VVPost manda os commits logo depois de abrir a conversa: o turno espera o primeiro bundle em vez de falhar."""
        api, voltas = self.api, []

        def chega_na_segunda(metodo, caminho, corpo=None):
            voltas.append(caminho)
            if len(voltas) == 2:
                self.publicar()
            return api(metodo, caminho, corpo)
        with mock.patch.object(repo_vvpost.time, "sleep"):
            self.assertEqual(repo_vvpost.sincronizar(self.task, chega_na_segunda, self.api_bytes, lambda _: None), 1)
        self.assertEqual(len(voltas), 2)

    def test_recusa_commit_diferente_do_anunciado(self):
        self.publicar()
        self.servidor[1][0]["head"] = "f" * 40
        with self.assertRaisesRegex(RuntimeError, "commit anunciado"):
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

    def test_regressao_o_bare_nao_repacota_em_segundo_plano(self):
        # O clone do job copia os packs do bare; a manutenção automática do Git (gc ou o maintenance geométrico do Git
        # 2.5x, que o fetch dispara em segundo plano) apagava um pack no meio da cópia: "failed to copy file ... .rev".
        self.publicar()
        repo_vvpost.sincronizar(self.task, self.api, self.api_bytes, print)
        bare = repo_vvpost.bare(self.task["repo"])
        self.assertEqual(git(bare, "config", "gc.auto"), "0")
        self.assertEqual(git(bare, "config", "maintenance.auto"), "false")
        self.assertEqual(git(bare, "config", "receive.autogc"), "false")
        # O fetch dos bundles também pede sem manutenção, para o bare que já existia antes desta configuração.
        chamadas = []
        original = steps.git
        with mock.patch.object(steps, "git", side_effect=lambda args, *a, **k: (chamadas.append(args), original(args, *a, **k))[1]):
            head1 = git(self.origem, "rev-parse", "HEAD")
            self.commit("c.txt", "tres\n")
            self.publicar(f"^{head1}")
            repo_vvpost.sincronizar(self.task, self.api, self.api_bytes, print)
        self.assertTrue(any(c[0] == "fetch" and "--no-auto-maintenance" in c for c in chamadas), chamadas)

    def test_a_previa_leva_o_diff_sem_mexer_na_pasta_do_job(self):
        self.publicar()
        repo_vvpost.sincronizar(self.task, self.api, self.api_bytes, print)
        job = os.path.join(steps.DATA, "work", "job-7", "repo")
        os.makedirs(os.path.dirname(job))
        git(self.tmp.name, "clone", "-q", "--branch", "main", repo_vvpost.bare(self.task["repo"]), job)
        git(job, "switch", "-q", "-c", "vvbuilder/job-7")
        with open(os.path.join(job, "a.txt"), "w") as f:
            f.write("mudado\n")
        with open(os.path.join(job, "novo.txt"), "w") as f:
            f.write("novo\n")
        os.makedirs(os.path.join(job, "evidencias", "midia"))
        with open(os.path.join(job, "evidencias", "midia", "x.png"), "w") as f:
            f.write("captura")
        status_antes = git(job, "status", "--porcelain")
        r = repo_vvpost.previa(self.task, self.api_bytes, print)
        # A pasta, o index e a branch do job ficam como estavam, e a ref da prévia some.
        self.assertEqual(git(job, "status", "--porcelain"), status_antes)
        self.assertEqual(git(job, "symbolic-ref", "--short", "HEAD"), "vvbuilder/job-7")
        self.assertEqual(git(job, "for-each-ref", "refs/vvbuilder"), "")
        self.assertIn(f"/jobs/7/vvpost/previa?head={r['head']}&base=main", self.guardado["caminho"])
        # O workspace do VVPost lê o diff da prévia contra a principal dele.
        arquivo = os.path.join(self.tmp.name, "previa.bundle")
        with open(arquivo, "wb") as f:
            f.write(self.guardado["dados"])
        git(self.origem, "fetch", "-q", arquivo, f"{repo_vvpost.PREVIA}:refs/vvpost/review/x")
        self.assertEqual(git(self.origem, "diff", "--name-status", "main", "refs/vvpost/review/x").split("\n"), ["M\ta.txt", "A\tnovo.txt"])

    def test_previa_da_conversa_sem_anexos(self):
        self.publicar()
        repo_vvpost.sincronizar(self.task, self.api, self.api_bytes, print)
        job = os.path.join(steps.DATA, "work", "job-7", "repo")
        os.makedirs(os.path.dirname(job))
        git(self.tmp.name, "clone", "-q", "--branch", "main", repo_vvpost.bare(self.task["repo"]), job)
        os.makedirs(os.path.join(job, ".vvbuilder-anexos"))
        for name in ("nova.txt", ".vvbuilder-anexos/privado.txt"):
            with open(os.path.join(job, name), "w") as arq:
                arq.write("teste")
        r = repo_vvpost.previa({**self.task, "step": "conversa"}, self.api_bytes, print)
        nomes = git(job, "ls-tree", "-r", "--name-only", r["head"])
        self.assertIn("nova.txt", nomes)
        self.assertNotIn("privado.txt", nomes)

    def test_a_verificacao_da_conversa_nao_manda_previa(self):
        # Os gates pedidos na conversa (orquestrador conversa_verificar.py) não são a aprovação de um job.
        self.publicar()
        repo_vvpost.sincronizar(self.task, self.api, self.api_bytes, print)
        job = os.path.join(steps.DATA, "work", "job-7", "repo")
        os.makedirs(os.path.dirname(job))
        git(self.tmp.name, "clone", "-q", "--branch", "main", repo_vvpost.bare(self.task["repo"]), job)
        with open(os.path.join(job, "a.txt"), "w") as f:
            f.write("mudado na conversa\n")
        self.guardado.clear()
        self.assertIsNone(repo_vvpost.previa({**self.task, "conversa": True}, self.api_bytes, print))
        self.assertEqual(self.guardado, {})

    def test_sem_pasta_do_job_nao_ha_previa(self):
        self.assertIsNone(repo_vvpost.previa(self.task, self.api_bytes, print))
        self.assertIsNone(repo_vvpost.previa({**self.task, "repo": {"name": "x", "kind": "github"}}, self.api_bytes, print))
        self.assertEqual(self.pedidos, [])

    def test_outros_repositorios_nao_mudam(self):
        task = {"repo": {"name": "x", "kind": "github"}, "job": {"id": 1}}
        self.assertEqual(repo_vvpost.sincronizar(task, self.api, self.api_bytes, print), 0)
        self.assertEqual(repo_vvpost.entregar(task, {"branch": "b"}, self.api_bytes, print), {"branch": "b"})
        self.assertEqual(self.pedidos, [])


if __name__ == "__main__":
    unittest.main()
