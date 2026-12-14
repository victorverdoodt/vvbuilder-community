"""Retomar nos gates (api_jobs.retomar_nos_gates): o job que parou nos gates volta neles, com o código dele e a principal
de agora, sem plano nem código; num item, a execução nova que o projeto abriu é cancelada. Sem banco.

    cd orchestrator && python3 -m unittest discover tests
"""

import unittest
from types import SimpleNamespace
from unittest import mock

from app import api_jobs, conducao, db, projetos, tickets


class RetomarNosGates(unittest.TestCase):
    def test_volta_nos_gates_e_cancela_a_execucao_nova_do_item(self):
        q, eventos, iniciados = [], [], []
        estado = SimpleNamespace(values={"fixes": 2})
        with mock.patch.object(conducao, "compiled") as compiled, \
             mock.patch.object(db, "q", side_effect=lambda sql, *a: q.append((sql, a)) or []), \
             mock.patch.object(db, "one", return_value={"ok": 1}), \
             mock.patch.object(db, "event", side_effect=lambda j, k, t, *a: eventos.append((j, t))), \
             mock.patch.object(projetos, "item_do_job", return_value=360), \
             mock.patch.object(projetos, "adotar", return_value="projeto #3: o item 44 adotou o job #353"), \
             mock.patch.object(tickets, "cancel_job") as cancel, \
             mock.patch.object(conducao, "start", side_effect=lambda j, _: iniciados.append(j)):
            compiled.get_state.return_value = estado
            api_jobs.retomar_nos_gates(353)
        self.assertEqual(compiled.update_state.call_args.kwargs["as_node"], "fix")
        self.assertTrue(any("DELETE FROM tasks" in sql and "gates-2" in a for sql, a in q))
        cancel.assert_called_once()
        self.assertEqual(cancel.call_args.args[0], 360)
        self.assertEqual(iniciados, [353])
        self.assertTrue(any("Retomado nos gates" in t for j, t in eventos if j == 353))

    def test_retry_aceita_gates_failed(self):
        with mock.patch.object(db, "one", return_value={"status": "gates_failed", "result": {}, "agent": "claude-code", "ticket": {}}), \
             mock.patch.object(db, "q"), mock.patch.object(api_jobs, "retomar_nos_gates") as nos_gates:
            self.assertEqual(api_jobs.retry(353), {"ok": True})
        nos_gates.assert_called_once_with(353, 0)


