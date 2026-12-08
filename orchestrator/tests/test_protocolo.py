"""O protocolo entre os agentes (protocolo.py): esquemas das arestas, validação, leitura do plano e das falhas, espera_voce.

    cd orchestrator && python3 -m unittest tests.test_protocolo
"""

from __future__ import annotations

import os
import unittest

from app import protocolo as pr

RAIZ = os.path.join(os.path.dirname(__file__), "..", "..")

PLANO = """Responder 404 quando o pedido não existe, em vez de 500.

## Passos
1. Tratar o pedido inexistente em `src/loja/pedidos.ts:40-52`
2. Adicionar o cenário buscar/nao-encontrado em vvpost/flows/pedidos.yaml
3. Rodar npm test e o contrato

## Critério de pronto
- GET /pedidos/999 devolve 404 com o corpo de erro

## Riscos
- O handler de erro global pode engolir o 404

Tamanho: pequena
"""


def estrito(esq: dict, onde: str = "") -> list[str]:
    """O modo estrito da OpenAI (o do Codex): todo objeto fecha os campos e lista todos em required."""
    erros = []
    if "object" in (esq["type"] if isinstance(esq["type"], list) else [esq["type"]]):
        if esq.get("additionalProperties") is not False or set(esq.get("required", [])) != set(esq.get("properties", {})):
            erros.append(onde or "raiz")
        for k, v in esq.get("properties", {}).items():
            erros += estrito(v, f"{onde}.{k}")
    if "items" in esq:
        erros += estrito(esq["items"], f"{onde}[]")
    return erros


class Esquemas(unittest.TestCase):
    def test_estritos(self):
        for aresta, esq in pr.ESQUEMAS.items():
            self.assertEqual(estrito(esq), [], aresta)
        self.assertEqual(set(pr.ESQUEMAS), set(pr.ARESTAS))
        self.assertEqual(set(pr.TETO), set(pr.ARESTAS))

    def test_copia_do_worker_identica(self):
        with open(os.path.join(RAIZ, "orchestrator", "app", "protocolo.py"), "rb") as a, \
                open(os.path.join(RAIZ, "worker", "vvbuilder_worker", "protocolo.py"), "rb") as b:
            self.assertEqual(a.read(), b.read(), "mude os dois protocolo.py juntos")


class Validar(unittest.TestCase):
    def test_pacote_bom(self):
        p = {"objetivo": "x", "arquivos": [{"caminho": "a.py", "papel": "mudar", "linhas": None}], "passos": [{"verbo": "mudar", "alvo": "a"}],
             "criterio": ["y"], "riscos": [], "duvida": None}
        self.assertEqual(pr.validar("planner→coder", p), [])

    def test_erros(self):
        p = {"objetivo": 1, "arquivos": [], "passos": [{"verbo": "inventar", "alvo": "a"}] * 8, "criterio": [], "riscos": [], "extra": 1}
        erros = " | ".join(pr.validar("planner→coder", p))
        for trecho in ("objetivo: tipo", "fora do vocabulário", "8 itens", "duvida: faltando", "extra: campo fora do esquema"):
            self.assertIn(trecho, erros)

    def test_teto_e_palavras(self):
        longo = {"pergunta": " ".join(["palavra"] * 150), "opcoes": []}
        erros = pr.validar("espera_voce", longo)
        self.assertTrue(any("teto" in e or "palavras" in e for e in erros))


