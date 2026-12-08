"""A vizinhança no sintético (sintetico_vizinhanca.py, seção 4.4): a previsão pelos vizinhos volta à célula quando eles
estão longe, e a medida é determinística."""

from __future__ import annotations

import unittest

from app import sintetico as sn
from app import sintetico_vizinhanca as vz
from app.sintetico_tipos import TIPOS


class Vizinhanca(unittest.TestCase):
    def test_sem_vizinhos_e_a_celula(self):
        p, n = vz.prever_vizinhanca(3.0, 1.0, [1.0, 0.0], [])
        self.assertAlmostEqual(p, 0.75)
        self.assertEqual(n, 0)

    def test_vizinho_perto_puxa_e_longe_quase_nao(self):
        perto, _ = vz.prever_vizinhanca(1.0, 1.0, [1.0, 0.0], [([1.0, 0.0], 1.0)] * 10)
        longe, _ = vz.prever_vizinhanca(1.0, 1.0, [1.0, 0.0], [([0.0, 1.0], 1.0)] * 10)
        self.assertGreater(perto, 0.8)
        self.assertLess(longe, 0.51)

    def test_vetor_sem_ruido_separa_os_tipos(self):
        a, b = (sn.Tarefa(f"t{i}", list(TIPOS.values())[i]) for i in range(2))
        va, vb = vz.vetor(a, 0, 0.0), vz.vetor(b, 0, 0.0)
        self.assertLess(sum(x * y for x, y in zip(va, vb)), 0.5)
        self.assertEqual(vz.vetor(a, 0, 0.3), vz.vetor(a, 0, 0.3))

    def test_rodar_e_deterministico(self):
        r1 = vz.rodar("dw3", 30, 1, (0.3,))
        self.assertEqual(r1, vz.rodar("dw3", 30, 1, (0.3,)))
        self.assertEqual(set(r1["ruidos"]["0.3"]), {"celula", "vizinhanca"})


if __name__ == "__main__":
    unittest.main()
