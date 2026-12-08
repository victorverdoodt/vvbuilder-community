"""Downloads de sha fixo do preparo (baixar.py): o que confere entra, o que não confere derruba o item, e cada arquivo
baixa uma vez por máquina:

    cd worker && python3 -m unittest discover tests
"""

import hashlib
import json
import os
import pathlib
import tempfile
import unittest

from vvbuilder_worker import baixar, manifest

CONTEUDO = b"tarball"
SHA = hashlib.sha256(CONTEUDO).hexdigest()


class Baixar(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.chamadas = []

    def tearDown(self):
        self.tmp.cleanup()

    def falso(self, conteudo):
        def baixa(url, destino, sha):
            self.chamadas.append(url)
            if hashlib.sha256(conteudo).hexdigest() != sha:
                return f"{url}: sha256 errado"
            pathlib.Path(destino).write_bytes(conteudo)
            return None
        return baixa

    def test_baixa_uma_vez_e_monta_com_o_nome_pedido(self):
        lista = [{"url": "https://codeload.github.com/o/r/tar.gz/abc", "sha256": SHA, "nome": "r.tar.gz"}]
        for _ in range(2):
            self.assertIsNone(baixar.garantir(self.tmp.name, "recomp", lista, lambda _: None, self.falso(CONTEUDO)))
        self.assertEqual(len(self.chamadas), 1)
        self.assertEqual(pathlib.Path(self.tmp.name, "baixados", "item-recomp", "r.tar.gz").read_bytes(), CONTEUDO)

    def test_sha_que_nao_confere_derruba_o_item(self):
        lista = [{"url": "https://github.com/o/r/x", "sha256": SHA, "nome": "x"}]
        erro = baixar.garantir(self.tmp.name, "recomp", lista, lambda _: None, self.falso(b"outro"))
        self.assertIn("sha256", erro)
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "baixados", SHA)))

    def test_download_de_verdade_confere_o_sha(self):
        origem = pathlib.Path(self.tmp.name, "origem")
        origem.write_bytes(CONTEUDO)
        destino = os.path.join(self.tmp.name, "d")
        self.assertIn("esperado", baixar._baixar(origem.as_uri(), destino, "0" * 64))
        self.assertFalse(os.path.exists(destino) or os.path.exists(destino + ".parcial"))
        self.assertIsNone(baixar._baixar(origem.as_uri(), destino, SHA))
        self.assertEqual(pathlib.Path(destino).read_bytes(), CONTEUDO)

    def test_manifesto_valida(self):
        base = {"app": {"command": ["x"]}}
        for item, erro in [({"url": "http://x", "sha256": SHA, "nome": "a"}, "https"),
                           ({"url": "https://x", "sha256": "abc", "nome": "a"}, "sha256"),
                           ({"url": "https://x", "sha256": SHA, "nome": "../a"}, "nome")]:
            with tempfile.TemporaryDirectory() as d:
                pathlib.Path(d, "vvbuilder.json").write_text(json.dumps({**base, "preparar": [{"nome": "p", "command": ["x"], "baixar": [item]}]}))
                with self.assertRaisesRegex(manifest.ManifestError, erro):
                    manifest.load(d)
        with tempfile.TemporaryDirectory() as d:
            ok = {"url": "https://x", "sha256": SHA, "nome": "a.tar.gz"}
            pathlib.Path(d, "vvbuilder.json").write_text(json.dumps({**base, "preparar": [{"nome": "p", "command": ["x"], "baixar": [ok]}]}))
            self.assertEqual(manifest.load(d).preparar[0]["baixar"], [ok])


if __name__ == "__main__":
    unittest.main()
