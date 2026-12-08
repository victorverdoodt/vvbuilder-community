"""Admissão das vagas extras das faixas (carga.py), os limites do sandbox por passo (sandbox.limites) e as vagas em
WORKER_LANES (main.lanes):

    cd worker && python3 -m unittest discover tests
"""

import os
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import carga, machine, sandbox

with mock.patch.object(machine, "setup"):
    from vvbuilder_worker import main

GB = 1024 ** 3


class Medida(unittest.TestCase):
    def test_le_loadavg_e_meminfo(self):
        with tempfile.TemporaryDirectory() as d:
            la, mi = os.path.join(d, "loadavg"), os.path.join(d, "meminfo")
            open(la, "w").write("1.50 1.20 0.90 2/300 4000\n")
            open(mi, "w").write("MemTotal:       11534336 kB\nMemFree:  100 kB\nMemAvailable:    7340032 kB\n")
            m = carga.medir(la, mi)
        self.assertEqual((m["load1"], m["mem_total_mb"], m["mem_livre_mb"]), (1.5, 11264, 7168))
        self.assertIsNone(carga.medir("/nao/existe", "/nao/existe")["load1"])


class Admissao(unittest.TestCase):
    def m(self, load1, livre_mb, cpus=2):
        return {"load1": load1, "cpus": cpus, "mem_total_mb": 11264, "mem_livre_mb": livre_mb}

    def test_cpu_e_memoria(self):
        self.assertEqual(carga.admite(int(1.5 * GB), self.m(0.5, 7000)), (True, ""))
        ok, motivo = carga.admite(int(1.5 * GB), self.m(1.7, 7000))
        self.assertFalse(ok)
        self.assertIn("carga 1.70", motivo)
        ok, motivo = carga.admite(6 * GB, self.m(0.5, 6000))
        self.assertFalse(ok)
        self.assertIn("6656 MB", motivo)

    def test_sem_medida_admite(self):
        self.assertTrue(carga.admite(6 * GB, {"load1": None, "cpus": 2, "mem_total_mb": None, "mem_livre_mb": None})[0])


class Limites(unittest.TestCase):
    def test_por_passo(self):
        with mock.patch.object(sandbox, "LIMITES", "plan,code=1.5g/0.5;gates=4g/2"):
            por = sandbox._limites()
        with mock.patch.object(sandbox, "_POR_PASSO", por):
            self.assertEqual(sandbox.limites("code"), ("1.5g", "0.5"))
            self.assertEqual(sandbox.limites("gates"), ("4g", "2"))
            self.assertEqual(sandbox.limites("deliver"), (sandbox.MEMORY, sandbox.CPUS))
            args = sandbox.run_args(5, step="code")
            self.assertEqual(args[args.index("--memory") + 1], "1.5g")
            self.assertEqual(main.memoria_da_faixa(["plan", "gates"]), 4 * GB)

    def test_troca_de_limite_entre_passos(self):
        chamadas = []
        ok = mock.Mock(returncode=0, stdout="running", stderr="")
        with tempfile.TemporaryDirectory() as d, mock.patch.object(sandbox, "DATA", d), \
             mock.patch.object(sandbox, "docker", side_effect=lambda *a, **k: chamadas.append(a) or ok), \
             mock.patch.object(sandbox, "_POR_PASSO", {"code": ("1.5g", "0.5")}):
            sandbox.ensure(5, lambda _: None, step="code")
        update = next(c for c in chamadas if c[0] == "update")
        self.assertEqual(update[1:7], ("--memory", "1.5g", "--memory-swap", str(3 * GB), "--cpus", "0.5"))
        chamadas.clear()
        with tempfile.TemporaryDirectory() as d, mock.patch.object(sandbox, "DATA", d), \
             mock.patch.object(sandbox, "docker", side_effect=lambda *a, **k: chamadas.append(a) or ok), \
             mock.patch.object(sandbox, "_POR_PASSO", {}):
            sandbox.ensure(5, lambda _: None, step="code")
        self.assertFalse(any(c[0] == "update" for c in chamadas))

    def test_passos_leves_com_pouca_memoria_por_padrao(self):
        # Regressão do DW3 (310): a critique pedia os 6 GB comuns e esperava o code do item pesado no PC quase ocioso.
        with mock.patch.object(sandbox, "LIMITES", ""), mock.patch.object(sandbox, "LEVE", "2g"):
            por = sandbox._limites()
        self.assertEqual(por["critique"], ("2g", sandbox.CPUS))
        self.assertEqual(set(por), {"plan", "analyze", "critique"})
        with mock.patch.object(sandbox, "LIMITES", "critique=3g/1"), mock.patch.object(sandbox, "LEVE", "2g"):
            self.assertEqual(sandbox._limites()["critique"], ("3g", "1"))  # o LIMITES vale sobre o padrão
        with mock.patch.object(sandbox, "LIMITES", ""), mock.patch.object(sandbox, "LEVE", "0"):
            self.assertEqual(sandbox._limites(), {})
        with mock.patch.object(sandbox, "LIMITES", ""), mock.patch.object(sandbox, "LEVE", "8g"), mock.patch.object(sandbox, "MEMORY", "6g"):
            self.assertEqual(sandbox._limites()["plan"][0], "6g")

    def test_padrao_igual_a_hoje(self):
        self.assertEqual(sandbox.limites("code"), (sandbox.MEMORY, sandbox.CPUS))
        self.assertEqual(sandbox.bytes_de("512m"), 512 * 1024 ** 2)
        self.assertEqual(sandbox.bytes_de("1.5g"), int(1.5 * GB))


class Faixas(unittest.TestCase):
    def test_vagas(self):
        with mock.patch.object(main, "LANES", "agentes*3=plan,code;operacao=gates"):
            self.assertEqual(main.lanes(), [("agentes", ["plan", "code"], 3), ("operacao", ["gates"], 1)])
        with mock.patch.object(main, "LANES", "*"):
            self.assertEqual(main.lanes(), [("única", None, 1)])


if __name__ == "__main__":
    unittest.main()
