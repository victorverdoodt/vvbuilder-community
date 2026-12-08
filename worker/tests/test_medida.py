"""O que o passo usou (sandbox.medida), que o orquestrador junta na curva tempo × núcleos (curvas.py):

    cd worker && python3 -m unittest tests.test_medida
"""

import unittest
from types import SimpleNamespace

from vvbuilder_worker import sandbox


class Medida(unittest.TestCase):
    def test_resume_as_amostras(self):
        amostras = [(1.0, 300.0, 4096.0), (3.5, 900.0, 4096.0), (2.0, 600.0, 4096.0)]
        m = sandbox.medida(amostras, 4.0, 123.456, SimpleNamespace(ocupacao=0.41), {"na_fila": True, "fila_s": 30})
        self.assertEqual({k: m[k] for k in ("cpus", "segundos", "uso_p90", "uso_max", "mem_pico_mb", "amostras", "ocupacao", "na_fila", "fila_s")},
                         {"cpus": 4.0, "segundos": 123.5, "uso_p90": 3.5, "uso_max": 3.5, "mem_pico_mb": 900, "amostras": 3,
                          "ocupacao": 0.41, "na_fila": True, "fila_s": 30})
        self.assertGreater(m["cpus_maquina"], 0)

    def test_sem_amostras_ou_sem_cpus(self):
        self.assertIsNone(sandbox.medida([], 4.0, 10))
        self.assertIsNone(sandbox.medida([(1.0, 1.0, 1.0)], 0, 10))
        self.assertNotIn("ocupacao", sandbox.medida([(1.0, 1.0, 1.0)], 2.0, 10))


if __name__ == "__main__":
    unittest.main()
