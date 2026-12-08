"""Vagas de um grupo de teste entre os jobs do mesmo worker (DW3, 04/11: quatro sandboxes rodavam o resto-recomp a
~200% cada, disputando a CPU): test.grupos[].maximo_no_worker (vagas.py).

    cd worker && python3 -m unittest tests.test_vagas
"""

import json
import os
import tempfile
import threading
import time
import unittest
from unittest import mock

from vvbuilder_worker import manifest, sandbox, util, vagas


class Vagas(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.raiz = d.name
        self.ps = [mock.patch.object(vagas, "ESPERA_S", 0.01)]
        for p in self.ps:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in self.ps])

    def test_no_maximo_o_proximo_espera_a_vaga(self):
        dentro, maximo, logs = [0], [0], []
        trava = threading.Lock()

        def job():
            with vagas.do_grupo("resto-recomp", 2, logs.append, self.raiz):
                with trava:
                    dentro[0] += 1
                    maximo[0] = max(maximo[0], dentro[0])
                time.sleep(0.05)
                with trava:
                    dentro[0] -= 1
        ts = [threading.Thread(target=job) for _ in range(5)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(maximo[0], 2)
        self.assertTrue(any("esperando" in l for l in logs))
        self.assertTrue(any("livre depois" in l for l in logs))

    def test_sem_a_pasta_roda_sem_limite(self):
        logs = []
        with vagas.do_grupo("resto-recomp", 1, logs.append, os.path.join(self.raiz, "nao-existe")):
            pass
        self.assertTrue(any("sem o limite" in l for l in logs))
        with vagas.do_grupo("resto-recomp", 0, logs.append, ""):
            pass  # sem maximo_no_worker, nada a dizer
        self.assertEqual(len(logs), 1)

    def test_espera_limitada_roda_sem_a_vaga(self):
        logs = []
        with vagas.do_grupo("g", 1, logs.append, self.raiz), mock.patch.object(vagas, "VAGA_ESPERA_MAX_S", 0.05):
            with vagas.do_grupo("g", 1, logs.append, self.raiz):
                pass
        self.assertTrue(any("roda sem ela" in l for l in logs))

    def test_cancelado_na_espera_para(self):
        ev = threading.Event()
        ev.set()
        with vagas.do_grupo("g", 1, lambda _: None, self.raiz):
            util.watch_cancel(ev)
            try:
                with self.assertRaises(util.Cancelled):
                    with vagas.do_grupo("g", 1, lambda _: None, self.raiz):
                        pass
            finally:
                util.watch_cancel(None)

    def test_sandbox_monta_a_pasta_do_repositorio(self):
        with mock.patch.object(sandbox, "DATA", self.raiz), mock.patch.object(sandbox, "DATA_HOST", "/host"), \
                mock.patch.object(sandbox, "VOLUME", ""):
            args = " ".join(sandbox._mount_args(9, "dw3"))
        self.assertIn("src=/host/vagas/dw3,dst=/vagas", args)
        self.assertTrue(os.path.isdir(os.path.join(self.raiz, "vagas", "dw3")))


class Manifesto(unittest.TestCase):
    def carregar(self, grupo):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "vvbuilder.json"), "w") as f:
                json.dump({"app": {"command": ["true"]}, "test": {"command": ["make", "test"], "grupos": [{"nome": "resto", "command": ["make"], "depende": ["src/**"], **grupo}]}}, f)
            return manifest.load(d)

    def test_maximo_no_worker(self):
        self.assertEqual(self.carregar({"maximo_no_worker": 2}).grupos[0]["maximo_no_worker"], 2)
        self.assertNotIn("maximo_no_worker", self.carregar({}).grupos[0])
        for ruim in (0, 9, True, "2"):
            with self.assertRaisesRegex(manifest.ManifestError, "maximo_no_worker"):
                self.carregar({"maximo_no_worker": ruim})


class DaPrincipal(Manifesto):
    """O orquestrador manda o maximo_no_worker da principal: vale o menor entre ele e o da branch (DW3, 04/11)."""

    def test_branch_sem_limite_pega_o_da_principal(self):
        from vvbuilder_worker import steps
        spec = self.carregar({})
        steps.vagas_da_principal(spec, {"resto": 2, "outro": 1}, lambda _: None)
        self.assertEqual(spec.grupos[0]["maximo_no_worker"], 2)

    def test_vale_o_menor_e_ignora_o_invalido(self):
        from vvbuilder_worker import steps
        spec = self.carregar({"maximo_no_worker": 3})
        steps.vagas_da_principal(spec, {"resto": 1}, lambda _: None)
        self.assertEqual(spec.grupos[0]["maximo_no_worker"], 1)
        spec = self.carregar({"maximo_no_worker": 1})
        steps.vagas_da_principal(spec, {"resto": 2}, lambda _: None)
        self.assertEqual(spec.grupos[0]["maximo_no_worker"], 1)
        spec = self.carregar({})
        for ruim in (None, [], {"resto": 0}, {"resto": True}, {"resto": "2"}, {"resto": 9}):
            steps.vagas_da_principal(spec, ruim, lambda _: None)
        self.assertNotIn("maximo_no_worker", spec.grupos[0])


if __name__ == "__main__":
    unittest.main()
