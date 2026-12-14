"""As vagas da faixa conversa seguem o número do painel que chega no heartbeat (vagas_conversa.py)."""

import unittest

from vvbuilder_worker import vagas_conversa


class VagasConversa(unittest.TestCase):
    def setUp(self):
        vagas_conversa._estado.update({"limite": None, "abertas": 0, "abrir": None})
        self.abertas = []

    def test_subir_abre_vagas_e_baixar_deixa_as_de_sobra_paradas(self):
        vagas_conversa.abrir_faixa("conversa", 3, self.abertas.append)
        self.assertEqual(self.abertas, [0, 1, 2])
        # Antes do primeiro heartbeat, valem as vagas do WORKER_LANES.
        self.assertFalse(vagas_conversa.sobra("conversa", 2))
        log = []
        self.assertEqual(vagas_conversa.definir(5, log.append), [3, 4])
        self.assertEqual(self.abertas, [0, 1, 2, 3, 4])
        self.assertIn("conversas em paralelo: 5", log[0])
        self.assertEqual(vagas_conversa.definir(5), [])
        vagas_conversa.definir(2)
        self.assertEqual(self.abertas, [0, 1, 2, 3, 4])
        self.assertEqual([vagas_conversa.sobra("conversa", k) for k in range(5)], [False, False, True, True, True])
        # De volta a 4: a vaga 3 já existe e volta a pegar turno; nenhuma thread nova.
        self.assertEqual(vagas_conversa.definir(4), [])
        self.assertFalse(vagas_conversa.sobra("conversa", 3))
        self.assertTrue(vagas_conversa.sobra("conversa", 4))

    def test_outras_faixas_nao_seguem_e_numero_ruim_e_ignorado(self):
        vagas_conversa.abrir_faixa("agentes", 2, self.abertas.append)
        self.assertEqual(self.abertas, [0, 1])
        self.assertEqual(vagas_conversa.definir(4), [])  # sem faixa conversa (WORKER_LANES próprio): nada abre
        self.assertFalse(vagas_conversa.sobra("agentes", 1))
        self.assertEqual(vagas_conversa.definir(None), [])
        self.assertEqual(vagas_conversa.definir("x"), [])
        self.assertEqual(vagas_conversa.limite(), 4)
        vagas_conversa.definir(999)
        self.assertEqual(vagas_conversa.limite(), vagas_conversa.TETO)


if __name__ == "__main__":
    unittest.main()
