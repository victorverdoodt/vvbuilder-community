"""A regra de entrada (vvpost/docs/entrada-e-prazos.md): todo mecanismo desligado por padrão tem uma linha na tabela
dos prazos, com o que decide se ele fica. O modo de investigação é desligado de propósito e fica de fora."""

from __future__ import annotations

import unittest
from pathlib import Path

from app import mecanismos

PAGINA = Path(__file__).resolve().parent.parent.parent / "vvpost" / "docs" / "entrada-e-prazos.md"


class Prazos(unittest.TestCase):
    def test_todo_desligado_tem_prazo(self):
        texto = PAGINA.read_text(encoding="utf-8")
        linhas = [l for l in texto.splitlines() if l.startswith("| ") and "mecanismo `" in l]
        faltam = [m for m in mecanismos.DESLIGADOS if m != "investigacao" and not any(f"mecanismo `{m}`" in l for l in linhas)]
        self.assertEqual(faltam, [], "ponha o mecanismo na tabela de entrada-e-prazos.md, com a data e o que decide")


if __name__ == "__main__":
    unittest.main()
