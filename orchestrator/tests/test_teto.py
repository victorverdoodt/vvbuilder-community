"""O teto de rodadas vira diagnóstico (teto.py): a entrega vale tudo, o job espera a nota do gerente em vez de parar.
Sem banco, o caminho do grafo; com VVBUILDER_TEST_DB, as rodadas a mais, a espera e o fim dos diagnósticos.

    cd orchestrator && python3 -m unittest tests.test_teto
"""

from __future__ import annotations

import os
import unittest
from unittest import mock

from app import graph, teto  # noqa: I001 - o graph primeiro: ele importa os grafo_*

DB = os.environ.get("VVBUILDER_TEST_DB")


class Rota(unittest.TestCase):
    def test_no_teto_diagnostica_e_volta_ao_fix(self):
        st = {"job_id": 1, "fixes": 3, "gates": {"ok": False}}
        with mock.patch.object(graph, "job_of", return_value={"id": 1, "max_fixes": 3}), \
                mock.patch("app.grafo_dividir.desviar", return_value="gates_failed"), mock.patch.object(graph.db, "event"), \
                mock.patch.object(graph, "job_branch", return_value="main"):
            with mock.patch.object(teto, "diagnosticar", return_value=True):
                self.assertEqual(graph.after_gates(st), "fix")
            with mock.patch.object(teto, "diagnosticar", return_value=False):
                self.assertEqual(graph.after_gates(st), "gates_failed")

    def test_a_divisao_vem_antes(self):
        st = {"job_id": 1, "fixes": 3, "gates": {"ok": False}}
        with mock.patch.object(graph, "job_of", return_value={"id": 1, "max_fixes": 3}), \
                mock.patch("app.grafo_dividir.desviar", return_value="dividir"), \
                mock.patch.object(teto, "diagnosticar") as d:
            self.assertEqual(graph.after_gates(st), "dividir")
        d.assert_not_called()

    def test_erro_no_diagnostico_para_como_antes(self):
        with mock.patch.object(teto.db, "one", side_effect=RuntimeError("sem banco")), mock.patch.object(teto.db, "log"):
            self.assertFalse(teto.diagnosticar({"id": 1, "max_fixes": 3}, {"fixes": 3}))

    def test_job_automatico_para_como_antes(self):
        from app import condutancia, sintetico
        self.assertEqual(set(teto.AUTOMATICOS), set(condutancia.FORA))
        self.assertEqual(sintetico.TETO_EXTRA, teto.RODADAS * teto.DIAGNOSTICOS_MAX)
        with mock.patch.object(teto.db, "one", return_value={"result": {}, "ticket": {"kind": "benchmark"}}), \
                mock.patch.object(teto.db, "q") as q:
            self.assertFalse(teto.diagnosticar({"id": 1, "max_fixes": 3}, {"fixes": 3}))
        q.assert_not_called()

    def test_o_mesmo_teto_reavaliado_nao_soma_de_novo(self):
        with mock.patch.object(teto.db, "one", return_value={"result": {"teto_rodadas": 1, "teto_rodadas_em": 3}, "ticket": {}}), \
                mock.patch.object(teto.db, "q") as q, mock.patch.object(teto.db, "merge_result") as mr:
            self.assertTrue(teto.diagnosticar({"id": 1, "max_fixes": 5}, {"fixes": 3}))
        q.assert_not_called()
        mr.assert_not_called()

    def test_a_triagem_nunca_sugere_parar(self):
        from app import triagem
        r = {"ok": False, "gates": {"tests": {"ok": False, "output": "FAIL: x"}}}
        with mock.patch("app.decisoes.registrar") as reg, mock.patch.object(triagem, "projeto_do", return_value=None):
            triagem.registrar({"id": 1, "max_fixes": 2, "repo": "d/r"}, 2, r, [])
        self.assertEqual(reg.call_args.args[1], "parar")  # a regra de hoje no teto
        self.assertNotEqual(reg.call_args.kwargs["modelo"], "parar")


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class NoBanco(unittest.TestCase):
    def setUp(self):
        from tests.test_ficha import NoBanco as Base
        Base.setUp(self)
        self.db = teto.db
        self.job = self.db.one("""INSERT INTO jobs (title, issue, repo, agent, status, max_fixes) VALUES ('t', 'i', 'd/r', 'opencode',
                                  'running', 2) RETURNING id, max_fixes""")

    def test_rodadas_a_mais_espera_a_nota_e_para_no_fim(self):
        st = {"fixes": 2, "gates": {"ok": False, "gates": {"tests": {"ok": False, "output": "FAIL: x"}}}, "gate_history": []}
        for i in range(teto.DIAGNOSTICOS_MAX):
            job = dict(self.job)
            self.assertTrue(teto.diagnosticar(job, {**st, "fixes": 2 + i * teto.RODADAS}))
        row = self.db.one("SELECT max_fixes, result FROM jobs WHERE id = %s", self.job["id"])
        self.assertEqual(row["max_fixes"], 2 + teto.DIAGNOSTICOS_MAX * teto.RODADAS)
        self.assertEqual(row["result"]["teto_rodadas"], teto.DIAGNOSTICOS_MAX)
        self.assertIn("esperar_nota", row["result"])
        self.assertIn(teto.AUTO["codigo"], row["result"]["esperar_nota"]["auto"])
        self.assertEqual(len(row["result"]["teto_iteracoes"]), 0)  # o estado do teste não traz a rodada dos gates  # a nota da esteira, pela causa
        self.assertTrue(teto.diagnosticar(dict(self.job), {**st, "fixes": 2 + (teto.DIAGNOSTICOS_MAX - 1) * teto.RODADAS}))
        self.assertEqual(self.db.one("SELECT result FROM jobs WHERE id = %s", self.job["id"])["result"]["teto_rodadas"],
                         teto.DIAGNOSTICOS_MAX)  # reavaliado no mesmo teto: não soma
        self.assertFalse(teto.diagnosticar(dict(self.job), {**st, "fixes": 8}))
        eventos = [e["text"] for e in self.db.q("SELECT text FROM job_events WHERE job_id = %s ORDER BY id", self.job["id"])]
        self.assertTrue(any("não desiste" in e for e in eventos))
        self.assertTrue(any("a esteira para" in e for e in eventos))


if __name__ == "__main__":
    unittest.main()
