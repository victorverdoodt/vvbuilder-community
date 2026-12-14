"""A caixa da central (plano chat central, fatia 5): o que as frentes mandam para a central pelo canal."""
import unittest
from unittest import mock

from app import canal, central_caixa


class Caixa(unittest.TestCase):
    def test_traz_as_novas_e_as_perguntas_abertas_para_a_central(self):
        with mock.patch.object(central_caixa.db, "q", return_value=[{"id": 9}]) as q:
            self.assertEqual(central_caixa.get_caixa(desde=4), [{"id": 9}])
        sql, desde, limite = q.call_args.args
        self.assertIn("m.para = 'central'", sql)
        self.assertIn("m.estado = 'aberta'", sql)
        self.assertEqual((desde, limite), (4, central_caixa.LIMITE))

    def test_resposta_da_central_sai_como_central_e_a_da_pessoa_como_pessoa(self):
        for por, de in (("central", "central"), ("central:vvpost", "central"), ("vvpost", "pessoa:vvpost"), ("", "pessoa")):
            with mock.patch.object(canal, "escrever", return_value={"id": 7}), mock.patch.object(canal.db, "q") as q, \
                    mock.patch.object(canal, "nota_da_pessoa"):
                canal.pessoa_postar(3, canal.PessoaInput(texto="use Postgres", responde_a=5, por=por))
            self.assertEqual(q.call_args.args[1:], (de, 7), por)
