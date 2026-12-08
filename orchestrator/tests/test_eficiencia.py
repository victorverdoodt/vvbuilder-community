"""O efeito por passo (eficiencia.py): o gasto de cada passo e quanto dele mudou o rumo do job.

    cd orchestrator && python3 -m unittest tests.test_eficiencia
"""

import os
import unittest

from app import eficiencia

DB = os.environ.get("VVBUILDER_TEST_DB")


class Medir(unittest.TestCase):
    def test_efeito_de_cada_passo(self):
        gates = {1: {0: False, 1: True, 2: False}}
        rows = [{"job_id": 1, "step": "code", "tokens": 100, "usd": 0.1, "veredito": None},
                {"job_id": 1, "step": "fix-1", "tokens": 50, "usd": 0.05, "veredito": None},
                {"job_id": 1, "step": "fix-2", "tokens": 30, "usd": 0.03, "veredito": None},
                {"job_id": 1, "step": "critique", "tokens": 40, "usd": 0.04, "veredito": "aprovar"},
                {"job_id": 1, "step": "critique-1", "tokens": 10, "usd": 0.01, "veredito": "mudar"},
                {"job_id": 1, "step": "plan", "tokens": 70, "usd": 0.07, "veredito": None}]
        p = {x["passo"]: x for x in eficiencia.medir(rows, gates)}
        self.assertEqual(p["code"]["efeito"], 0.0)
        self.assertEqual(p["code"]["tokens_sem_efeito"], 100)
        self.assertEqual((p["fix"]["execucoes"], p["fix"]["efeito"], p["fix"]["tokens_sem_efeito"]), (2, 0.5, 30))
        self.assertEqual((p["critique"]["efeito"], p["critique"]["tokens_sem_efeito"]), (0.5, 40))
        self.assertIsNone(p["plan"]["efeito"])
        self.assertEqual(p["plan"]["tokens_sem_efeito"], 0)
        self.assertEqual(eficiencia.medir(rows, gates)[0]["passo"], "code")  # o maior gasto primeiro


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class Rota(unittest.TestCase):
    def test_le_do_banco(self):
        from app import db, observability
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
        db.script(observability.SCHEMA)
        j = db.one("""INSERT INTO jobs (title, issue, repo, agent, status, result) VALUES ('t', 'i', 'd/r', 'a', 'delivered',
                      '{"gate_history": [{"iteration": 0, "ok": true}]}') RETURNING id""")["id"]
        t = db.one("INSERT INTO tasks (job_id, key, step, payload, status, result) VALUES (%s, 'critique', 'critique', '{}', 'done', "
                   "'{\"veredito\": \"aprovar\"}') RETURNING id", j)["id"]
        db.q("""INSERT INTO agent_runs (job_id, task_id, step, agent, started_at, input_tokens, output_tokens, cache_read_tokens, cost_usd)
                VALUES (%s, NULL, 'code', 'a', now(), 10, 5, 100, 0.1), (%s, %s, 'critique', 'a', now(), 20, 5, 0, 0.02)""", j, j, t)
        out = eficiencia.efeito_por_passo(7)
        self.assertEqual(out["tokens"], 140)
        self.assertEqual(out["tokens_sem_efeito"], 25)  # a revisão que aprovou
        self.assertEqual({p["passo"]: p["efeito"] for p in out["passos"]}, {"code": 1.0, "critique": 0.0})


if __name__ == "__main__":
    unittest.main()
