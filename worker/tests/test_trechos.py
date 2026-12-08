"""Os trechos que o plano cita, anexados ao prompt do Coder (trechos.py):

    cd worker && python3 -m unittest discover tests
"""

import os
import tempfile
import unittest

from vvbuilder_worker import trechos


def repo(files: dict[str, str]) -> str:
    root = tempfile.mkdtemp()
    for path, text in files.items():
        full = os.path.join(root, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as f:
            f.write(text)
    return root


LINES = "\n".join(f"linha {i}" for i in range(1, 301))
PROMPT = """Regras com `.vvbuilder/capturas.json`.

## Este job

Plano aprovado:
- Mudar `src/frete/prazo.ts:20-22` e ./src/frete/prazo.ts:25 (o mesmo trecho), e o teste src/frete/prazo.test.ts:5.
- Ver também .env:1, ../fora.ts:1 e nao/existe.ts:3.

{{trechos}}
"""


class Referencias(unittest.TestCase):
    def test_junta_intervalos_proximos_do_mesmo_arquivo(self):
        self.assertEqual(trechos.refs("a/b.ts:10-12 e a/b.ts:15 e a/b.ts:80 e c.py:3"),
                         [("a/b.ts", 10, 15), ("a/b.ts", 80, 80), ("c.py", 3, 3)])

    def test_ignora_url_e_hora(self):
        self.assertEqual(trechos.refs("veja http://127.0.0.1:3000/x às 10:30"), [])


class Bloco(unittest.TestCase):
    def test_anexa_os_trechos_com_margem_e_deixa_de_fora_o_que_nao_e_codigo(self):
        root = repo({"src/frete/prazo.ts": LINES, "src/frete/prazo.test.ts": LINES, ".env": "SEGREDO=1"})
        text = trechos.with_snippets(PROMPT, root)
        self.assertNotIn("{{trechos}}", text)
        self.assertIn("`src/frete/prazo.ts` linhas 17-28:", text)
        self.assertIn("   17  linha 17", text)
        self.assertNotIn("linha 16\n", text.split("prazo.ts` linhas")[1].split("```")[1][:20])
        self.assertIn("`src/frete/prazo.test.ts` linhas 2-8:", text)
        self.assertNotIn("SEGREDO", text)
        self.assertNotIn("fora.ts` linhas", text)

    def test_trecho_grande_e_cortado_e_o_bloco_tem_teto(self):
        root = repo({f"m{i}.ts": LINES for i in range(12)})
        plan = "## Este job\n" + " ".join(f"m{i}.ts:1-300" for i in range(12)) + "\n{{trechos}}"
        text = trechos.with_snippets(plan, root)
        self.assertIn("(cortado)", text)
        self.assertIn("ficaram de fora pelo limite de tamanho", text)
        self.assertLess(len(text), trechos.BLOCK_MAX + 1000)

    def test_sem_referencia_a_linha_some(self):
        self.assertEqual(trechos.with_snippets("## Este job\nPlano: nada\n\n{{trechos}}\n", repo({})), "## Este job\nPlano: nada\n")
        self.assertEqual(trechos.with_snippets("sem marcador a.ts:1", repo({})), "sem marcador a.ts:1")


if __name__ == "__main__":
    unittest.main()
