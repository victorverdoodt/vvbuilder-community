"""Nota do gerente (notas_gerente.py): POST /api/jobs/{id}/nota grava com o autor e registra no job, vale para os outros
jobs do mesmo item de projeto e chega ao passo que já roda pela resposta do ping do log. Contra Postgres
(VVBUILDER_TEST_DB):

    cd orchestrator && python3 -m unittest discover tests
"""

import os
import unittest

DB = os.environ.get("VVBUILDER_TEST_DB")
if DB:
    os.environ["DATABASE_URL"] = DB

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import api_worker, db, notas_gerente  # noqa: E402


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class NotaDoGerente(unittest.TestCase):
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
        from app import leases
        db.script(leases.SCHEMA)
        notas_gerente.init()
        app = FastAPI()
        app.include_router(notas_gerente.router)
        self.c = TestClient(app)

    def job(self, item=None, projeto=9):
        ticket = {"kind": "projeto", "projeto": projeto, "item": item} if item else {}
        return db.one("INSERT INTO jobs (title, issue, repo, agent, ticket) VALUES ('t', 'i', 'd/r', 'simulado', %s) RETURNING id",
                      db.j(ticket))["id"]

    def test_nota_com_autor_e_evento(self):
        jid = self.job()
        r = self.c.post(f"/api/jobs/{jid}/nota", json={"texto": "  O time está no save da cena 3.  ", "by": "victor"})
        self.assertEqual(r.status_code, 200)
        notas = self.c.get(f"/api/jobs/{jid}/notas").json()
        self.assertEqual([(n["autor"], n["texto"]) for n in notas], [("victor", "O time está no save da cena 3.")])
        ev = db.q("SELECT text FROM job_events WHERE job_id = %s", jid)
        n = notas[0]["id"]
        self.assertIn(f"Nota do gerente nº {n} (victor), só para o job #{jid}: O time está no save da cena 3.", [e["text"] for e in ev])

    def test_evento_diz_a_quem_a_nota_vale(self):
        # O feed ao vivo mistura os jobs: o evento diz o job e o item, para não parecer que a nota foi a todos.
        jid = self.job("26", projeto=7)
        nota = notas_gerente.adicionar(jid, "não reverta a main", "victor")
        ev = db.one("SELECT text FROM job_events WHERE job_id = %s ORDER BY id DESC LIMIT 1", jid)["text"]
        self.assertEqual(ev, f"Nota do gerente nº {nota['id']} (victor), só para o job #{jid} e os outros jobs do item 26 do projeto 7: "
                             "não reverta a main")

    def test_validacao(self):
        jid = self.job()
        self.assertEqual(self.c.post(f"/api/jobs/{jid}/nota", json={"texto": "   "}).status_code, 400)
        self.assertEqual(self.c.post(f"/api/jobs/{jid}/nota", json={"texto": ""}).status_code, 422)
        self.assertEqual(self.c.post("/api/jobs/999/nota", json={"texto": "x"}).status_code, 404)

    def test_segurar_e_liberar(self):
        jid = self.job("4")
        r = self.c.post(f"/api/jobs/{jid}/segurar", json={"by": "victor"})
        self.assertEqual((r.status_code, r.json()["segurado"]), (200, True))
        self.assertTrue(db.one("SELECT require_approval FROM jobs WHERE id = %s", jid)["require_approval"])
        self.c.post(f"/api/jobs/{jid}/segurar", json={"segurar": False})
        self.assertFalse(db.one("SELECT require_approval FROM jobs WHERE id = %s", jid)["require_approval"])
        ev = [e["text"] for e in db.q("SELECT text FROM job_events WHERE job_id = %s ORDER BY id", jid)]
        self.assertTrue(ev[0].startswith("victor segurou o job"))
        self.assertEqual(self.c.post("/api/jobs/999/segurar", json={}).status_code, 404)

    def test_vale_para_as_tentativas_do_mesmo_item(self):
        antigo, novo, outro_item, comum = self.job("4"), self.job("4"), self.job("5"), self.job()
        notas_gerente.adicionar(antigo, "use o state cena3", "victor")
        notas_gerente.adicionar(comum, "nada a ver", "victor")
        self.assertEqual([n["texto"] for n in notas_gerente.do_job(novo)], ["use o state cena3"])
        self.assertEqual(notas_gerente.do_job(outro_item), [])
        self.assertEqual([n["texto"] for n in notas_gerente.do_job(comum)], ["nada a ver"])

    def test_ping_do_passo_rodando_traz_as_notas(self):
        jid = self.job("4")
        t = db.one("""INSERT INTO tasks (job_id, key, step, payload, status, worker) VALUES (%s, 'code', 'code', '{}', 'running', 'w')
                      RETURNING id""", jid)
        self.assertEqual(api_worker.task_events(t["id"], api_worker.Lines(lines=[]), "w")["notas_gerente"], [])
        notas_gerente.adicionar(jid, "o time está na cena 3", "victor")
        res = api_worker.task_events(t["id"], api_worker.Lines(lines=[]), "w")
        self.assertEqual([n["texto"] for n in res["notas_gerente"]], ["o time está na cena 3"])


if __name__ == "__main__":
    unittest.main()
