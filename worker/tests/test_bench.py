"""Benchmark no worker: o repositório do caso nasce dos arquivos que o orquestrador manda (o mesmo commit em toda
máquina) e o passo oracle põe o teste oculto na pasta do job, roda e tira, sem mexer no código do job.

    cd worker && python3 -m unittest discover tests
"""

import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import simulated, steps

NODE = shutil.which("node")

APP = "export const soma = (a, b) => a - b\n"
TEST = "import { test } from 'node:test'\nimport assert from 'node:assert/strict'\nimport { soma } from '../src/app.js'\n\ntest('caso: soma', () => assert.equal(soma(2, 3), 5))\n"


def task(job_id: int, seed: dict, **extra) -> dict:
    return {"step": "oracle", "key": "oracle", "job": {"id": job_id, "agent": "simulado", "repo": "bench-soma"},
            "repo": {"name": "bench-soma", "kind": "bench", "default_branch": "main", "clone_url": None, "seed": seed}, **extra}


class Bench(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.patches = [mock.patch.object(steps, "DATA", self.dir.name), mock.patch.object(steps, "tenant", lambda: None)]
        for p in self.patches:
            p.start()
        self.seed = {"hash": "abc123", "files": {"package.json": '{"type": "module"}\n', "src/app.js": APP}}

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.dir.cleanup()

    def test_repositorio_do_caso_tem_o_mesmo_commit_em_toda_maquina(self):
        bare = steps.bench_repo({"name": "bench-soma", "seed": self.seed})
        first = subprocess.run(["git", "rev-parse", "main"], cwd=bare, capture_output=True, text=True, check=True).stdout
        shutil.rmtree(bare)
        again = steps.bench_repo({"name": "bench-soma", "seed": self.seed})
        self.assertEqual(again, bare)
        self.assertEqual(subprocess.run(["git", "rev-parse", "main"], cwd=bare, capture_output=True, text=True, check=True).stdout, first)

    def test_caminho_fora_do_repositorio(self):
        with self.assertRaises(RuntimeError):
            steps.bench_repo({"name": "bench-mau", "seed": {"hash": "x", "files": {"../fora.js": "x"}}})

    @unittest.skipUnless(NODE, "sem node")
    def test_oraculo_roda_e_sai_da_pasta(self):
        oraculo = {"dir": ".vvbuilder-oraculo", "files": {"caso.test.js": TEST}, "command": ["node", "--test", ".vvbuilder-oraculo/caso.test.js"]}
        t = task(41, self.seed, oraculo=oraculo)
        repo = steps.workdir(t)
        r = steps.step_oracle(t, lambda line: None)
        self.assertFalse(r["ok"])
        self.assertEqual((r["pass"], r["fail"]), (0, 1))
        self.assertEqual(r["failed"], ["caso: soma"])
        self.assertFalse(os.path.exists(os.path.join(repo, ".vvbuilder-oraculo")))
        # a correção (o que o simulado recebe) faz o oráculo passar, e a pasta que o agente criou com o mesmo nome volta
        simulated.bench_code(repo, {"erra": False, "files": {"src/app.js": APP.replace("a - b", "a + b")}}, "code", lambda line: None)
        os.makedirs(os.path.join(repo, ".vvbuilder-oraculo"))
        with open(os.path.join(repo, ".vvbuilder-oraculo", "do-agente.txt"), "w") as f:
            f.write("x")
        r = steps.step_oracle(t, lambda line: None)
        self.assertTrue(r["ok"], r["output"])
        self.assertEqual(os.listdir(os.path.join(repo, ".vvbuilder-oraculo")), ["do-agente.txt"])

    def test_sandbox_nao_recebe_os_arquivos_do_caso(self):
        inner = steps.prepare_for_sandbox(task(42, self.seed))
        self.assertNotIn("seed", inner["repo"])


if __name__ == "__main__":
    unittest.main()
