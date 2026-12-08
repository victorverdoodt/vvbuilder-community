"""Drenagem no worker (drenagem.py, main.passos_que_cabem): o arquivo ou o painel param as faixas, DRENADO sai quando
não há passo rodando, e a vaga extra pega o passo que cabe. Sem Docker e sem rede:

    cd worker && python3 -m unittest discover tests
"""

import os
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import carga, drenagem, main, sandbox


class Drenagem(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"WORKER_DATA": self.dir.name})
        self.env.start()
        drenagem.definir_remota(False)

    def tearDown(self):
        drenagem.definir_remota(False)
        self.env.stop()
        self.dir.cleanup()

    def test_arquivo_ou_painel(self):
        self.assertFalse(drenagem.ativa())
        open(os.path.join(self.dir.name, "DRENAR"), "w").close()
        self.assertTrue(drenagem.ativa())
        self.assertFalse(drenagem.marcar_pronto(1))  # ainda roda um passo
        self.assertTrue(drenagem.marcar_pronto(0))
        self.assertTrue(os.path.exists(os.path.join(self.dir.name, "DRENADO")))
        drenagem.limpar_no_boot()
        self.assertFalse(drenagem.ativa())
        drenagem.definir_remota(True)
        self.assertTrue(drenagem.ativa())

    def test_passo_pego_no_instante_tira_o_drenado(self):
        drenagem.definir_remota(True)
        drenagem.marcar_pronto(0)
        drenagem.desmarcar()
        self.assertFalse(os.path.exists(os.path.join(self.dir.name, "DRENADO")))


class VagaExtra(unittest.TestCase):
    def test_pega_o_passo_que_cabe(self):
        # Regressão do DW3 (308): a vaga extra esperava a memória do Fixer, e a critique cabia.
        limites = {"fix": ("8g", "2"), "critique": ("2g", "1"), "plan": ("2g", "1")}
        sobra = 4 * 1024 ** 3
        with mock.patch.object(sandbox, "_POR_PASSO", limites), \
             mock.patch.object(carga, "admite", side_effect=lambda b, m=None: (b <= sobra, "")):
            self.assertEqual(main.passos_que_cabem(["plan", "fix", "critique"]), ["plan", "critique"])
            self.assertIn("critique", main.passos_que_cabem(None))


if __name__ == "__main__":
    unittest.main()
