"""Projeto do vídeo: os itens 1 e 2 ficaram em aguardando_recurso e o Espera você vazio, porque o _salvar gravava só os
itens e perdia o pedido que faltantes.pedir pôs no projeto."""
import unittest
from unittest import mock

from app import faltantes, projetos
from tests.test_projetos import ComTick, item


class SalvarGuardaOsPedidos(ComTick):

    def test_salvar_grava_itens_recursos_e_pedidos(self):
        p = self.projeto(itens=[item("1")], recursos=[{"tipo": "prototipo"}], pedidos=[{"item": "1", "tipo": "arquivo"}])
        updates = []
        with mock.patch.object(projetos.db, "q", side_effect=lambda sql, *a: updates.append((sql, a)) or []):
            projetos._salvar(p)
        sql, args = updates[0]
        self.assertIn("pedidos = %s", sql)
        self.assertIn("recursos = %s", sql)
        self.assertEqual(args[2].obj, [{"item": "1", "tipo": "arquivo"}])
        self.assertEqual(args[1].obj, [{"tipo": "prototipo"}])

    def test_item_que_pede_recurso_deixa_o_pedido_gravado(self):
        p = self.projeto(itens=[item("1")])
        pedido = {"item": "1", "tipo": "arquivo", "texto": "marca/marca.json"}
        with mock.patch.object(faltantes, "decidir", return_value=("pedir", pedido)):
            _, updates = self.tick(p)
        self.assertEqual(p["itens"][0]["status"], faltantes.STATUS)
        gravados = [a for sql, a in updates if "pedidos = %s" in sql]
        self.assertTrue(gravados)
        self.assertEqual(gravados[-1][2].obj, [pedido])


if __name__ == "__main__":
    unittest.main()
