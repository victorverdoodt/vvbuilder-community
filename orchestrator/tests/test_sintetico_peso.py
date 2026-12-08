"""O peso da entrega contra o "parar cedo" do aprendiz (sintetico_peso.py)."""

from __future__ import annotations

import unittest

from app import sintetico_peso as sp


def _r(tipo, acertou=False, errada=False, valor=-0.5):
    return {"tipo": tipo, "acertou": acertou, "errada": errada, "valor": valor}


class Peso(unittest.TestCase):
    def test_v_no_peso(self):
        t = "Z1"
        p = sp.peso(t, 2.0)
        self.assertAlmostEqual(p, 2.0 * 1.0 * 0.25)  # Z1 é simples: 1 h
        self.assertAlmostEqual(sp.v_no_peso(_r(t, acertou=True, valor=0.5), 2.0), 0.5 + (p - 1))
        self.assertEqual(sp.peso(t, None), sp.entrega.PESO)
        self.assertAlmostEqual(sp.v_no_peso(_r(t), 4.0), -0.5)  # a não entregue não muda com o peso
        self.assertLess(sp.v_no_peso(_r(t, errada=True), 2.0), sp.v_no_peso(_r(t, errada=True), 1.0))

    def test_tabela_com_as_duas_saidas(self):
        r = sp.rodar("dw3", 12, 1, fatores=(1.0,))
        linha = r["fatores"]["1.0"]
        self.assertEqual(set(linha), {"sombra", "oraculo", "livre", "triagem", "triagem_atrasada"})
        lex = sp.rodar("dw3", 12, 1, fatores=(None,))["fatores"]["lex"]
        self.assertIn("triagem_sem_parar", lex)
        self.assertEqual(linha["oraculo"]["abandono_indevido"], 0.0)
        self.assertEqual(linha["sombra"]["v_vs_sombra"], 0.0)
        self.assertIn("abandono indevido", sp.tabela(r))


if __name__ == "__main__":
    unittest.main()
