"""O relatório da prova no SWE-bench (scripts/swebench/relatorio.py): o pareamento esteira × puro e o McNemar exato."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "swebench"))
import relatorio  # noqa: E402


def linha(inst, esteira, resultado, resolvido):
    return {"instancia": inst, "resultado": resultado, "resolvido": resolvido, "onde_parou": "delivered" if esteira else "fim",
            "tags": {"modelo": "nvidia/x", "agente": "opencode" if esteira else "puro:opencode", "esteira": esteira, "dificuldade": "<15 min fix"},
            "uso": {"tokens_in": 100, "tokens_out": 10, "wall_s": 60, "cost_usd": 0}}


class Relatorio(unittest.TestCase):
    def test_mcnemar(self):
        self.assertEqual(relatorio.mcnemar(0, 0), 1.0)
        self.assertAlmostEqual(relatorio.mcnemar(0, 6), 2 / 64)
        self.assertAlmostEqual(relatorio.mcnemar(3, 3), 1.0)

    def test_pareado(self):
        linhas = [linha("a__a-1", True, "acertou", True), linha("a__a-1", False, "nao_corrigiu", False),
                  linha("b__b-2", True, "barrada", True), linha("b__b-2", False, "acertou", True),
                  linha("c__c-3", True, "acertou", True), linha("c__c-3", False, "acertou", True)]
        texto = relatorio.relatorio(5, linhas)
        self.assertIn("| nvidia/x pela esteira | 2/3 |", texto)
        self.assertIn("| nvidia/x puro (OpenCode) | 2/3 |", texto)
        self.assertIn("resolveu 1 que o puro não resolveu e perdeu 1", texto)
        self.assertIn("Perdeu: b__b-2 (barrada", texto)


if __name__ == "__main__":
    unittest.main()


import desperdicios  # noqa: E402


def uso(i, nome, entrada, saida="x" * 400, erro=False):
    return [{"kind": "tool_use", "id": str(i), "name": nome, "input": entrada}, {"kind": "tool_result", "id": str(i), "output": saida, "error": erro}]


class Desperdicios(unittest.TestCase):
    def test_tipos(self):
        ev = (uso(1, "read", {"filePath": "a.py"}) + uso(2, "bash", {"command": "cat a.py"}) +
              uso(3, "bash", {"command": "pytest -q"}) + uso(4, "bash", {"command": "pytest -q"}) + uso(5, "bash", {"command": "pytest -q"}) +
              uso(6, "edit", {"filePath": "b.py"}, "não achou", True) + uso(7, "edit", {"filePath": "b.py"}, "não achou", True))
        linha = {"instancia": "a__a-1", "resolvido": False, "passos": [{"step": "code", "events": ev}],
                 "mcps": [{"mcp": "vvpost", "chamadas": 0, "bytes_saida": 8000, "passo": "code"}, {"mcp": "ambiente", "chamadas": 4}]}
        tipos = {d["tipo"]: d for d in desperdicios.da_linha(linha)}
        self.assertEqual(set(tipos), {"releitura", "laço", "erro", "mcp_ocioso"})
        self.assertIn("a.py lido 2 vezes", tipos["releitura"]["detalhe"])
        self.assertEqual(tipos["mcp_ocioso"]["tokens"], 2000)
        top = desperdicios.top([linha, {**linha, "instancia": "b__b-2"}], n=10)
        self.assertEqual(top[0]["tipo"], "mcp_ocioso")
        self.assertEqual(top[0]["instancias"], ["a__a-1", "b__b-2"])
        self.assertTrue(all(d["acao"] for d in top))
        self.assertIn("maiores desperdícios", relatorio.relatorio(1, [{**linha, **linha_base} for linha_base in [
            {"resultado": "nao_corrigiu", "onde_parou": "x", "tags": {"modelo": "m", "agente": "opencode", "esteira": True, "dificuldade": None}, "uso": {}}]]))


import comum  # noqa: E402


class Dificuldade(unittest.TestCase):
    def test_copia_so_a_dificuldade_do_verified_quando_falta(self):
        mini = [{"instance_id": "a__a-1", "repo": "a/a"}, {"instance_id": "b__b-2", "difficulty": "1-4 hours"}]
        verified = [{"instance_id": "a__a-1", "difficulty": "<15 min fix", "patch": "segredo"},
                    {"instance_id": "b__b-2", "difficulty": "<15 min fix"}]
        out = comum.com_dificuldade(mini, verified)
        self.assertEqual(out[0], {"instance_id": "a__a-1", "repo": "a/a", "difficulty": "<15 min fix"})
        self.assertEqual(out[1]["difficulty"], "1-4 hours")  # a da linha vale

    def test_instancia_fora_do_verified_fica_sem(self):
        self.assertIsNone(comum.com_dificuldade([{"instance_id": "x__x-1"}], [])[0]["difficulty"])


class PorPasso(unittest.TestCase):
    def test_soma_por_passo_e_ordena_pelo_gasto(self):
        linhas = [{"passos": [{"step": "plan", "turns": 3, "input_tokens": 100, "output_tokens": 10, "cache_read_tokens": 890},
                              {"step": "code", "turns": 9, "input_tokens": 50, "output_tokens": 50, "cache_read_tokens": 0},
                              {"step": "fix-1", "turns": 2, "input_tokens": 300, "output_tokens": 0, "cache_read_tokens": 0}]},
                  {"passos": [{"step": "plan", "turns": 1, "input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 1000}]}]
        out = relatorio.por_passo(linhas)
        self.assertEqual([(s["passo"], s["execucoes"], s["turnos"], s["tokens"]) for s in out],
                         [("plan", 2, 4, 2000), ("fix", 1, 2, 300), ("code", 1, 9, 100)])
        self.assertAlmostEqual(sum(s["parte"] for s in out), 1.0)

    def test_aguardar_repetido_nao_e_laco(self):
        ev = [{"kind": "tool_use", "id": str(i), "name": "ambiente_aguardar_ambiente", "input": {"id": "amb-1"}} for i in range(4)]
        self.assertEqual([d for d in desperdicios.do_passo({"events": ev}) if d["tipo"] == "laço"], [])
