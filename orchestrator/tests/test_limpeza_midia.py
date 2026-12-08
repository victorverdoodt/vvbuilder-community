"""A limpeza da mídia de um projeto (limpeza_midia.py, POST /api/projetos/{id}/limpar-midia): por padrão só conta; com
simular=false e quem pediu, apaga só os artefatos "midia" dos jobs do repositório do projeto. Contra Postgres:

    VVBUILDER_TEST_DB=postgresql://vvbuilder:vvbuilder@localhost:5432/vvbuilder python -m unittest tests.test_limpeza_midia
"""

from __future__ import annotations

import os
import unittest

DB = os.environ.get("VVBUILDER_TEST_DB")
if DB:
    os.environ["DATABASE_URL"] = DB

from fastapi import HTTPException  # noqa: E402

from app import db, limpeza_midia as lm  # noqa: E402

GIF = "data:image/gif;base64,R0lGODlhAQABAAAAACw="
PNG = "data:image/png;base64,iVBORw0KGgo="


class Rota(unittest.TestCase):
    def test_a_rota_esta_no_app(self):
        from app import main
        self.assertIn("/api/projetos/{projeto_id}/limpar-midia", main.app.openapi()["paths"])


@unittest.skipUnless(DB, "sem VVBUILDER_TEST_DB")
class Limpeza(unittest.TestCase):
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
        from app import projetos
        projetos.init(lambda job_id: None)
        self.p = db.one("INSERT INTO projetos (repo, objetivo, agent, teto_usd) VALUES ('d/dw3', 'o', 'simulado', 10) RETURNING id")["id"]
        self.j1 = self.job("d/dw3")
        self.j2 = self.job("d/dw3")
        self.outro = self.job("d/outro")
        for j, nome, kind, content in [(self.j1, "a.gif", "midia", GIF), (self.j1, "b.png", "midia", PNG),
                                       (self.j2, "c.gif", "midia", GIF), (self.j1, "diff", "diff", "+x"),
                                       (self.outro, "d.gif", "midia", GIF)]:
            db.q("INSERT INTO artifacts (job_id, name, kind, content) VALUES (%s, %s, %s, %s)", j, nome, kind, content)

    def job(self, repo: str) -> int:
        return db.one("INSERT INTO jobs (title, issue, repo, agent, ticket) VALUES ('t', 'i', %s, 'simulado', '{}') RETURNING id",
                      repo)["id"]

    def kinds(self, job_id: int) -> list[str]:
        return sorted(r["kind"] for r in db.q("SELECT kind FROM artifacts WHERE job_id = %s", job_id))

    def test_simular_so_conta(self):
        r = lm.limpar(self.p, lm.LimparInput())
        self.assertTrue(r["simulado"])
        self.assertEqual((r["artefatos"], r["jobs"]), (3, 2))
        self.assertEqual(r["por_tipo"]["image/gif"]["n"], 2)
        self.assertEqual(r["por_tipo"]["image/png"]["n"], 1)
        self.assertEqual(self.kinds(self.j1), ["diff", "midia", "midia"])

    def test_apagar_tira_so_a_midia_do_repositorio_do_projeto(self):
        r = lm.limpar(self.p, lm.LimparInput(simular=False, by="gerente"))
        self.assertEqual((r["apagados"], r["simulado"]), (3, False))
        self.assertEqual(self.kinds(self.j1), ["diff"])
        self.assertEqual(self.kinds(self.j2), [])
        self.assertEqual(self.kinds(self.outro), ["midia"])  # outro repositório fica
        ev = db.q("SELECT text FROM job_events WHERE job_id = %s", self.j1)
        self.assertTrue(any("mídia do projeto apagada do banco por gerente" in e["text"] for e in ev))

    def test_apagar_sem_quem_pediu_recusa(self):
        with self.assertRaises(HTTPException) as e:
            lm.limpar(self.p, lm.LimparInput(simular=False))
        self.assertEqual(e.exception.status_code, 400)
        self.assertEqual(self.kinds(self.j2), ["midia"])

    def test_projeto_desconhecido(self):
        with self.assertRaises(HTTPException) as e:
            lm.limpar(999, lm.LimparInput())
        self.assertEqual(e.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()
