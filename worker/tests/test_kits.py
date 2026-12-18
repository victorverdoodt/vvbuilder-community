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

    def test_subcomando_e_caminho_viram_o_executavel_e_o_plugin_vem_do_manifesto(self):
        # Como o kit.json do vvpost-ferramenta-blender: "vv-blender render" e "/opt/blender/blender".
        self.kit("blender", {"id": "blender", "plugin": "vvpost-ferramenta-blender", "ferramentas": {
            "vv-blender render": "PNG de malhas", "vv-blender script": "roda um script", "/opt/blender/blender": "o Blender",
            "vv-blender --opcao x": "fica de fora", "/opt/../etc/x": "fica de fora", "MCP oraculo": "uma nota"}})
        self.kit("midia", {"id": "midia", "plugin": "Inválido!", "ferramentas": {"ffmpeg": "converte"}})
        e = kits.executaveis(self.pasta)
        self.assertEqual(e["vv-blender"], {"uso": "render: PNG de malhas | script: roda um script", "kit": "blender",
                                           "plugin": "vvpost-ferramenta-blender", "caminho": None, "prazo_s": None})
        self.assertEqual((e["blender"]["caminho"], e["blender"]["uso"]), ("/opt/blender/blender", "o Blender"))
        self.assertEqual(e["ffmpeg"]["plugin"], None)
        self.assertEqual(sorted(e), ["MCP", "blender", "ffmpeg", "vv-blender"])
        self.assertEqual(kits.ferramentas(self.pasta)["vv-blender"], "render: PNG de malhas | script: roda um script")

    def test_regra_da_esteira_pelo_plugin(self):
        blender = ("vv-blender", "vvpost-ferramenta-blender")
        # Só liberado entra: sem regra, ou com permitir sem * nem plugin:, nada (o Victor, 18/12).
        self.assertFalse(kits.permitido(*blender, None))
        self.assertFalse(kits.permitido(*blender, {"bloquear": ["install_plugins"]}))
        self.assertTrue(kits.permitido(*blender, {"permitir": ["*"]}))
        self.assertTrue(kits.permitido(*blender, {"permitir": ["plugin:vvpost-ferramenta-blender/*"]}))
        self.assertTrue(kits.permitido(*blender, {"permitir": ["plugin:vvpost-ferramenta-blender/vv_blender"]}))
        self.assertFalse(kits.permitido("blender", "vvpost-ferramenta-blender", {"permitir": ["plugin:vvpost-ferramenta-blender/vv-blender"]}))
        self.assertFalse(kits.permitido(*blender, {"permitir": ["plugin:vvpost-ferramenta-midia/*"]}))
        self.assertFalse(kits.permitido(*blender, {"permitir": ["leitura"]}))
        self.assertFalse(kits.permitido(*blender, {"permitir": ["relay:mcp_chamar"]}))
        self.assertFalse(kits.permitido(*blender, {"permitir": ["*"], "bloquear": ["plugin:vvpost-ferramenta-blender/*"]}))
        self.assertFalse(kits.permitido("x", None, {"permitir": ["plugin:vvpost-ferramenta-blender/*"]}))


if __name__ == "__main__":
    unittest.main()
