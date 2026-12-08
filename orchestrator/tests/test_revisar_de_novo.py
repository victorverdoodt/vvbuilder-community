"""Revisar de novo (POST /api/jobs/{id}/revisar) e a revisão enxuta de cara (grafo_revisao.enxuta_de_cara). Vídeo, job
530 (10/11): três Revisores parados por tempo num diff de 7.115 linhas, e o job chegou à aprovação sem revisão. Sem banco.

    cd orchestrator && python3 -m unittest discover tests
"""

import unittest
from types import SimpleNamespace
from unittest import mock

from fastapi import HTTPException

from app import api_jobs, conducao, db, graph, grafo_revisao

ESGOTOU = "critique-i3: o agente saiu com -9"


class RevisarDeNovo(unittest.TestCase):
    def test_volta_a_revisao_sem_fixer_nem_gates(self):
        # O grafo de verdade: parado na aprovação humana, volta à critique e não ao fix nem aos gates.
        from langgraph.checkpoint.memory import MemorySaver
        g = graph.build(MemorySaver())
        config = {"configurable": {"thread_id": "job-530"}}
        with mock.patch.object(graph, "job_of", return_value={"id": 530, "max_fixes": 8, "repo": "d/r", "title": "t"}), \
             mock.patch.object(graph.db, "event"):
            g.update_state(config, {"job_id": 530, "fixes": 8, "critique": {"error": ESGOTOU}}, as_node="score")
        self.assertEqual(g.get_state(config).next, ("review",))
        eventos, status = [], []
        with mock.patch.object(conducao, "compiled", g), mock.patch.object(db, "one", return_value={"status": "awaiting_approval"}), \
             mock.patch.object(db, "set_job", side_effect=lambda j, **f: status.append(f["status"])), \
             mock.patch.object(db, "event", side_effect=lambda j, k, t, *a: eventos.append(t)), \
             mock.patch.object(conducao, "start") as start:
            self.assertEqual(api_jobs.revisar_de_novo(530, api_jobs.Quem(by="victor")), {"ok": True})
        self.assertEqual(g.get_state(config).next, ("critique",))
        self.assertEqual(g.get_state(config).values["fixes"], 8)  # nenhuma rodada do Fixer gasta
        self.assertEqual(status, ["running"])
        self.assertTrue(any("victor" in t for t in eventos))
        start.assert_called_once_with(530, None)

    def test_recusa_job_que_foi_revisado_ou_nao_espera_aprovacao(self):
        for status, critique in (("awaiting_approval", {"veredito": "aprovar"}), ("running", {"error": ESGOTOU})):
            with mock.patch.object(conducao, "compiled") as compiled, mock.patch.object(db, "one", return_value={"status": status}), \
                 mock.patch.object(conducao, "start") as start, self.assertRaises(HTTPException):
                compiled.get_state.return_value = SimpleNamespace(values={"critique": critique}, next=("review",))
                api_jobs.revisar_de_novo(530)
            compiled.update_state.assert_not_called()
            start.assert_not_called()


class EnxutaDeCara(unittest.TestCase):
    def rodar(self, state):
        eventos = []
        with mock.patch.object(db, "event", side_effect=lambda j, k, t, *a: eventos.append(t)):
            return grafo_revisao.enxuta_de_cara({"id": 530}, state, "critique-3"), eventos

    def test_diff_grande_comeca_enxuta(self):
        ok, eventos = self.rodar({"evidence": {"lines": 7115}})
        self.assertTrue(ok)
        self.assertIn("7115 linhas", eventos[0])

    def test_revisao_anterior_que_esgotou_o_tempo_comeca_enxuta(self):
        ok, eventos = self.rodar({"evidence": {"lines": 120}, "critique": {"error": ESGOTOU}})
        self.assertTrue(ok)
        self.assertIn("esgotou o tempo", eventos[0])

    def test_diff_pequeno_ou_queda_da_maquina_revisa_inteira(self):
        for state in ({"evidence": {"lines": 120}}, {"critique": {"error": "o sandbox saiu com 137"}}, {}):
            self.assertEqual(self.rodar(state), (False, []))

    def test_a_critique_manda_a_enxuta_na_primeira_tentativa(self):
        pedidos = []

        def dispatch(job, chave, passo, extra):
            pedidos.append((chave, extra))
            return {"veredito": "aprovar"}
        with mock.patch.object(graph, "job_of", return_value={"id": 530, "agent": "claude-code", "repo": "d/r", "title": "t"}), \
             mock.patch.object(graph, "reviewer_for", return_value={"agent": "codex"}), \
             mock.patch.object(db, "one", return_value={"ticket": {}}), mock.patch.object(db, "event"), \
             mock.patch.object(graph, "pedido_da_revisao", return_value={"passadas": 2, "passadas_auto": {}}), \
             mock.patch.object(graph, "dispatch", side_effect=dispatch), \
             mock.patch.object(graph, "com_visual", side_effect=lambda job, key, r, pedido: {**r, "visual": key}), \
             mock.patch.object(graph, "revisao_concluida", side_effect=lambda job, st, who, n, key, t, r: {"critique": r}):
            out = graph.critique({"job_id": 530, "critiques": 3, "evidence": {"lines": 7115}})
        self.assertEqual([c for c, _ in pedidos], ["critique-3"])
        self.assertEqual({k: pedidos[0][1].get(k) for k in ("passadas", "leve_forcado", "sem_visual")},
                         {"passadas": 1, "leve_forcado": True, "sem_visual": True})
        self.assertNotIn("passadas_auto", pedidos[0][1])
        self.assertEqual(out["critique"]["visual"], "critique-3")


if __name__ == "__main__":
    unittest.main()
