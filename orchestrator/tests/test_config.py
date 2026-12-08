"""O registro das variáveis do orquestrador (config.py): todo VVBUILDER_* que o código lê do ambiente está lá, e nada
sobra."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from app import config

PACOTE = Path(__file__).resolve().parent.parent / "app"
LEITURA = re.compile(r"""environ(?:\.get\(|\[|\.setdefault\()\s*["'](VVBUILDER_[A-Z0-9_]+)["']|getenv\(\s*["'](VVBUILDER_[A-Z0-9_]+)["']""")


def lidas() -> set[str]:
    nomes = set()
    for f in PACOTE.glob("*.py"):
        nomes |= {a or b for a, b in LEITURA.findall(f.read_text(encoding="utf-8"))}
    return nomes


class Registro(unittest.TestCase):
    def test_toda_lida_esta_no_registro(self):
        self.assertEqual(lidas() - config.NOMES, set(), "ponha em config.VARIAVEIS (operação) ou faça dela uma constante (sintonia)")

    def test_nada_sobra_no_registro(self):
        self.assertEqual(config.NOMES - lidas(), set(), "a variável não é mais lida: tire de config.VARIAVEIS")


if __name__ == "__main__":
    unittest.main()


class Referencia(unittest.TestCase):
    def test_pagina_das_variaveis_em_dia(self):
        import subprocess
        import sys

        raiz = PACOTE.parent.parent
        gerada = subprocess.run([sys.executable, str(raiz / "scripts" / "variaveis.py")], capture_output=True, text=True, check=True).stdout
        pagina = (raiz / "vvpost" / "docs" / "variaveis.md").read_text(encoding="utf-8")
        self.assertEqual(pagina, gerada, "rode: python scripts/variaveis.py > vvpost/docs/variaveis.md")
