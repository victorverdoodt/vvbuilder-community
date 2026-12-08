"""O braço puro do SWE-bench no grafo (grafo_puro.py): o job só roda o Coder, com o prompt neutro fora de "prompt" (o
despacho não põe memória nem jobs parecidos nele), e fecha sem gates, Revisor, Fixer nem PR."""

import unittest
from unittest import mock

from app import graph  # o graph primeiro, como o app carrega
from app import grafo_plano, grafo_puro

JOB = {"id": 7, "title": "t", "issue": "Session.get ignora o timeout", "repo": "bench-psf__requests-1", "agent": "opencode"}


class GrafoPuro(unittest.TestCase):
    def test_code_do_puro_despacha_o_prompt_neutro(self):
        ticket = {"kind": "benchmark", "puro": True, "case": "psf__requests-1"}
        with mock.patch.object(graph, "job_of", return_value=JOB), mock.patch.object(graph, "_ticket", return_value=ticket), \
                mock.patch.object(grafo_puro.benchmark_swe, "prompt_puro", side_effect=lambda c, i: f"[{c}] {i}"), \
                mock.patch.object(graph, "dispatch", return_value={"summary": "ok"}) as d, mock.patch.object(grafo_puro.db, "merge_result"):
            out = grafo_plano.code({"job_id": 7})
        args = d.call_args.args
        self.assertEqual(args[:3], (JOB, "code", "code"))
        self.assertEqual(args[3], {"puro": True, "prompt_puro": "[psf__requests-1] Session.get ignora o timeout"})
        self.assertNotIn("prompt", args[3])
        self.assertEqual(out["code"], {"summary": "ok"})

    def test_depois_do_code_o_puro_fecha_e_a_esteira_vai_aos_gates(self):
        with mock.patch.object(graph, "job_of", return_value=JOB):
            with mock.patch.object(graph, "_ticket", return_value={"kind": "benchmark", "puro": True}):
                self.assertEqual(grafo_puro.after_code({"job_id": 7}), "puro")
            with mock.patch.object(graph, "_ticket", return_value={"kind": "benchmark"}):
                self.assertEqual(grafo_puro.after_code({"job_id": 7}), "gates")
            with mock.patch.object(graph, "_ticket", return_value={"kind": "projeto", "puro": True}):
                self.assertEqual(grafo_puro.after_code({"job_id": 7}), "gates")  # só no benchmark

    def test_fim_entrega_sem_pr(self):
        with mock.patch.object(grafo_puro.db, "merge_result") as m, mock.patch.object(grafo_puro.db, "set_job") as s, \
                mock.patch.object(grafo_puro.db, "event"):
            grafo_puro.fim({"job_id": 7})
        m.assert_called_once_with(7, {"delivery": {"puro": True}})
        s.assert_called_once_with(7, status="delivered", current_step=None)


if __name__ == "__main__":
    unittest.main()
