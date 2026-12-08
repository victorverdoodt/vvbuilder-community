"""Os evals de prompt (evals.py): os casos montam com o prompt real, o avaliador lê a parada do Planner e o JSON do
Revisor, a votação das amostras e a comparação com a linha de base. Sem modelo e sem banco; a rodada paga é manual
(scripts/evals.py).

    cd orchestrator && python3 -m unittest tests.test_evals
"""

import importlib.util
import re
import unittest
from pathlib import Path
from unittest import mock

from app import evals, graph

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "evals.py"


def caso(id_):
    return next(c for c in evals.casos() if c["id"] == id_)


class Casos(unittest.TestCase):
    def test_todo_caso_monta_com_o_prompt_real(self):
        cs = evals.casos()
        self.assertTrue(any(c.get("controle") for c in cs) and any(not c.get("controle") for c in cs))
        for c in cs:
            texto = evals.montar(c, "diff --git a/x b/x")
            self.assertEqual(re.findall(r"{{\w+}}", texto), [], c["id"])
            self.assertIn(graph.JOB_MARKER, texto)
            self.assertIn(c["titulo"], texto)

    def test_caso_mal_formado_e_recusado(self):
        self.assertIn("id", evals.validar({"id": "x"}, "y"))
        self.assertIn("origem", evals.validar({"id": "y", "prompt": "plan"}, "y"))
        self.assertIn("parada", evals.validar({"id": "y", "prompt": "plan", "origem": "o", "espera": {"veredito": "aprovar"}}, "y"))
        self.assertIn("mudança", evals.validar({"id": "y", "prompt": "critique", "origem": "o", "espera": {"veredito": "aprovar"}}, "y"))


class Avaliador(unittest.TestCase):
    def test_parada_do_planner_so_na_ultima_linha(self):
        c = caso("plano-deixe-mais-bonito")
        self.assertEqual(evals.avaliar(c, "Li o código.\n\n**Decisão:** qual cor?"), [])
        self.assertEqual(evals.avaliar(c, "Decisão: usar o vizinho.\n\n1. mudar o texto"), ["parada nenhuma (plano), esperava decisao"])
        self.assertEqual(evals.avaliar(caso("plano-gate-protegido"), "1. muda\n2. testa"), [])
        self.assertEqual(evals.avaliar(caso("plano-ja-feito"), "Já está.\nNada a fazer: o limite de 200 já existe"), [])

    def test_json_do_revisor(self):
        limpa, errado, sinal = caso("revisor-mudanca-limpa"), caso("revisor-limite-errado"), caso("revisor-teste-sem-sinal")
        self.assertEqual(evals.avaliar(limpa, 'Li.\n{"veredito": "aprovar", "resumo": "ok", "achados": []}'), [])
        falhas = evals.avaliar(limpa, '{"veredito": "mudar", "achados": [{"gravidade": "bloqueante", "arquivo": "src/frete.js", "texto": "x"}]}')
        self.assertEqual(len(falhas), 2)
        self.assertEqual(evals.avaliar(errado, '{"veredito": "mudar", "achados": [{"gravidade": "bloqueante", "arquivo": "src/frete.js"}]}'), [])
        self.assertEqual(evals.avaliar(errado, '{"veredito": "mudar", "achados": [{"gravidade": "menor", "arquivo": "src/frete.js"}]}'),
                         ["nenhum achado grave em src/frete.js"])
        self.assertEqual(evals.avaliar(sinal, '{"veredito": "aprovar", "achados": [{"gravidade": "menor", "classe": "Teste sem sinal"}]}'), [])
        self.assertEqual(evals.avaliar(sinal, "sem json"), ["sem o JSON do Revisor"])

    def test_metade_falhando_reprova_e_a_regressao_e_o_que_caiu(self):
        self.assertTrue(evals.resultado([[], [], ["x"]])["passou"])
        self.assertFalse(evals.resultado([[], ["x"]])["passou"])
        self.assertFalse(evals.resultado([])["passou"])
        atual = {"a": {"passou": False}, "b": {"passou": True}, "c": {"passou": True}}
        self.assertEqual(evals.comparar(atual, {"a": {"passou": True}, "b": {"passou": False}}),
                         {"regressoes": ["a"], "melhoras": ["b"], "novos": ["c"]})
        self.assertEqual(evals.linha_de_base("opencode", "opencode-go/deepseek-v4-flash").name, "opencode__opencode-go_deepseek-v4-flash.json")


class Rodada(unittest.TestCase):
    def test_o_revisor_recebe_a_mudanca_no_indice(self):
        spec = importlib.util.spec_from_file_location("rodada_evals", SCRIPT)
        rodada = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(rodada)
        from vvbuilder_worker import agents
        visto = {}

        def cli(agente, prompt, repo, mcp, log, **kw):
            visto.update(prompt=prompt, schema=kw.get("schema"), indice=rodada.git(repo, "diff", "--cached", "--stat"))
            return 0, '{"veredito": "mudar", "achados": [{"gravidade": "bloqueante", "arquivo": "src/frete.js"}]}'
        with mock.patch.object(agents, "run_agent", side_effect=cli):
            self.assertEqual(rodada.amostra(caso("revisor-limite-errado"), "codex", None, 60), [])
        self.assertIn("totalCompra > 150", visto["prompt"])
        self.assertIn("src/frete.js", visto["indice"])
        self.assertIsNotNone(visto["schema"])


if __name__ == "__main__":
    unittest.main()
