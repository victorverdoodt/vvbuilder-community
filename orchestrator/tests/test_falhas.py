"""A falha dos gates enxuta para o Fixer (falhas.py):

    cd orchestrator && python3 -m unittest discover tests
"""

import unittest

from app import falhas, graph

NODE_TEST = """\x1b[32m✔ soma dois números (0.4ms)\x1b[39m
✔ subtrai (0.2ms)
npm warn deprecated glob@7.2.3: Glob versions prior to v9 are no longer supported
\x1b[31m✖ prazo ignora sábado (1.1ms)\x1b[39m
  AssertionError [ERR_ASSERTION]: Expected values to be strictly equal:

  4 !== 5

      at TestContext.<anonymous> (file:///repo/src/frete/prazo.test.ts:12:10)
      at Test.runInAsyncScope (node:async_hooks:206:9)
      at Test.run (node:internal/test_runner/test:631:25)
      at process.processTicksAndRejections (node:internal/process/task_queues:95:5)
Downloading: 45%\rDownloading: 100%
aviso repetido
aviso repetido
aviso repetido
ℹ tests 3
ℹ pass 2
ℹ fail 1"""

REPORT = {
    "version": 1, "outcome": "failed",
    "scenarios": [{"connectorId": "loja", "results": [
        {"endpointId": "prazo", "scenarioId": "sabado", "environmentId": "local", "outcome": "failed", "status": 200,
         "request": {"method": "GET", "url": "http://127.0.0.1:3000/prazo?dia=sabado"},
         "assertions": [{"target": "body.dias", "operator": "equals", "message": "esperava 5, veio 4", "passed": False},
                        {"target": "status", "operator": "equals", "message": "ok", "passed": True}],
         "bodyPreview": '{"dias":4}'},
        {"endpointId": "prazo", "scenarioId": "domingo", "outcome": "passed", "status": 200,
         "request": {"method": "GET", "url": "http://127.0.0.1:3000/prazo?dia=domingo"}, "assertions": []}]}],
    "flows": [{"environmentId": "local", "report": {"flowId": "checkout", "results": [
        {"name": "pagar", "status": "error", "error": {"code": "HTTP_500", "message": "Internal Server Error"},
         "request": {"method": "POST", "url": "http://127.0.0.1:3000/pagar"}},
        {"name": "carrinho", "status": "passed"}]}}],
    "issues": [],
}


class Saida(unittest.TestCase):
    def test_tira_cor_teste_que_passou_aviso_e_pilha_das_bibliotecas(self):
        text = falhas.lean_output(NODE_TEST)
        self.assertNotIn("\x1b", text)
        self.assertNotIn("soma dois", text)
        self.assertNotIn("npm warn", text)
        self.assertNotIn("Downloading", text)
        self.assertIn("✖ prazo ignora sábado", text)
        self.assertIn("4 !== 5", text)
        self.assertIn("src/frete/prazo.test.ts:12:10", text)  # o quadro do repositório fica
        self.assertIn("(3 linha(s) de pilha das bibliotecas)", text)
        self.assertIn("aviso repetido\n    (a linha acima mais 2 vez(es))", text)
        self.assertIn("ℹ fail 1", text)
        self.assertLess(len(text), len(NODE_TEST) * 0.7)

    def test_corta_no_meio_em_linha_inteira(self):
        text = falhas.lean_output("\n".join(f"erro {i}" for i in range(2000)), limit=200)
        self.assertTrue(text.startswith("erro 0\n"))
        self.assertTrue(text.endswith("erro 1999"))
        self.assertRegex(text, r"\n    \(… \d+ linha\(s\) cortada\(s\) …\)\nerro \d+\n")
        self.assertLessEqual(len(text), 200)

    def test_aponta_a_saida_inteira(self):
        text = falhas.gate_text("tests", {"ok": False, "output": "falhou", "log": ".vvbuilder/gates/tests.log"})
        self.assertIn(".vvbuilder/gates/tests.log", text)

    def test_com_o_indice_do_log_o_fixer_vai_direto_ao_trecho(self):
        g = {"ok": False, "output": "falhou", "log": ".vvbuilder/gates/tests.log",
             "indice": ["402: FAIL: test_m6_duelo", "405: == grupo recomp saiu com 1"] + [f"{i}: FAIL x{i}" for i in range(50)]}
        text = falhas.gate_text("tests", g)
        self.assertIn("402: FAIL: test_m6_duelo", text)
        self.assertIn("sed -n", text)
        self.assertEqual(text.count(": FAIL x"), falhas.INDICE_MAX - 2)
        self.assertLess(text.index("402: FAIL"), text.index("falhou"))  # o índice antes do trecho: o corte é pelo fim