class DoTexto(unittest.TestCase):
    def test_plano(self):
        p = pr.plano_de_texto(PLANO)
        self.assertEqual(p["objetivo"], "Responder 404 quando o pedido não existe, em vez de 500.")
        self.assertEqual([x["verbo"] for x in p["passos"]], ["mudar", "criar", "testar"])
        self.assertEqual(p["arquivos"][0], {"caminho": "src/loja/pedidos.ts", "papel": "mudar", "linhas": "40-52"})
        self.assertEqual(p["criterio"], ["GET /pedidos/999 devolve 404 com o corpo de erro"])
        self.assertEqual(len(p["riscos"]), 1)
        self.assertIsNone(p["duvida"])
        self.assertEqual(pr.validar("planner→coder", p), [])
        m = pr.medir("planner→coder", PLANO, p)
        self.assertFalse(m["fora_do_esquema"])
        self.assertEqual(m["chars_texto"], len(PLANO))

    def test_plano_com_duvida_e_passos_demais(self):
        texto = "\n".join(f"{i}. mexer no item {i}" for i in range(1, 10)) + "\nDecisão: usar a fila nova ou a antiga?"
        p = pr.plano_de_texto(texto)
        self.assertEqual(p["duvida"], "usar a fila nova ou a antiga?")
        self.assertTrue(pr.medir("planner→coder", texto, p)["fora_do_esquema"])

    def test_verbo(self):
        self.assertEqual(pr.verbo("Corrigir o handler"), "mudar")
        self.assertEqual(pr.verbo("Implementar a rota"), "criar")
        self.assertEqual(pr.verbo("Algo sem verbo"), "mudar")

    def test_falhas(self):
        gates = {"ok": False, "gates": {
            "build": {"ok": True},
            "tests": {"ok": False, "exitCode": 1, "output": "  ✓ lista\n  ✗ busca\nAssertionError: esperado 404\n    at Object.<anonymous> (src/loja/pedidos.ts:44:9)\n"},
            "lint": {"ok": False, "output": "src/a.ts(3,1): error TS2304"}}}
        p = pr.pacote_falhas(gates, ja_tentado=["assinatura antiga"])
        self.assertEqual(pr.validar("gates→fixer", p), [])
        t = {f["gate"]: f for f in p["falhas"]}
        self.assertEqual(set(t), {"tests", "lint"})
        self.assertEqual((t["tests"]["classe"], t["tests"]["arquivo"], t["tests"]["linha"]), ("teste", "src/loja/pedidos.ts", 44))
        self.assertEqual(t["tests"]["mensagem"], "✗ busca")
        self.assertEqual(t["lint"]["classe"], "lint")
        self.assertEqual(t["tests"]["ja_tentado"], ["assinatura antiga"])

    def test_falhas_cabem_no_teto(self):
        enorme = "\n".join(f"erro na linha {i} " + "x" * 200 for i in range(200))
        gates = {"gates": {f"g{i}": {"ok": False, "output": enorme} for i in range(6)}}
        p = pr.pacote_falhas(gates, classe="infra")
        self.assertLessEqual(pr.tamanho(p), pr.TETO["gates→fixer"])
        self.assertTrue(p["falhas"])
        self.assertTrue(all(f["classe"] == "infra" for f in p["falhas"]))

    def test_espera_voce(self):
        q = pr.espera_voce("Qual dos dois caminhos?\na) manter a fila\nb) trocar pela nova")
        self.assertEqual(q["opcoes"], ["manter a fila", "trocar pela nova"])
        self.assertEqual(q["pergunta"], "Qual dos dois caminhos?")
        self.assertFalse(q["cortada"])
        longa = pr.espera_voce(" ".join(["palavra"] * 150))
        self.assertTrue(longa["cortada"])
        self.assertEqual(pr.validar("espera_voce", {k: longa[k] for k in ("pergunta", "opcoes", "pedido")}), [])
        self.assertIsNone(longa["pedido"])

    def test_espera_voce_com_pedido_tipado(self):
        q = pr.espera_voce("O item 3 precisa do repositório do produto.", ["registrar", "parar"], {"tipo": "repositorio", "para": "3", "detalhe": "gravar as telas"})
        self.assertEqual(q["pedido"], {"tipo": "repositorio", "para": "3", "detalhe": "gravar as telas"})
        self.assertEqual(pr.validar("espera_voce", {k: q[k] for k in ("pergunta", "opcoes", "pedido")}), [])
        self.assertIsNone(pr.espera_voce("x", None, {"tipo": "inventado"})["pedido"])
        erros = pr.validar("espera_voce", {"pergunta": "x", "opcoes": [], "pedido": {"tipo": "cafe", "para": None, "detalhe": None}})
        self.assertTrue(any("fora do vocabulário" in e for e in erros))


if __name__ == "__main__":
    unittest.main()
