"""A escada da triagem pelo SNIPS de produção no sintético (sintetico_snips.py).

    cd orchestrator && python3 -m unittest tests.test_sintetico_snips
"""

from __future__ import annotations

import unittest

from app import aprendiz
from app import sintetico as sn
from app import sintetico_snips as ss


def _d(ponto, rodada=0, max_fixes=3):
    return {"ponto": ponto, "observado": {"rodada": rodada, "max_fixes": max_fixes}}


class Recompensa(unittest.TestCase):
    def test_a_forma_de_resultado_triagem(self):
        certo, errado = {"acertou": True, "errada": False}, {"acertou": False, "errada": True}
        self.assertEqual(ss.recompensa([_d("triagem"), {"ponto": "revisao"}], 0, certo), 1.0)
        self.assertEqual(ss.recompensa([_d("triagem"), _d("triagem", 1)], 0, certo), 0.0)
        self.assertEqual(ss.recompensa([_d("triagem", 2), _d("triagem", 3)], 0, certo), 0.5)  # falhou no teto, entregou
        self.assertEqual(ss.recompensa([_d("triagem", 2), _d("triagem", 3)], 0, errado), 0.0)
        self.assertEqual(ss.recompensa([_d("triagem")], 0, certo), 1.0)  # sem gates seguintes: a entrega
        self.assertEqual(ss.recompensa([_d("triagem")], 0, errado), 0.0)


class Politica(unittest.TestCase):
    def test_na_sombra_a_regra_decide_e_a_propensao_e_um(self):
        p = ss.TriagemSnips(degrau="sombra", subir=False)
        for t in sn.tarefas("dw3", 60, 0):
            p.aprender(sn.simular_tarefa(t, sn.HOJE, p, 0))
        self.assertTrue(p.hist)
        self.assertTrue(all(d["escolha"] == "fix" and d["propensao"] == 1.0 for d in p.hist))
        self.assertEqual(p.relatorio()["fora_da_regra"], 0.0)

    def test_na_guarda_explora_com_a_propensao_de_producao(self):
        p = ss.TriagemSnips(subir=False)
        for t in sn.tarefas("dw3", 200, 0):
            p.aprender(sn.simular_tarefa(t, sn.HOJE, p, 0))
        fora = p.relatorio()["fora_da_regra"]
        self.assertGreater(fora, 0.0)
        self.assertLess(fora, aprendiz.EXPLORA + 0.05)
        self.assertTrue(all(0 < d["propensao"] <= 1 and d["escolha"] in p.opcoes for d in p.hist))
        self.assertTrue(all(0 <= d["recompensa"] <= 1 for d in p.hist))

    def test_determinista(self):
        a, b = ss.rodar("dw3", 60, 1), ss.rodar("dw3", 60, 1)
        self.assertEqual(a, b)


class Veredito(unittest.TestCase):
    def test_libera_so_sem_mistura_pior(self):
        linha = lambda m, d, f: {"mistura": m, "delta_acertou": d, "escada": {"degrau_final": f}}  # noqa: E731
        self.assertEqual(ss.veredito([linha("dw3", 0.1, ["aplicado"]), linha("op", 0.0, ["guarda"])]),
                         {"liberar": True, "piores": [], "subiu": ["dw3"]})
        self.assertFalse(ss.veredito([linha("dw3", 0.1, ["aplicado"]), linha("op", -0.02, ["aplicado"])])["liberar"])


if __name__ == "__main__":
    unittest.main()
