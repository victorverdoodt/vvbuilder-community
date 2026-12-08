"""Conflito de um item de projeto resolvido no PR (projetos.a_resolver, graph._dispatch): a pasta parte da branch do PR
com o merge da principal, sem plano, e o Revisor faz uma passada só no que o conflito mexeu. Sem banco:

    cd orchestrator && python3 -m unittest discover tests
"""

import unittest
from unittest import mock

from app import graph

TICKET = {"kind": "projeto", "projeto": 3, "fase": "conflito", "item": "4",
          "resolver_conflito": {"branch": "vvbuilder/job-283", "pr": 6, "job": 283, "merge_from": "main"}}


class Dispatch(unittest.TestCase):
    JOB = {"id": 286, "title": "t", "issue": "i", "repo": "d/r", "agent": "opencode"}

    def payload(self, step: str, ticket: dict) -> dict:
        rows = []

        def one(sql, *a):
            if "FROM tasks" in sql:
                return {"status": "done", "result": {}, "error": None} if "status" in sql else None
            if "FROM projetos" in sql:
                return {}
            return {"status": "running", "ticket": ticket}

        with mock.patch.object(graph.db, "one", side_effect=one), \
             mock.patch.object(graph.db, "q", side_effect=lambda sql, *a: rows.append((sql, a))), \
             mock.patch.object(graph.db, "set_job"), mock.patch.object(graph.db, "job_rodando", return_value=True), mock.patch.object(graph.db, "log"), mock.patch.object(graph.db, "event"), \
             mock.patch.object(graph.esteira, "aplicar_perfil", side_effect=lambda job, step, extra: ({}, extra)), \
             mock.patch.object(graph.esteira, "regras", return_value={}), \
             mock.patch.object(graph.budget, "check", return_value={}), \
             mock.patch.object(graph.mecanismos, "do_job", return_value={}), \
             mock.patch.object(graph.memory, "block", return_value=""), \
             mock.patch.object(graph.memory, "similar_block", return_value=("", [])), \
             mock.patch.object(graph, "plan_step", return_value="nunca"), \
             mock.patch.object(graph.replicas, "task_waiter") as w, mock.patch.object(graph.replicas, "lost", return_value=False):
            w.return_value.__enter__.return_value = mock.Mock()
            graph._dispatch(self.JOB, step, step, {"prompt": "p"}, 5)
        return next(a[3].obj for sql, a in rows if "INSERT INTO tasks" in sql)

    def test_parte_da_branch_do_pr_com_o_merge_da_principal(self):
        p = self.payload("code", TICKET)
        self.assertEqual(p["job"]["continue_from"], "vvbuilder/job-283")
        self.assertEqual(p["job"]["merge_from"], "main")
        self.assertTrue(p["so_conflito"])
        self.assertTrue(self.payload("critique", TICKET)["so_conflito"])
        self.assertNotIn("so_conflito", self.payload("gates", TICKET))

    def test_arquivos_do_gerente(self):
        self.assertNotIn("arquivos_do_gerente", self.payload("code", TICKET))  # o padrão fica com o worker
        with mock.patch.object(graph, "ARQUIVOS_DO_GERENTE", ["projeto/*"]):
            self.assertEqual(self.payload("code", TICKET)["arquivos_do_gerente"], ["projeto/*"])

    def test_item_comum_nao_muda(self):
        p = self.payload("code", {"kind": "projeto", "projeto": 3, "fase": "execucao", "item": "4"})
        self.assertIsNone(p["job"]["merge_from"])
        self.assertIsNone(p["job"]["continue_from"])
        self.assertNotIn("so_conflito", p)


class Regras(unittest.TestCase):
    def test_sem_plano_e_uma_passada_do_revisor(self):
        with mock.patch.object(graph.db, "one", return_value={"ticket": TICKET}), \
             mock.patch.object(graph.esteira, "regras", return_value={"plan_step": "sempre", "reviewer_passes": "2"}):
            self.assertEqual(graph.plan_step({"id": 286, "repo": "d/r"}), "nunca")
            self.assertEqual(graph.revisor_passadas({"id": 286, "repo": "d/r"}), 1)


if __name__ == "__main__":
    unittest.main()
