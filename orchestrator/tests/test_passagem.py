"""A passagem entre etapas: o que vai no pedido do Fixer e do Revisor (graph.passagem_text) e a medida com e sem ela
(passagem.comparar), que calcula dos eventos guardados a das execuções de antes. Contra Postgres (VVBUILDER_TEST_DB):

    cd orchestrator && python3 -m unittest discover tests
"""

import json
import os
import unittest

DB = os.environ.get("VVBUILDER_TEST_DB")
if DB:
    os.environ["DATABASE_URL"] = DB

from app import db, graph, passagem  # noqa: E402


def uso(nome, entrada, t):
    return {"kind": "tool_use", "id": str(t), "name": nome, "input": json.dumps(entrada), "t": t}


class Texto(unittest.TestCase):
    def test_as_ultimas_tres_da_mais_antiga_a_mais_nova(self):
        st = {"passagens": ["### Coder", "### Fixer 1", "### Fixer 2", "### Fixer 3"]}
        texto = graph.passagem_text(st)
        self.assertNotIn("### Coder", texto)
        self.assertLess(texto.index("Fixer 1"), texto.index("Fixer 3"))
        self.assertEqual(graph.passagem_text({}), "")

    def test_redirecionar_para_log_nao_e_editar(self):
        ev = [uso("bash", {"command": "make -j4 > build.log 2>&1"}, 5), uso("bash", {"command": "rg -n foo src"}, 6),
              uso("bash", {"command": "./run.sh > /tmp/saida.txt"}, 7), uso("read", {"filePath": "src/a.c"}, 8),
              uso("edit", {"filePath": "src/a.c"}, 40)]
        self.assertEqual(passagem.medir(ev, 0.0), {"ate_primeira_edicao_s": 40.0, "leituras": 2, "chamadas": 5})
        self.assertEqual(passagem.classe(uso("bash", {"command": "python3 gen.py > src/tabela.c"}, 1)), "edicao")

    def test_medida_dos_eventos(self):
        ev = [uso("Bash", {"command": "sed -n 1,80p src/a.c"}, 10), uso("Bash", {"command": "echo x > src/a.c"}, 25)]
        self.assertEqual(passagem.medir(ev, 0.0), {"ate_primeira_edicao_s": 25.0, "leituras": 1, "chamadas": 2})


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class Comparar(unittest.TestCase):
    def setUp(self):
        if db.DATABASE_URL != DB or db.pool.closed:
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool
            db.DATABASE_URL = DB
            db.pool = ConnectionPool(DB, min_size=1, max_size=5, open=False,
                                     kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row})
        if db.pool.closed:
            db.pool.open(wait=True)
        with db.pool.connection() as c:
            c.execute("DROP SCHEMA public CASCADE")
            c.execute("CREATE SCHEMA public")
        db.init()
        from app import observability
        observability.init()

    def test_com_e_sem_a_passagem(self):
        j = db.one("INSERT INTO jobs (title, issue, repo, agent) VALUES ('t', 'i', 'd/r', 'opencode') RETURNING id")["id"]
        antes = {"events": [uso("Read", {}, 1000.0), uso("Read", {}, 1001.0), uso("Read", {}, 1002.0), uso("Edit", {}, 1300.0)]}
        depois = {"passagem": {"ate_primeira_edicao_s": 40.0, "leituras": 1, "chamadas": 3, "com_passagem": True}}
        for step, data in (("fix", antes), ("fix", depois), ("critique", depois)):
            db.q("INSERT INTO agent_runs (job_id, step, agent, started_at, data) VALUES (%s, %s, 'opencode', to_timestamp(1000), %s)",
                 j, step, db.j(data))
        db.q("UPDATE agent_runs SET started_at = now() - interval '1 hour' + (started_at - to_timestamp(1000))")
        r = passagem.comparar(14, "d/r")["passos"]
        self.assertEqual((r["fix"]["com"]["execucoes"], r["fix"]["com"]["ate_primeira_edicao_s"], r["fix"]["com"]["leituras"]), (1, 40.0, 1))
        self.assertEqual((r["fix"]["sem"]["execucoes"], r["fix"]["sem"]["leituras"], r["fix"]["sem"]["leituras_p90"]), (1, 3, 3))
        self.assertIn("duracao_p90_s", r["fix"]["sem"])
        runs = passagem.execucoes(j)
        self.assertEqual([c["classe"] for c in runs[0]["chamadas"]], ["leitura", "leitura", "leitura", "edicao"])
        self.assertEqual(passagem.comparar(14, "outro/repo")["passos"], {})


if __name__ == "__main__":
    unittest.main()
