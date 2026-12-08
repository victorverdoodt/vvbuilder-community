"""O harness dos agentes no orquestrador: o passo de plano opcional (graph.plan_step) e o marcador {{gates}} que o
worker preenche nos prompts do Coder e do Fixer. Sem banco (o db é trocado por dublês):

    cd orchestrator && python3 -m unittest discover tests
"""

import unittest
from unittest import mock

from app import graph


class PlanoOpcional(unittest.TestCase):
    def run_plan(self, ticket: dict, regras: dict):
        events, dispatched = [], []
        with mock.patch.object(graph, "job_of", return_value={"id": 7, "title": "t", "issue": "i", "repo": "loja"}), \
             mock.patch.object(graph.db, "one", return_value={"ticket": ticket}), \
             mock.patch.object(graph.db, "event", side_effect=lambda *a: events.append(a)), \
             mock.patch.object(graph.db, "merge_result"), \
             mock.patch.object(graph.esteira, "regras", return_value=regras), \
             mock.patch.object(graph, "dispatch", side_effect=lambda *a, **k: dispatched.append(a) or {"plan": "o plano"}):
            return graph.plan({"job_id": 7}), dispatched, events

    def test_padrao_roda_o_planner(self):
        state, dispatched, _ = self.run_plan({}, {})
        self.assertEqual(state["plan"], "o plano")
        self.assertEqual(len(dispatched), 1)

    def test_nunca_vai_direto_ao_coder(self):
        state, dispatched, events = self.run_plan({}, {"plan_step": "nunca"})
        self.assertEqual(dispatched, [])
        self.assertEqual(state["plan"], graph.SEM_PLANO)
        self.assertEqual(state["fixes"], 0)
        self.assertIn("plan_step = nunca", events[0][2])

    def test_rodada_do_benchmark_manda_mais_que_a_regra(self):
        _, dispatched, _ = self.run_plan({"kind": "benchmark", "plano": "nunca"}, {"plan_step": "sempre"})
        self.assertEqual(dispatched, [])
        _, dispatched, _ = self.run_plan({"kind": "benchmark", "plano": "sempre"}, {"plan_step": "nunca"})
        self.assertEqual(len(dispatched), 1)


class MarcadorDosGates(unittest.TestCase):
    def test_coder_e_fixer_levam_o_marcador_para_o_worker(self):
        for name in ("code", "fix"):
            text = graph.prompt(name, title="t", issue="i", plan="p", failures="f", history="h")
            self.assertIn("{{gates}}", text, name)
            self.assertNotIn("npm test", text, name)


class FixerComHistorico(unittest.TestCase):
    def state(self):
        return {"job_id": 7, "plan": "p", "session": "s-coder", "fixes": 1,
                "gates": {"ok": False, "gates": {"tests": {"ok": False, "output": "falhou x"}, "contract_lint": {"ok": True}}},
                "gate_history": [{"iteration": 0, "ok": False, "gates": {"tests": False, "contract_lint": False}},
                                 {"iteration": 1, "ok": False, "gates": {"tests": False, "contract_lint": True}}],
                "attempts": [{"round": 0, "who": "Coder", "summary": "mudei o prazo"},
                             {"round": 1, "who": "Fixer", "reason": "tests, contract_lint", "summary": "ajustei o contrato"}]}

    def test_historico_diz_o_que_cada_rodada_fez_e_o_que_os_gates_disseram(self):
        text = graph.history_text(self.state())
        self.assertIn("Rodada 0, Coder; depois dela falharam: tests, contract_lint. Resumo dela: mudei o prazo", text)
        self.assertIn("Rodada 1, Fixer (corrigindo tests, contract_lint); depois dela falharam: tests.", text)

    def test_fixer_recebe_a_sessao_e_o_historico_e_guarda_a_nova(self):
        sent = {}

        def dispatch(job, key, step, extra, **kw):
            sent.update(extra)
            return {"summary": "corrigi o sábado", "session": "s-fix"}

        with mock.patch.object(graph, "job_of", return_value={"id": 7, "title": "t", "issue": "i", "repo": "loja"}), \
             mock.patch.object(graph, "dispatch", side_effect=dispatch):
            out = graph.fix(self.state())
        self.assertEqual(sent["resume"], "s-coder")
        self.assertIn("Rodada 1, Fixer", sent["prompt"])
        self.assertNotIn("{{history}}", sent["prompt"])
        self.assertEqual(out["session"], "s-fix")
        self.assertEqual(out["attempts"][-1], {"round": 2, "who": "Fixer", "reason": "tests", "summary": "corrigi o sábado"})


if __name__ == "__main__":
    unittest.main()
