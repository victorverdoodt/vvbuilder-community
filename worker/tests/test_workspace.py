"""O ambiente por workspace (`"sandbox": "workspace"`, workspace.py): só no modo local, os caches, os navegadores e o
banco do repositório numa pasta que fica entre os jobs, o espelho Git no clone e a faxina.

    cd worker && python3 -m unittest tests.test_workspace
"""

import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from vvbuilder_worker import manifest, sandbox, workspace


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
                          env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                               "GIT_COMMITTER_EMAIL": "t@t"}).stdout


def escrever(caminho, texto):
    with open(caminho, "w") as f:
        f.write(texto)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        data = os.path.join(self.tmp, "data")
        for mod in (workspace, sandbox):
            p = mock.patch.object(mod, "DATA", data)
            p.start()
            self.addCleanup(p.stop)
        self.data = data
        self.job_repo = os.path.join(sandbox.job_dir(7), "repo")
        os.makedirs(self.job_repo)

    def pedir(self, valor="workspace"):
        with open(os.path.join(self.job_repo, "vvbuilder.json"), "w") as f:
            json.dump({"sandbox": valor}, f)

    def local(self, sim=True):
        p = mock.patch.dict(os.environ, {"TENANT_ENABLED": "false" if sim else "true"})
        p.start()
        self.addCleanup(p.stop)


class Ligado(Base):
    def test_so_no_modo_local_e_quando_o_repositorio_pede(self):
        self.local()
        self.assertFalse(workspace.ligado("loja", self.job_repo))  # sem vvbuilder.json
        self.pedir("job")
        self.assertFalse(workspace.ligado("loja", self.job_repo))
        self.pedir()
        self.assertTrue(workspace.ligado("loja", self.job_repo))
        self.assertTrue(os.path.isdir(os.path.join(self.data, "workspace", "loja", "cache")))

    def test_com_o_tenant_a_opcao_e_recusada_com_aviso(self):
        self.local(False)
        self.pedir()
        linhas = []
        self.assertFalse(workspace.ligado("loja", self.job_repo, linhas.append))
        self.assertIn("só no modo local", linhas[0])
        self.assertFalse(os.path.exists(os.path.join(self.data, "workspace")))

    def test_o_sandbox_monta_a_pasta_e_aponta_os_caches_para_ela(self):
        self.local()
        self.pedir()
        args = sandbox.run_args(7, repo="loja")
        p = workspace.pasta("loja")
        self.assertIn(f"XDG_CACHE_HOME={p}/cache", args)
        self.assertIn(f"npm_config_cache={p}/cache/npm", args)
        self.assertIn(f"PLAYWRIGHT_BROWSERS_PATH={p}/pw-browsers", args)
        self.assertIn(f"{workspace.ENV}={p}", args)
        self.assertTrue(any(a.endswith(f"dst={p}") for a in args), "a pasta do workspace montada no mesmo caminho")
        # O job ao lado, sem o pedido, segue com o HOME e os navegadores dele.
        self.pedir("job")
        args = sandbox.run_args(7, repo="loja")
        self.assertIn(f"PLAYWRIGHT_BROWSERS_PATH={sandbox.job_dir(7)}/.pw-browsers", args)
        self.assertFalse(any(a.endswith(f"dst={p}") for a in args))


class Manifesto(Base):
    def test_valores_aceitos(self):
        self.assertEqual(manifest.load(self.job_repo).sandbox, "job")  # sem arquivo: o padrão
        self.pedir()
        with open(os.path.join(self.job_repo, "vvbuilder.json"), "w") as f:
            json.dump({"sandbox": "workspace", "test": {"command": ["true"]}}, f)
        self.assertEqual(manifest.load(self.job_repo).sandbox, "workspace")
        with open(os.path.join(self.job_repo, "vvbuilder.json"), "w") as f:
            json.dump({"sandbox": "maquina", "test": {"command": ["true"]}}, f)
        with self.assertRaises(manifest.ManifestError):
            manifest.load(self.job_repo)


class Faxina(Base):
    def test_sai_so_o_que_nenhum_job_usa_ha_dias(self):
        workspace.garantir("velho")
        workspace.garantir("novo")
        antigo = time.time() - (workspace.DIAS + 1) * 86400
        os.utime(os.path.join(workspace.pasta("velho"), workspace.MARCA), (antigo, antigo))
        self.assertEqual(workspace.faxina(), ["velho"])
        self.assertTrue(os.path.isdir(workspace.pasta("novo")))


class Espelho(Base):
    def test_clone_pelo_espelho_atualizado(self):
        origem = os.path.join(self.tmp, "origem")
        os.makedirs(origem)
        git(origem, "init", "-q", "-b", "main")
        escrever(os.path.join(origem, "a"), "1")
        git(origem, "add", ".")
        git(origem, "commit", "-qm", "1")
        workspace.garantir("loja")
        chamar = lambda args, cwd, cfg=None: git(cwd, *args)  # noqa: E731
        esp = workspace.espelho("loja", origem, chamar, {})
        self.assertTrue(os.path.isdir(esp))
        escrever(os.path.join(origem, "a"), "2")
        git(origem, "commit", "-qam", "2")
        workspace.espelho("loja", origem, chamar, {})  # o segundo job: fetch, não clone
        self.assertEqual(git(esp, "rev-parse", "main"), git(origem, "rev-parse", "main"))
        # Sem a origem, o espelho falha quieto e o clone segue sem ele.
        self.assertIsNone(workspace.espelho("outro", os.path.join(self.tmp, "nada"), chamar, {}))


@unittest.skipIf(os.geteuid() == 0, "o initdb não roda como root")
@unittest.skipUnless(shutil.which("initdb") or os.path.isdir("/usr/lib/postgresql"), "sem o Postgres na máquina")
class Banco(Base):
    def setUp(self):
        super().setUp()
        self.raiz = workspace.garantir("loja")
        self.env = mock.patch.dict(os.environ, {workspace.ENV: self.raiz})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.linhas = []

    def rodada(self):
        spec = manifest.Manifest(test=None, app=None, health="/", start_timeout=1, services={"postgres": {}}, contract_secrets={},
                                 setup=[], source="t", sandbox="workspace")
        ctx = manifest.Context(1)
        return manifest.start_services(spec, ctx, self.linhas.append), ctx

    def psql(self, ctx, sql):
        pg = manifest._pg_bin()
        return subprocess.run([os.path.join(pg, "psql"), ctx.values["postgres.url"].replace("postgres://", "postgresql://"), "-tAc", sql],
                              capture_output=True, text=True, check=True).stdout.strip()

    def test_cluster_fica_e_o_banco_volta_limpo(self):
        servicos, ctx = self.rodada()
        self.psql(ctx, "CREATE TABLE sobra (x int)")
        # Outro job ao mesmo tempo: o cluster está ocupado, a rodada dele é descartável.
        outro, _ = self.rodada()
        self.assertTrue(any("está com outro job" in x for x in self.linhas))
        for s in outro + servicos:
            s.stop()
        servicos, ctx = self.rodada()
        self.assertIn("cluster reaproveitado", self.linhas[-1])
        self.assertEqual(self.psql(ctx, "SELECT count(*) FROM pg_tables WHERE tablename = 'sobra'"), "0")
        for s in servicos:
            s.stop()


if __name__ == "__main__":
    unittest.main()
