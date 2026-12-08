"""A passagem literal (passagem_literal.py, mecanismo passagem_literal): as trocas das últimas execuções do Coder e do
Fixer, das mais novas para as mais velhas até o orçamento, e só com o mecanismo ligado no job. Contra Postgres
(VVBUILDER_TEST_DB):

    cd orchestrator && VVBUILDER_TEST_DB=... python3 -m unittest tests.test_passagem_literal
"""

import json
import os
import unittest
from unittest import mock


def eventos(n):
    out = []
    for i in range(n):
        out += [{"kind": "text", "text": f"mensagem {i}"}, {"kind": "tool_use", "id": f"t{i}", "name": "Bash", "input": {"command": f"make {i}"}},
                {"kind": "tool_result", "id": f"t{i}", "output": f"saída {i}", "error": i == 1}, {"kind": "thinking", "text": "não entra"}]
    return out


@unittest.skipUnless(os.environ.get("VVBUILDER_TEST_DB"), "precisa do Postgres (VVBUILDER_TEST_DB)")
class Literal(unittest.TestCase):
    def setUp(self):
        from app import db, passagem_literal
        from tests.test_cache_por_cli import CachePorCli
        CachePorCli.setUp(self)
        self.db, self.pl = db, passagem_literal
        self.job = db.one("INSERT INTO jobs (title, issue, repo, agent) VALUES ('t', 'i', 'r', 'opencode') RETURNING id")["id"]
        for key, step, n in (("plan", "plan", 1), ("code", "code", 2), ("fix-1", "fix", 2)):
            t = db.one("INSERT INTO tasks (job_id, key, step, payload) VALUES (%s, %s, %s, '{}') RETURNING id", self.job, key, step)["id"]
            db.q("INSERT INTO agent_runs (job_id, task_id, step, agent, data) VALUES (%s, %s, %s, 'opencode', %s)",
                 self.job, t, step, json.dumps({"events": eventos(n)}))

    def test_em_ordem_com_saida_e_sem_o_plano(self):
        texto = self.pl.montar(self.job)
        linhas = [l for l in texto.splitlines() if l.startswith("[")]
        self.assertEqual(linhas[0], "[code] agente: mensagem 0")
        self.assertEqual(linhas[-1], '[fix-1] Bash {"command": "make 1"}')
        self.assertIn("    → erro: saída 1", texto)
        self.assertNotIn("[plan]", texto)
        self.assertNotIn("não entra", texto)

    def test_orcamento_corta_os_mais_velhos(self):
        with mock.patch.object(self.pl, "ORCAMENTO", 120):
            texto = self.pl.montar(self.job)
        self.assertIn("[fix-1] Bash", texto)
        self.assertNotIn("[code]", texto)
        self.assertIn("ficaram de fora do orçamento", texto)

    def test_so_com_o_mecanismo_ligado(self):
        from app import graph
        from app import grafo_gates
        job = {"id": self.job, "repo": "r"}
        with mock.patch.object(graph.mecanismos, "do_job", return_value={"passagem_literal": False}):
            self.assertEqual(grafo_gates.literal(job), "")
        with mock.patch.object(graph.mecanismos, "do_job", return_value={"passagem_literal": True}):
            self.assertIn("[fix-1]", grafo_gates.literal(job))


if __name__ == "__main__":
    unittest.main()
