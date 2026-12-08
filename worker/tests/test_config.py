"""O registro das variáveis do worker (config.py): todo VVBUILDER_* que o código lê do ambiente está lá (ou nas
internas), e nada sobra; e as de operação ficam abaixo de 60 contando as do orquestrador."""

import os
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from vvbuilder_worker import config  # noqa: E402

PACOTE = Path(__file__).resolve().parent.parent / "vvbuilder_worker"
LEITURA = re.compile(r"""environ(?:\.get\(|\[|\.setdefault\()\s*["'](VVBUILDER_[A-Z0-9_]+)["']|getenv\(\s*["'](VVBUILDER_[A-Z0-9_]+)["']""")


def lidas() -> set[str]:
    nomes = set()
    for f in PACOTE.glob("*.py"):
        nomes |= {a or b for a, b in LEITURA.findall(f.read_text(encoding="utf-8"))}
    return nomes


class Registro(unittest.TestCase):
    def test_toda_lida_esta_no_registro(self):
        faltam = lidas() - config.NOMES - config.INTERNAS
        self.assertEqual(faltam, set(), "ponha em config.VARIAVEIS (operação) ou faça dela uma constante (sintonia)")

    def test_nada_sobra_no_registro(self):
        self.assertEqual(config.NOMES - lidas(), set(), "a variável não é mais lida: tire de config.VARIAVEIS")

    def test_operacao_abaixo_de_60_com_o_orquestrador(self):
        orq = (PACOTE.parent.parent / "orchestrator" / "app" / "config.py").read_text(encoding="utf-8")
        nomes = config.NOMES | set(re.findall(r'Var\("(VVBUILDER_[A-Z0-9_]+)"', orq))
        self.assertLess(len(nomes), 60, sorted(nomes))


if __name__ == "__main__":
    unittest.main()
