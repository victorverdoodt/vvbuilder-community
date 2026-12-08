"""O próprio VVBuilder passa no gate forma do vvbuilder.json dele: nenhum .py acima do teto (B3 do plano de 04/11).
O mesmo gate roda nos jobs do VVBuilder sobre o VVBuilder; aqui ele roda também no CI, para quem muda sem a esteira."""

import os
import unittest

from vvbuilder_worker import forma, manifest

RAIZ = os.path.join(os.path.dirname(__file__), "..", "..")


class FormaDoVVBuilder(unittest.TestCase):
    def test_todo_arquivo_no_teto(self):
        spec = manifest.load(RAIZ)
        self.assertIsNotNone(spec.forma, "o vvbuilder.json do repositório declara a forma")
        ok, texto = forma.conferir(RAIZ, spec.forma)
        self.assertTrue(ok, texto)

    def test_readme_curto(self):
        # O README diz o que é, como subir e as peças; o resto mora nas páginas de vvpost/docs/ (B4).
        tamanho = os.path.getsize(os.path.join(RAIZ, "README.md"))
        self.assertLessEqual(tamanho, 15 * 1024, "o README passou de 15 KB: leve a parte nova para a página da área em vvpost/docs/")


if __name__ == "__main__":
    unittest.main()
