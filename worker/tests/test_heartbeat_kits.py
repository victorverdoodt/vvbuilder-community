"""As ferramentas de kit da máquina vão no heartbeat (relay_portao.kits_da_maquina), relidas a cada minuto, para o orquestrador
listar os plugins instalados nas regras da esteira (GET /api/esteira/regras).

    cd worker && python3 -m unittest tests.test_heartbeat_kits
"""

import unittest
from unittest import mock

from vvbuilder_worker import relay_portao


class KitsNoHeartbeat(unittest.TestCase):
    def setUp(self):
        relay_portao._kits_lidos = (0.0, [])

    def test_le_uma_vez_por_minuto_e_corta_o_uso(self):
        kits = [{"ferramenta": "vv-blender", "plugin": "vvpost-ferramenta-blender", "kit": "blender", "uso": "x" * 400}]
        with mock.patch.object(relay_portao, "kits_do_relay", return_value=kits) as ler:
            primeiro = relay_portao.kits_da_maquina(100.0)
            relay_portao.kits_da_maquina(130.0)
            self.assertEqual(ler.call_count, 1)
            relay_portao.kits_da_maquina(161.0)
            self.assertEqual(ler.call_count, 2)
        self.assertEqual(primeiro[0]["plugin"], "vvpost-ferramenta-blender")
        self.assertEqual(len(primeiro[0]["uso"]), 200)

    def test_manifesto_quebrado_nao_para_o_heartbeat(self):
        relay_portao._kits_lidos = (1.0, [{"ferramenta": "a", "uso": ""}])
        with mock.patch.object(relay_portao, "kits_do_relay", side_effect=ValueError("manifesto")):
            self.assertEqual(relay_portao.kits_da_maquina(500.0), [{"ferramenta": "a", "uso": ""}])


if __name__ == "__main__":
    unittest.main()
