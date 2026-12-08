"""O gate de marco numa passada só (esteira_nova gate_uma_passada, seção 4.5 do artigo do DW3: 9 mensagens do dono com
gates de marco de 30 a 60 min, em duas passadas). Sem banco:

    cd orchestrator && python3 -m unittest tests.test_gate_uma_passada
"""

import unittest
from unittest import mock

from app import esteira_nova, graph

MARCO = {"kind": "projeto", "projeto": 4, "fase": "execucao", "item": "9", "gates_completos": True}


class ModoDoCache(unittest.TestCase):
    def modo(self, ticket, ligadas, key="gates-0"):
        with mock.patch.object(esteira_nova, "ligadas", return_value=set(ligadas)), mock.patch.object(graph.db, "event") as ev:
            return graph.modo_do_cache({"id": 1}, ticket, key), ev.called

    def test_item_comum_usa_o_cache(self):
        self.assertEqual(self.modo({**MARCO, "gates_completos": False}, ["gate_uma_passada"])[0], "ligado")

    def test_marco_hoje_roda_completo(self):
        self.assertEqual(self.modo(MARCO, []), ("completo", False))

    def test_marco_com_a_esteira_nova_numa_passada(self):
        self.assertEqual(self.modo(MARCO, ["gate_uma_passada"]), ("ligado", True))

    def test_o_evento_so_na_primeira_rodada(self):
        self.assertEqual(self.modo(MARCO, ["gate_uma_passada"], "gates-2"), ("ligado", False))


if __name__ == "__main__":
    unittest.main()