class Contrato(unittest.TestCase):
    def test_so_o_que_falhou_com_requisicao_assercao_e_corpo(self):
        text = falhas.contract_failures(REPORT)
        self.assertIn("- loja/prazo › sabado [local]: GET http://127.0.0.1:3000/prazo?dia=sabado → 200", text)
        self.assertIn("body.dias equals: esperava 5, veio 4", text)
        self.assertIn('corpo: {"dias":4}', text)
        self.assertNotIn("domingo", text)
        self.assertNotIn("status equals", text)
        self.assertIn("- fluxo checkout [local] › pagar (POST http://127.0.0.1:3000/pagar): HTTP_500: Internal Server Error", text)
        self.assertNotIn("carrinho", text)

    def test_path_param_codificado_duas_vezes_ganha_a_dica(self):
        # R15, job 509: o cenário mandava /pedidos/%25E0 e esperava o 400 do id malformado; o servidor via o texto "%E0".
        r = {"endpointId": "pedido", "scenarioId": "malformado", "outcome": "failed", "status": 404,
             "request": {"method": "GET", "url": "http://127.0.0.1:3000/pedidos/%25E0%25A4"},
             "assertions": [{"target": "status", "operator": "equals", "message": "esperava 400, veio 404", "passed": False}]}
        text = falhas.contract_failures({"scenarios": [{"connectorId": "loja", "results": [r]}]})
        self.assertIn("/pedidos/%25E0%25A4 → 404", text)
        self.assertIn(falhas.DUPLO_NOTA, text)
        r["request"]["url"] = "http://127.0.0.1:3000/busca?q=100%25"  # o "%" literal no texto não ganha a dica
        self.assertNotIn("%25:", falhas.contract_failures({"scenarios": [{"connectorId": "loja", "results": [r]}]}))

    def test_lista_tem_teto(self):
        results = [{"endpointId": "e", "scenarioId": f"s{i}", "outcome": "error", "error": {"code": "X", "message": "m"}} for i in range(20)]
        text = falhas.contract_failures({"scenarios": [{"connectorId": "c", "results": results}]})
        self.assertIn("s11", text)
        self.assertNotIn("s12", text)
        self.assertIn("e mais 8 falha(s)", text)

    def test_formato_desconhecido_volta_para_o_json(self):
        text = falhas.gate_text("contract", {"ok": False, "report": {"outro": "formato"}})
        self.assertIn('Relatório do VVPost:\n{"outro": "formato"}', text)


class ParaOFixer(unittest.TestCase):
    def test_so_os_gates_que_falharam_e_o_codigo_de_saida(self):
        gates = {"ok": False, "gates": {"lint": {"ok": True, "output": "tudo certo"},
                                        "tests": {"ok": False, "exitCode": 1, "output": NODE_TEST},
                                        "contract": {"ok": False, "exitCode": 1, "report": REPORT, "output": "✔ loja/prazo/domingo"}}}
        text = graph.failures_text(gates)
        self.assertNotIn("lint", text)
        self.assertIn("### tests\n(saiu com código 1)", text)
        self.assertIn("### contract", text)
        self.assertIn("Cenários do VVPost que falharam:", text)
        self.assertNotIn('"version"', text)

    def test_teto_do_texto_todo(self):
        gates = {"gates": {f"g{i}": {"ok": False, "output": "x" * 2900} for i in range(6)}}
        text = falhas.failures_text(gates)
        self.assertLessEqual(len(text), falhas.TOTAL_MAX + 60)
        self.assertTrue(text.endswith("(mais falhas cortadas pelo limite de tamanho)"))

    def test_sem_gate_reprovado(self):
        self.assertEqual(falhas.failures_text({"gates": {}}), "(sem detalhes)")


if __name__ == "__main__":
    unittest.main()


class MortoPeloTempo(unittest.TestCase):
    def test_gate_morto_diz_que_algo_ficou_aberto(self):
        text = falhas.gate_text("tests", {"ok": False, "exitCode": -9, "output": "ok 4 - prototipo"})
        self.assertIn(falhas.MORTO_NOTA, text)

    def test_grupo_morto_tambem(self):
        text = falhas.gate_text("tests", {"ok": False, "grupos": {"node": {"ok": False, "exitCode": 137}}})
        self.assertIn(falhas.MORTO_NOTA, text)

    def test_falha_comum_sem_a_nota(self):
        self.assertNotIn(falhas.MORTO_NOTA, falhas.gate_text("tests", {"ok": False, "exitCode": 1, "output": "x"}))
