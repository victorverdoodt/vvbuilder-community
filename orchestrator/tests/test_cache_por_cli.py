"""O cache de prompt por CLI, passo e retomada (metrics.performance["cache"]) e a retomada guardada na execução
(observability.record_run). Com VVBUILDER_TEST_DB:

    VVBUILDER_TEST_DB=postgresql://vvbuilder:vvbuilder@localhost:5432/vvbuilder python -m unittest tests.test_cache_por_cli
"""

from __future__ import annotations

import os
import unittest

from app import db, metrics, observability

DB = os.environ.get("VVBUILDER_TEST_DB")


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class CachePorCli(unittest.TestCase):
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
        db.script(observability.SCHEMA)
        db.script(metrics.SCHEMA)

    def execucao(self, job: int, key: str, agente: str, entrada: int, lido: int, resumed: str | None = None) -> None:
        task = db.one("INSERT INTO tasks (job_id, key, step, payload) VALUES (%s, %s, %s, '{}') RETURNING id", job, key, key)["id"]
        observability.record_run(task, {"agent": agente, "usage": {"input": entrada, "cache_read": lido, "cache_creation": 0, "output": 10},
                                        **({"resumed": resumed} if resumed else {})})

    def test_por_cli_passo_e_retomada(self):
        job = db.one("INSERT INTO jobs (title, issue, repo, agent) VALUES ('t', 'i', 'r', 'opencode') RETURNING id")["id"]
        self.execucao(job, "code", "opencode", 100, 0)
        self.execucao(job, "fix", "opencode", 20, 80, resumed="s1")
        self.execucao(job, "fix-2", "claude", 50, 50)
        linhas = {(r["agent"], r["step"], r["retomada"]): r for r in metrics.performance(7)["cache"]}
        self.assertEqual(linhas[("opencode", "fix", True)]["cache_rate"], 0.8)
        self.assertEqual(linhas[("opencode", "code", False)]["cache_rate"], 0.0)
        self.assertEqual(linhas[("claude", "fix", False)]["prompt_tokens_avg"], 100)


if __name__ == "__main__":
    unittest.main()
