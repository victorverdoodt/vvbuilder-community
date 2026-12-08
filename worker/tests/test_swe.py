"""SWE-bench no worker (swe.py): o repositório da instância só no commit base, a predição com tudo o que o job deixou
(e nada do VVBuilder) e os gates sem o contrato.

    cd worker && python3 -m unittest discover tests
"""

import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import steps, swe


def git(*args: str, cwd: str) -> str:
    env = {**os.environ, **steps.GIT_ENV}
    return subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=True).stdout.strip()


class Swe(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.patches = [mock.patch.object(steps, "DATA", os.path.join(self.dir.name, "data")), mock.patch.object(steps, "tenant", lambda: None)]
        for p in self.patches:
            p.start()
        os.makedirs(steps.DATA)
        # O "GitHub": um commit base e a correção depois dele, que o agente não pode achar.
        self.origem = os.path.join(self.dir.name, "origem")
        os.makedirs(self.origem)
        git("init", "-q", "-b", "master", cwd=self.origem)
        git("config", "uploadpack.allowAnySHA1InWant", "true", cwd=self.origem)
        with open(os.path.join(self.origem, "mod.py"), "w") as f:
            f.write("def soma(a, b):\n    return a - b\n")
        git("add", "-A", cwd=self.origem)
        git("commit", "-q", "-m", "base", cwd=self.origem)
        self.base = git("rev-parse", "HEAD", cwd=self.origem)
        with open(os.path.join(self.origem, "mod.py"), "w") as f:
            f.write("def soma(a, b):\n    return a + b  # a correção\n")
        git("commit", "-q", "-am", "correcao", cwd=self.origem)
        self.futuro = git("rev-parse", "HEAD", cwd=self.origem)
        self.seed = {"hash": self.base[:12], "git": "file://" + self.origem, "commit": self.base}

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.dir.cleanup()

    def clone(self) -> str:
        bare = steps.bench_repo({"name": "bench-x__y-1", "seed": self.seed})
        work = os.path.join(self.dir.name, "work")
        git("clone", "-q", "--branch", "main", bare, work, cwd=self.dir.name)
        return work

    def test_repositorio_so_no_commit_base(self):
        bare = steps.bench_repo({"name": "bench-x__y-1", "seed": self.seed})
        self.assertEqual(git("rev-parse", "main", cwd=bare), self.base)
        r = subprocess.run(["git", "cat-file", "-e", self.futuro], cwd=bare, capture_output=True)
        self.assertNotEqual(r.returncode, 0, "o commit da correção não pode chegar ao repositório do job")
        self.assertEqual(steps.bench_repo({"name": "bench-x__y-1", "seed": self.seed}), bare)

    def test_commit_invalido(self):
        with self.assertRaises(RuntimeError):
            swe.repo_do_commit("bench-x", {"git": "file:///x", "commit": "HEAD"})

    def test_predicao_com_arquivo_novo_e_sem_o_vvbuilder(self):
        work = self.clone()
        with open(os.path.join(work, "mod.py"), "w") as f:
            f.write("def soma(a, b):\n    return a + b\n")
        os.makedirs(os.path.join(work, "pkg"))
        with open(os.path.join(work, "pkg", "novo.py"), "w") as f:
            f.write("X = 1\n")
        git("add", "mod.py", cwd=work)
        git("commit", "-q", "-m", "job", cwd=work)  # parte commitada, parte não: as duas entram
        os.makedirs(os.path.join(work, ".vvbuilder", "gates"))
        with open(os.path.join(work, ".vvbuilder", "gates", "x.log"), "w") as f:
            f.write("log")
        out = swe.predicao(work, {"tipo": "predicao", "base": self.base}, lambda _: None)
        self.assertTrue(out["ok"])
        self.assertEqual(sorted(out["arquivos"]), ["mod.py", "pkg/novo.py"])
        self.assertIn("+    return a + b", out["patch"])
        self.assertNotIn(".vvbuilder", out["patch"])
        self.assertEqual(git("status", "--porcelain", "--untracked-files=no", cwd=work), "", "o índice do job não muda")
        # O patch aplica no commit base, como o harness faz.
        alvo = os.path.join(self.dir.name, "alvo")
        git("clone", "-q", "--branch", "main", steps.bench_repo({"name": "bench-x__y-1", "seed": self.seed}), alvo, cwd=self.dir.name)
        subprocess.run(["git", "apply", "-"], cwd=alvo, input=out["patch"], text=True, check=True)
        self.assertTrue(os.path.isfile(os.path.join(alvo, "pkg", "novo.py")))

    def test_predicao_vazia(self):
        out = swe.predicao(self.clone(), {"tipo": "predicao", "base": self.base}, lambda _: None)
        self.assertFalse(out["ok"])
        self.assertEqual(out["patch"], "")

    def test_gates(self):
        work = self.clone()
        task = {"job": {"id": 1}, "repo": {"name": "bench-x__y-1", "kind": "bench", "swe": {"base": self.base}}, "_pasta": work}
        with mock.patch.object(steps, "audit", lambda *a, **k: None):
            self.assertFalse(swe.gates(task, work, lambda _: None)["ok"])  # nada mudou
            with open(os.path.join(work, "mod.py"), "w") as f:
                f.write("def soma(a, b):\n    return a +\n")
            r = swe.gates(task, work, lambda _: None)
            self.assertFalse(r["gates"]["sintaxe"]["ok"])
            with open(os.path.join(work, "mod.py"), "w") as f:
                f.write("def soma(a, b):\n    return a + b\n")
            r = swe.gates(task, work, lambda _: None)
            self.assertTrue(r["ok"], r)
            self.assertFalse(os.path.exists(os.path.join(work, "__pycache__")))


if __name__ == "__main__":
    unittest.main()


class Ambiente(Swe):
    """O ambiente do projeto (ambiente_swe.py): a imagem do harness, o diff do job pela entrada e o MCP."""

    def test_imagem_do_harness(self):
        from vvbuilder_worker import ambiente_swe
        self.assertEqual(ambiente_swe.imagem("django__django-11790"), "swebench/sweb.eval.x86_64.django_1776_django-11790:latest")

    def test_roda_com_o_diff_atual(self):
        from vvbuilder_worker import ambiente_swe
        work = self.clone()
        with open(os.path.join(work, "mod.py"), "w") as f:
            f.write("def soma(a, b):\n    return a + b\n")
        chamadas = []

        real = subprocess.run

        def fake(cmd, **kw):
            if cmd[0] != "docker":
                return real(cmd, **kw)  # o git do diff roda de verdade
            chamadas.append((cmd, kw))
            return subprocess.CompletedProcess(cmd, 0, stdout="1 passed\n", stderr="")
        with mock.patch.object(ambiente_swe, "_garantir_imagem", lambda img: None), mock.patch.object(subprocess, "run", fake):
            out = ambiente_swe.rodar_em(work, self.base, "x__y-1", "python -m pytest -q", timeout=99999)
        cmd, kw = chamadas[0]
        self.assertEqual(out["codigo"], 0)
        self.assertTrue(out["diff_aplicado"])
        self.assertIn("+    return a + b", kw["input"])
        self.assertEqual(kw["timeout"], ambiente_swe.TIMEOUT_MAX)
        self.assertIn("none", cmd[cmd.index("--network") + 1])
        self.assertIn('"python -m pytest -q"', cmd[-1])
        self.assertIn("conda activate testbed", cmd[-1])

    def test_rota_so_para_job_registrado(self):
        from vvbuilder_worker import ambiente_swe
        self.assertEqual(ambiente_swe.atender(424242, b"{}")[0], 404)

    def test_comando_longo_volta_com_id_e_aguardar_pega_o_resultado(self):
        import threading
        from vvbuilder_worker import ambiente_swe, steps
        solta = threading.Event()

        def lento(*a):
            solta.wait(5)
            return {"codigo": 0, "saida": "ok", "segundos": 1, "diff_aplicado": False}
        ambiente_swe.registrar(4343, "x__y-1", self.base)
        with mock.patch.object(ambiente_swe, "rodar_em", lento), mock.patch.object(steps, "workdir_path", return_value=self.clone()):
            st, out = ambiente_swe.atender(4343, b'{"comando": "pytest"}', espera=0.05)
            self.assertEqual(st, 200)
            ident = out["pendente"]
            self.assertEqual(ambiente_swe.atender(9999, json.dumps({"id": ident}).encode(), espera=0.05)[0], 404)  # outro job
            self.assertIn("pendente", ambiente_swe.atender(4343, json.dumps({"id": ident}).encode(), espera=0.05)[1])
            solta.set()
            st, out = ambiente_swe.atender(4343, json.dumps({"id": ident}).encode(), espera=5)
        self.assertEqual(out["saida"], "ok")
        self.assertEqual(ambiente_swe.atender(4343, json.dumps({"id": ident}).encode(), espera=0.05)[0], 404)  # já entregue

    def test_mcp_liga_so_no_swe(self):
        from vvbuilder_worker import mcps
        self.assertIn("ambiente", mcps.do_passo({"step": "code", "repo": {"swe": {"base": self.base, "instancia": "x__y-1"}}}))
        self.assertNotIn("ambiente", mcps.do_passo({"step": "code", "repo": {"name": "loja"}}))

    def test_mcp_ferramenta(self):
        from vvbuilder_worker import ambiente_mcp
        lista = ambiente_mcp.responder({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        self.assertEqual([x["name"] for x in lista["result"]["tools"]], ["rodar_no_ambiente", "aguardar_ambiente"])
        texto, erro = ambiente_mcp.texto({"pendente": "amb-1", "segundos": 45})
        self.assertFalse(erro)
        self.assertIn('aguardar_ambiente(id="amb-1")', texto)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("VVBUILDER_AMBIENTE_URL", None)
            r = ambiente_mcp.responder({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "rodar_no_ambiente", "arguments": {"comando": "ls"}}})
        self.assertTrue(r["result"]["isError"])
        self.assertEqual(ambiente_mcp.texto({"codigo": 1, "segundos": 2, "saida": "F", "diff_aplicado": True})[0], "[saiu com 1 em 2 s]\nF")
