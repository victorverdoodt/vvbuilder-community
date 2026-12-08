"""A reserva de custo pela estimativa do item (esteira_nova reserva_estimativa, seção 4.5 do artigo do DW3: em 04/11
17:13Z a reserva média × rodando segurou o item 62 com folga no teto). Sem banco:

    cd orchestrator && python3 -m unittest tests.test_reserva_estimativa
"""

import unittest
from unittest import mock

from app import projetos


def item(i, status, turnos=None, marco=False):
    return {"id": i, "status": status, **({"turnos": turnos} if turnos else {}), **({"marco": True} if marco else {})}


class Estimativas(unittest.TestCase):
    def test_sem_feitos_nao_ha_base(self):
        self.assertEqual(projetos.estimativas({"itens": [item("1", "rodando", 40)]}, {}), {})

    def test_por_turno_da_mesma_classe(self):
        p = {"itens": [item("1", "feito", 40), item("2", "feito", 20), item("3", "feito", 50, marco=True),
                       item("4", "rodando", 30), item("5", "rodando", 10, marco=True), item("6", "pendente")]}
        custos = {"1": 4.0, "2": 4.0, "3": 25.0}
        est = projetos.estimativas(p, custos)
        # comum: mediana de 0,1 e 0,2 por turno = 0,15 × 30; marco: 0,5 × 10; sem turnos: a mediana por item dos comuns.
        self.assertAlmostEqual(est["4"], 4.5)
        self.assertAlmostEqual(est["5"], 5.0)
        self.assertAlmostEqual(est["6"], 4.0)
        self.assertNotIn("1", est)

    def test_marco_sem_marco_feito_usa_todos(self):
        p = {"itens": [item("1", "feito"), item("2", "rodando", marco=True)]}
        self.assertEqual(projetos.estimativas(p, {"1": 3.0}), {"2": 3.0})


class Reserva(unittest.TestCase):
    def test_desconta_o_que_o_rodando_ja_gastou(self):
        p = {"id": 1, "itens": [item("1", "feito"), item("2", "feito"), item("3", "rodando"), item("4", "rodando")]}
        with mock.patch.object(projetos, "custo_por_item", return_value={"1": 3.0, "2": 3.0, "3": 2.0, "4": 5.0}):
            self.assertAlmostEqual(projetos.reserva_por_estimativa(p), 1.0)

    def test_caso_do_dw3_despacha(self):
        # 55 feitos a ~US$ 2,96, 3 rodando já com quase tudo gasto: a reserva de antes dava 8,89 e passava do teto.
        itens = [item(str(k), "feito") for k in range(55)] + [item(f"r{k}", "rodando") for k in range(3)]
        custos = {str(k): 2.9 for k in range(55)} | {f"r{k}": 2.8 for k in range(3)}
        with mock.patch.object(projetos, "custo_por_item", return_value=custos):
            reserva = projetos.reserva_por_estimativa({"id": 1, "itens": itens})
        self.assertAlmostEqual(reserva, 0.3)
        self.assertLess(162.96 + reserva, 171.28)


class Alertas(unittest.TestCase):
    def test_avisa_uma_vez_por_nivel(self):
        projetos._alertados.pop(77, None)
        p = {"id": 77, "teto_usd": 100, "itens": []}
        with mock.patch.object(projetos.db, "log") as log, mock.patch.object(projetos, "custo_por_item", return_value={}):
            self.assertEqual(projetos.alertar_gasto(p, 40), [])
            self.assertEqual(projetos.alertar_gasto(p, 55), [0.5])
            self.assertEqual(projetos.alertar_gasto(p, 95), [0.9])
            self.assertEqual(projetos.alertar_gasto(p, 96), [])
        self.assertEqual(log.call_count, 2)


if __name__ == "__main__":
    unittest.main()
