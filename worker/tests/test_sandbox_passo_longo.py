"""O sandbox com passo rodando nunca é colhido pelo gc_loop, e o tempo do passo cabe nas continuações por tempo."""

import importlib
import os
import time
import unittest
from unittest import mock

from vvbuilder_worker import sandbox


class PassoLongo(unittest.TestCase):
    def tearDown(self):
        sandbox._last_use.pop(7301, None)
        sandbox._em_uso.pop(7301, None)

    def test_passo_mais_longo_que_idle_sobrevive_ao_gc(self):
        vistos = []

        def passo(job_id, *a):
            # O passo começou há mais de IDLE_S (a última marca é de antes dele) e segue rodando.
            sandbox._last_use[job_id] = time.time() - sandbox.IDLE_S - 600
            with sandbox._lock:
                vistos.append(sandbox.ociosos(time.time()))
            return {"ok": True}

        with mock.patch.object(sandbox, "_run_step", side_effect=passo):
            self.assertEqual(sandbox.run_step({"job": {"id": 7301}}, print, None, None, None), {"ok": True})
        self.assertNotIn(7301, vistos[0])
        # Acabou o passo: a marca é renovada, e o sandbox só sai depois de IDLE_S parado.
        self.assertNotIn(7301, sandbox._em_uso)
        with sandbox._lock:
            self.assertNotIn(7301, sandbox.ociosos(time.time()))
            self.assertIn(7301, sandbox.ociosos(time.time() + sandbox.IDLE_S + 1))

    def test_passo_que_falha_libera_o_sandbox(self):
        with mock.patch.object(sandbox, "_run_step", side_effect=RuntimeError("x")):
            with self.assertRaises(RuntimeError):
                sandbox.run_step({"job": {"id": 7301}}, print, None, None, None)
        self.assertNotIn(7301, sandbox._em_uso)

    def test_gc_nao_colhe_o_que_comecou_depois_da_lista(self):
        sandbox._last_use[7301] = time.time() - sandbox.IDLE_S - 10

        def dorme(_):
            if dorme.vezes:
                raise SystemExit
            dorme.vezes += 1
        dorme.vezes = 0
        with mock.patch.object(sandbox, "ociosos", side_effect=lambda now: (sandbox._em_uso.__setitem__(7301, 1), [7301])[1]), \
                mock.patch.object(sandbox.time, "sleep", side_effect=dorme), mock.patch.object(sandbox, "remove") as rm:
            with self.assertRaises(SystemExit):
                sandbox.gc_loop()
        rm.assert_not_called()

    def test_job_terminado_perde_o_sandbox_menos_com_passo_rodando(self):
        sandbox._last_use[7301] = time.time()
        sandbox._last_use[7302] = time.time()
        sandbox._em_uso[7302] = 1
        self.addCleanup(sandbox._last_use.pop, 7302, None)
        self.addCleanup(sandbox._em_uso.pop, 7302, None)
        self.assertIn(7301, sandbox.de_pe())
        with mock.patch.object(sandbox, "remove") as rm:
            self.assertEqual(sandbox.encerrar([7301, 7302, 8888, "x"]), [7301])
        rm.assert_called_once_with(7301)

    def test_tempo_do_passo_cabe_nas_continuacoes(self):
        with mock.patch.dict(os.environ, {"VVBUILDER_CONTINUACOES_TEMPO": "2"}):
            os.environ.pop("VVBUILDER_STEP_TIMEOUT_S", None)
            m = importlib.reload(sandbox)
            self.assertEqual(m.STEP_TIMEOUT_S, 1800 * 3 + 600)
        with mock.patch.dict(os.environ, {"VVBUILDER_STEP_TIMEOUT_S": "900"}):
            self.assertEqual(importlib.reload(sandbox).STEP_TIMEOUT_S, 900)
        importlib.reload(sandbox)


if __name__ == "__main__":
    unittest.main()
