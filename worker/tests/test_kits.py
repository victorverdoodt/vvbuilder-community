"""Kits da imagem do worker (kits.py): manifestos em <pasta>/<id>/kit.json, como plugins; o motor não conhece nenhum."""

import json
import os
import shutil
import tempfile
import unittest

from vvbuilder_worker import kits


class Kits(unittest.TestCase):
    def setUp(self):
        self.pasta = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.pasta, True)

    def kit(self, pasta, manifesto):
        os.makedirs(os.path.join(self.pasta, pasta))
        with open(os.path.join(self.pasta, pasta, "kit.json"), "w") as f:
            f.write(manifesto if isinstance(manifesto, str) else json.dumps(manifesto))

    def test_sem_pasta_nao_ha_kit(self):
        self.assertEqual(kits.carregar(os.path.join(self.pasta, "nada")), [])
        self.assertEqual(kits.ferramentas(os.path.join(self.pasta, "nada")), {})
        self.assertEqual(kits.nota("rea", os.path.join(self.pasta, "nada")), "")

    def test_ferramentas_e_notas_de_cada_kit(self):
        self.kit("video", {"id": "video", "nome": "Kit de vídeo", "ferramentas": {"ffmpeg": "converte", "remotion": "renderiza"}})
        self.kit("ps1", {"id": "ps1", "ferramentas": {"pcsx-redux": "o emulador", "ffmpeg": "outro uso"},
                         "notas": {"rea": "Para ROM de PS1, dumpsxiso."}})
        self.assertEqual([k["id"] for k in kits.carregar(self.pasta)], ["ps1", "video"])
        self.assertEqual(kits.ferramentas(self.pasta),
                         {"pcsx-redux": "o emulador", "ffmpeg": "outro uso", "remotion": "renderiza"})
        self.assertEqual(kits.nota("rea", self.pasta), "Para ROM de PS1, dumpsxiso.")
        self.assertEqual(kits.nota("visao", self.pasta), "")

    def test_manifesto_quebrado_ou_fora_da_regra_fica_de_fora(self):
        self.kit("quebrado", "{nao e json")
        self.kit("outro-nome", {"id": "diferente", "ferramentas": {"x": "y"}})
        self.kit("ruim", {"id": "ruim", "ferramentas": {"rm -rf /": "não", "ok": "", "boa": "sim", "n": 3}})
        self.assertEqual([k["id"] for k in kits.carregar(self.pasta)], ["ruim"])
        self.assertEqual(kits.ferramentas(self.pasta), {"boa": "sim"})


if __name__ == "__main__":
    unittest.main()
