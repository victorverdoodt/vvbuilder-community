"""Admissão por reserva (carga.py): as vagas extras descontam a pilha da máquina e os limites dos sandboxes que já rodam,
e não só a memória livre do instante; a capacidade que vai no heartbeat; e a memória que o item pede no sandbox do job
(sandbox.definir_memoria). Sem Docker:

    cd worker && python3 -m unittest discover tests
"""

import os
import unittest
from unittest import mock

from vvbuilder_worker import carga, machine, sandbox

with mock.patch.object(machine, "setup"):
    from vvbuilder_worker import main

GB = 1024 ** 3


def m(livre_mb, total_mb=12185, load1=0.1):
    return {"load1": load1, "cpus": 4, "mem_total_mb": total_mb, "mem_livre_mb": livre_mb}


class Reserva(unittest.TestCase):
    def setUp(self):
        carga._reservas.clear()
        carga._pilha.clear()
        carga._pilha["mb"] = 4600  # o operador: banco, orquestrador, Control Plane e Keycloak

    def tearDown(self):
        carga._reservas.clear()
        carga._pilha.clear()

    def test_segundo_agente_de_5g_negado_com_o_primeiro_ainda_leve(self):
        # Regressão do DW3: o primeiro agente de 5g ainda usa pouco, a memória livre de agora cobre o segundo.
        self.assertTrue(carga.admite(5 * GB, m(7500))[0])
        carga.reservar(1, 5 * GB)
        ok, motivo = carga.admite(5 * GB, m(7000))
        self.assertFalse(ok)
        self.assertIn("5120 MB reservados por 1 passo(s)", motivo)
        self.assertIn("4600 MB da pilha", motivo)
        carga.liberar(1)
        self.assertTrue(carga.admite(5 * GB, m(7000))[0])

    def test_memoria_livre_de_agora_ainda_conta(self):
        ok, motivo = carga.admite(5 * GB, m(3000))
        self.assertFalse(ok)
        self.assertIn("3000 MB livres agora", motivo)

    def test_pilha_medida_uma_vez(self):
        carga._pilha.clear()
        self.assertEqual(carga.medir_pilha(m(8000)), 12185 - 8000)
        self.assertEqual(carga.medir_pilha(m(1000)), 12185 - 8000)

    def test_capacidade(self):
        self.assertEqual(carga.comporta_mb(m(7000)), 12185 - 4600 - carga.RESERVA_MB)
        with mock.patch.dict(os.environ, {"VVBUILDER_SANDBOX_MAX": "8g"}):
            self.assertEqual(carga.comporta_mb(m(7000)), 8192)

    def test_passo_reserva_enquanto_roda(self):
        task = {"id": 7, "step": "code", "job": {"id": 70}}
        with mock.patch.object(sandbox, "_POR_PASSO", {"code": ("5g", "2")}), mock.patch.object(carga, "comporta_mb", return_value=13000):
            self.assertTrue(main.reservar(task))
            self.assertEqual(carga.reservado(), (5120, 1))
            self.assertFalse(main.reservar({"id": 8, "step": "deploy", "job": {"id": 71}}))
        carga.liberar(7)
        self.assertEqual(carga.reservado(), (0, 0))


class MemoriaDoJob(unittest.TestCase):
    def tearDown(self):
        sandbox._memoria_job.clear()

    def test_item_pesado_ganha_a_memoria_ate_o_que_a_maquina_comporta(self):
        with mock.patch.object(sandbox, "_POR_PASSO", {"code": ("5g", "2")}):
            self.assertEqual(sandbox.definir_memoria(1, 8192, 13500), 8192)
            self.assertEqual(sandbox.limites("code", 1), ("8192m", "2"))
            self.assertEqual(sandbox.limites("code", 2), ("5g", "2"))
            self.assertEqual(sandbox.definir_memoria(3, 8192, 6900), 6900)
            self.assertEqual(sandbox.limites("code", 3)[0], "6900m")
            # Pedir menos que o limite do passo não baixa o limite.
            sandbox.definir_memoria(4, 1024, 13500)
            self.assertEqual(sandbox.limites("code", 4)[0], "5g")
            args = sandbox.run_args(1, step="code")
            self.assertEqual(args[args.index("--memory") + 1], "8192m")
        self.assertIsNone(sandbox.definir_memoria(1, None))
        self.assertNotIn(1, sandbox._memoria_job)

    def test_reserva_do_item_pesado(self):
        carga._reservas.clear()
        with mock.patch.object(sandbox, "_POR_PASSO", {"code": ("5g", "2")}), mock.patch.object(carga, "comporta_mb", return_value=13500):
            main.reservar({"id": 9, "step": "code", "job": {"id": 90}, "memoria_mb": 8192})
        self.assertEqual(carga.reservado(), (8192, 1))
        carga._reservas.clear()

    def test_critique_e_plan_ficam_com_a_memoria_do_passo(self):
        # Regressão do DW3 (job 308): a critique do item pesado reservava 8 GB e esperava a reserva de outro item.
        with mock.patch.object(sandbox, "_POR_PASSO", {"code": ("5g", "2"), "critique": ("2g", "1")}):
            sandbox.definir_memoria(5, 8192, 13500)
            self.assertEqual(sandbox.limites("critique", 5), ("2g", "1"))
            self.assertEqual(sandbox.limites("plan", 5)[0], sandbox.MEMORY)
            self.assertEqual(sandbox.limites("gates", 5)[0], "8192m")


class Arquitetura(unittest.TestCase):
    def test_normalizada_e_no_sandbox(self):
        for maquina, esperada in (("x86_64", "x86_64"), ("AMD64", "x86_64"), ("aarch64", "arm64"), ("arm64", "arm64")):
            with mock.patch.dict(os.environ, {"VVBUILDER_ARCH": ""}), mock.patch("platform.machine", return_value=maquina):
                self.assertEqual(carga.arquitetura(), esperada)
        with mock.patch.dict(os.environ, {"VVBUILDER_ARCH": "arm64"}):
            env = dict(a.split("=", 1) for a in sandbox._env_args(3)[1::2])
        self.assertEqual(env["VVBUILDER_ARCH"], "arm64")


if __name__ == "__main__":
    unittest.main()
