"""O laço único (tique.py): as tarefas do líder numa fila de prazos, sem rodar a mesma duas vezes ao mesmo tempo, com o
aviso por evento e a trilha."""

from __future__ import annotations

import importlib
import threading
import time
import unittest
from unittest import mock

from app import tique as _tique


def esperar(cond, s=5.0):
    fim = time.time() + s
    while time.time() < fim:
        if cond():
            return True
        time.sleep(0.02)
    return False


class Tique(unittest.TestCase):
    def setUp(self):
        self.t = importlib.reload(_tique)
        self.lider = threading.Event()
        self.lider.set()
        p = mock.patch.object(self.t.db, "log")
        p.start()
        self.addCleanup(p.stop)

    def registrar(self, nome, fn, a_cada):
        self.t.registrar(nome, fn, a_cada, eh_lider=lambda timeout: self.lider.wait(timeout))

    def test_cada_tarefa_na_sua_cadencia_e_a_lenta_nao_atrasa_a_rapida(self):
        rapida, lenta = [], []
        self.registrar("lenta", lambda: (lenta.append(time.time()), time.sleep(0.6)), 10)
        self.registrar("rapida", lambda: rapida.append(time.time()), 0.1)
        self.assertTrue(esperar(lambda: len(rapida) >= 4, 2))
        self.assertEqual(len(lenta), 1)

    def test_lentas_ocupando_todos_os_executores_nao_seguram_a_rapida(self):
        rapida = []
        for i in range(self.t.EXECUTORES + 1):
            self.registrar(f"lenta{i}", lambda: time.sleep(1.5), 600)
        time.sleep(0.1)
        self.registrar("adocao", lambda: rapida.append(time.time()), 0.1)
        self.assertTrue(esperar(lambda: len(rapida) >= 3, 1.2))

    def test_a_mesma_tarefa_nunca_roda_duas_vezes_ao_mesmo_tempo(self):
        dentro, maximo = [0], [0]

        def fn():
            dentro[0] += 1
            maximo[0] = max(maximo[0], dentro[0])
            time.sleep(0.15)
            dentro[0] -= 1
        self.registrar("x", fn, 0.01)
        for _ in range(5):
            self.t.acordar("x")
            time.sleep(0.05)
        self.assertTrue(esperar(lambda: self.t.trilha()["tarefas"]["x"]["voltas"] >= 3, 3))
        self.assertEqual(maximo[0], 1)

    def test_acordar_antecipa_e_a_falha_nao_derruba_o_laco(self):
        voltas = []

        def fn():
            voltas.append(time.time())
            if len(voltas) == 1:
                raise RuntimeError("quebrou")
        self.registrar("d", fn, 60)
        self.assertTrue(esperar(lambda: len(voltas) == 1))
        time.sleep(0.1)
        self.t.acordar("d", 0.05)
        self.assertTrue(esperar(lambda: len(voltas) == 2, 2))
        tr = self.t.trilha()
        self.assertEqual(tr["tarefas"]["d"]["falhas"], 1)
        self.assertEqual([v.get("erro") for v in tr["trilha"] if v["tarefa"] == "d"], ["quebrou", None])
        self.assertGreater(tr["tarefas"]["d"]["proxima_em_s"], 50)  # a volta regular segue a cadência, sem duplicar

    def test_seguidora_nao_roda(self):
        self.lider.clear()
        voltas = []
        self.registrar("s", lambda: voltas.append(1), 0.01)
        time.sleep(0.3)
        self.assertEqual(voltas, [])
        self.lider.set()
        self.assertTrue(esperar(lambda: voltas))


if __name__ == "__main__":
    unittest.main()