class MaisFixes(unittest.TestCase):
    """DW3, 05/11: o Victor deu mais 1 correção ao 421 (item 62), que parou nos gates com as correções esgotadas."""

    def test_sobe_o_max_fixes_e_volta_no_fixer(self):
        q, eventos = [], []
        with mock.patch.object(conducao, "compiled") as compiled, \
             mock.patch.object(db, "q", side_effect=lambda sql, *a: q.append((sql, a)) or []), \
             mock.patch.object(db, "event", side_effect=lambda j, k, t, *a: eventos.append(t)), \
             mock.patch.object(projetos, "item_do_job", return_value=421), mock.patch.object(projetos, "adotar", return_value=None), \
             mock.patch.object(conducao, "start") as start:
            compiled.get_state.return_value = SimpleNamespace(values={"fixes": 3}, next=("fix",))
            api_jobs.retomar_nos_gates(421, 1)
        self.assertEqual(compiled.update_state.call_args.kwargs["as_node"], "gates")
        self.assertIn(("UPDATE jobs SET max_fixes = GREATEST(max_fixes, %s) + %s WHERE id = %s", (3, 1, 421)), q)
        self.assertFalse(any("gates-3" in a for _, a in q))  # os gates da rodada 3 ficam: o fix parte das falhas deles
        self.assertTrue(any("mais 1 correção" in t and "rodada 4" in t for t in eventos))
        start.assert_called_once_with(421, None)

    def test_retry_passa_os_mais_fixes_e_recusa_fora_dos_gates(self):
        from fastapi import HTTPException
        with mock.patch.object(db, "one", return_value={"status": "gates_failed", "result": {}, "agent": "claude-code", "ticket": {}}), \
             mock.patch.object(db, "q"), mock.patch.object(api_jobs, "retomar_nos_gates") as nos_gates:
            api_jobs.retry(421, api_jobs.RetryInput(mais_fixes=2))
        nos_gates.assert_called_once_with(421, 2)
        with mock.patch.object(db, "one", return_value={"status": "failed", "result": {}, "agent": "claude-code", "ticket": {}}), \
             self.assertRaises(HTTPException):
            api_jobs.retry(421, api_jobs.RetryInput(mais_fixes=1))

    def test_nota_vira_nota_do_gerente_e_vale_uma_correcao(self):
        # Teste de aceite da central (14/12): o tentar de novo com nota só rodava os gates, e a nota nunca chegava ao Fixer.
        from app import notas_gerente
        with mock.patch.object(db, "one", return_value={"status": "gates_failed", "result": {}, "agent": "claude-code", "ticket": {}}), \
             mock.patch.object(db, "q"), mock.patch.object(api_jobs, "retomar_nos_gates") as nos_gates, \
             mock.patch.object(api_jobs.assumir, "exigir_livre"), mock.patch.object(api_jobs.parada, "exigir_parados"), \
             mock.patch.object(notas_gerente, "adicionar") as nota:
            api_jobs.retry(421, api_jobs.RetryInput(nota="use RESERVAS_URL", by="painel"))
            nos_gates.assert_called_once_with(421, 1)
            nota.assert_called_once_with(421, "use RESERVAS_URL", "painel")
            nos_gates.reset_mock()
            api_jobs.retry(421, api_jobs.RetryInput(nota="mais duas", mais_fixes=2))
            nos_gates.assert_called_once_with(421, 2)

    def test_o_grafo_vai_ao_fix_com_correcao_sobrando(self):
        # O caminho de verdade no LangGraph: o estado como se os gates tivessem terminado agora, com os gates falhando.
        from langgraph.checkpoint.memory import MemorySaver

        from app import graph
        g = graph.build(MemorySaver())
        for max_fixes, proximo in ((4, ("fix",)), (3, ("gates_failed",))):
            config = {"configurable": {"thread_id": f"t-{max_fixes}"}}
            with mock.patch.object(graph, "job_of", return_value={"id": 421, "max_fixes": max_fixes, "repo": "d/r", "title": "t"}), \
                 mock.patch.object(graph.db, "event"), mock.patch.object(graph, "job_branch", return_value="b", create=True):
                g.update_state(config, {"job_id": 421, "fixes": 3, "gates": {"ok": False, "gates": {"testes": {"ok": False}}}},
                               as_node="gates")
            self.assertEqual(g.get_state(config).next, proximo)

    def test_com_mais_correcoes_que_o_max_fixes_ainda_vai_ao_fix(self):
        # O 421: 3 correções (as da crítica contam) e max_fixes 2. O UPDATE de verdade no banco e o grafo de verdade.
        from langgraph.checkpoint.memory import MemorySaver

        from app import graph
        g = graph.build(MemorySaver())
        config = {"configurable": {"thread_id": "job-421"}}
        job = {"id": 421, "max_fixes": 2, "repo": "d/r", "title": "t"}

        def q(sql, *a):
            if sql.startswith("UPDATE jobs SET max_fixes"):
                job["max_fixes"] = max(job["max_fixes"], a[0]) + a[1]
            return []
        with mock.patch.object(graph, "job_of", side_effect=lambda s: dict(job)), mock.patch.object(graph.db, "event"), \
             mock.patch.object(graph, "job_branch", return_value="b", create=True):
            g.update_state(config, {"job_id": 421, "fixes": 3, "gates": {"ok": False, "gates": {"testes": {"ok": False}}}}, as_node="gates")
            self.assertEqual(g.get_state(config).next, ("gates_failed",))
            with mock.patch.object(conducao, "compiled", g), mock.patch.object(db, "q", side_effect=q), mock.patch.object(db, "event"), \
                 mock.patch.object(projetos, "item_do_job", return_value=421), mock.patch.object(projetos, "adotar", return_value=None), \
                 mock.patch.object(conducao, "start"):
                api_jobs.retomar_nos_gates(421, 1)
        self.assertEqual(job["max_fixes"], 4)
        self.assertEqual(g.get_state(config).next, ("fix",))

    def test_recusa_se_o_grafo_nao_vai_ao_fix(self):
        from fastapi import HTTPException
        with mock.patch.object(conducao, "compiled") as compiled, mock.patch.object(db, "q"), mock.patch.object(db, "event"), \
             mock.patch.object(conducao, "start") as start, self.assertRaises(HTTPException):
            compiled.get_state.return_value = SimpleNamespace(values={"fixes": 3}, next=("gates_failed",))
            api_jobs.retomar_nos_gates(421, 1)
        start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
