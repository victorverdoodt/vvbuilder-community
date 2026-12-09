"""O pacote do worker roda no Python da imagem dele, não só no do CI. O #414 pôs uma barra invertida dentro da expressão
de uma f-string, que só o 3.12 aceita (PEP 701): passou no CI e o worker nem importava na imagem, que era Debian
bookworm (3.11). A imagem passou para o trixie (3.13) na fase 1 da criptografia pós-quântica; a conferência fica na
régua do 3.11, mais estrita, que não custa nada.

No 3.11 o teste compila cada arquivo do pacote; no 3.12 ou mais novo, ele lê os tokens das f-strings e acusa o que o
3.11 recusa: barra invertida ou aspas iguais às da f-string dentro de uma expressão, e f-string aninhada com as mesmas
aspas.

    cd worker && python3 -m unittest tests.test_python_da_imagem
"""

from __future__ import annotations

import io
import sys
import tokenize
import unittest
from pathlib import Path

PACOTE = Path(__file__).parents[1] / "vvbuilder_worker"
PYTHON_DA_IMAGEM = (3, 11)


def _aspas(inicio: str) -> str:
    return inicio.lstrip("rRbBuUfF")


def recusado_no_311(fonte: str) -> list[int]:
    """Linhas de f-strings que o Python 3.11 não compila (só no 3.12+, que tem os tokens FSTRING_*)."""
    linhas: list[int] = []
    pilha: list[dict] = []
    for tok in tokenize.generate_tokens(io.StringIO(fonte).readline):
        if tok.type == tokenize.FSTRING_START:
            aspas = _aspas(tok.string)
            if pilha and pilha[-1]["chaves"] > 0 and aspas == pilha[-1]["aspas"]:
                linhas.append(tok.start[0])
            pilha.append({"aspas": aspas, "chaves": 0})
            continue
        if tok.type == tokenize.FSTRING_END:
            pilha.pop()
            continue
        if not pilha or tok.type == tokenize.FSTRING_MIDDLE:
            continue
        topo = pilha[-1]
        if tok.type == tokenize.OP and tok.string == "{":
            topo["chaves"] += 1
        elif tok.type == tokenize.OP and tok.string == "}":
            topo["chaves"] -= 1
        elif topo["chaves"] > 0:
            if "\\" in tok.string:
                linhas.append(tok.start[0])
            elif tok.type == tokenize.STRING and _aspas(tok.string).startswith(topo["aspas"]):
                linhas.append(tok.start[0])
    return sorted(set(linhas))


class PythonDaImagem(unittest.TestCase):
    def test_o_pacote_compila_no_python_da_imagem(self):
        ruins = []
        for arquivo in sorted(PACOTE.rglob("*.py")):
            fonte = arquivo.read_text(encoding="utf-8")
            if sys.version_info[:2] <= PYTHON_DA_IMAGEM:
                try:
                    compile(fonte, str(arquivo), "exec")
                except SyntaxError as e:
                    ruins.append(f"{arquivo.name}:{e.lineno}")
            else:
                ruins += [f"{arquivo.name}:{n}" for n in recusado_no_311(fonte)]
        self.assertEqual(ruins, [], "sintaxe que o Python 3.11 da imagem do worker não aceita")

    @unittest.skipIf(sys.version_info < (3, 12), "os tokens FSTRING_* são do 3.12")
    def test_o_detector_pega_o_que_o_311_recusa(self):
        ruim = "x = f\"a {t.replace('`', '\\u200b')} b\"\n"
        aspas = 'x = f"{d["k"]}"\n'
        aninhada = 'x = f"{f"{1}"}"\n'
        bom = 'c = t.replace("`", "\\u200b")\nx = f"a {c} b {d[\'k\']} {v:>{w}}"\n'
        self.assertEqual(recusado_no_311(ruim), [1])
        self.assertEqual(recusado_no_311(aspas), [1])
        self.assertEqual(recusado_no_311(aninhada), [1])
        self.assertEqual(recusado_no_311(bom), [])


if __name__ == "__main__":
    unittest.main()
