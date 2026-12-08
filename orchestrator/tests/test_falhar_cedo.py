"""Falhar cedo em sombra (falhar_cedo.py): o fim puro e, com VVBUILDER_TEST_DB, a nota que chega com os gates rodando:

    cd orchestrator && python3 -m unittest tests.test_falhar_cedo
"""

import os
import unittest

from app import decisoes, falhar_cedo

DB = os.environ.get("VVBUILDER_TEST_DB")


def hist(*rodadas):
    return {"result": {"gate_history": [{"iteration": i, "ok": ok, "gates": g} for i, ok, g in rodadas]}}


D = {"contexto": {"rodada": 1, "falharam_antes": ["smoke"]}}


class Resultado(unittest.TestCase):
    def test_mesma_falha_cortar_acertava(self):
        job = {"status": "running", **hist((0, False, {"smoke": False}), (1, False, {"smoke": False}))}
        r, rec = falhar_cedo.resultado(D, job, 420.4)
        self.assertEqual((r["mesma_falha"], r["poupados_s"], rec), (True, 420, 1.0))

    def test_passou_cortar_errava(self):
        job = {"status": "running", **hist((0, False, {"smoke": False}), (1, True, {"smoke": True}))}
        self.assertEqual(falhar_cedo.resultado(D, job, 10)[1], 0.0)

    def test_outra_falha_meio(self):
        job = {"status": "running", **hist((0, False, {"smoke": False}), (1, False, {"smoke": True, "tests": False}))}
        self.assertEqual(falhar_cedo.resultado(D, job, 10)[1], 0.5)

    def test_rodada_ainda_rodando_espera(self):
        self.assertIsNone(falhar_cedo.resultado(D, {"status": "running", **hist((0, False, {"smoke": False}))}, None))


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class NoBanco(unittest.TestCase):
    def setUp(self):
        from app import db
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
        db.script(decisoes.SCHEMA)
        from app import notas_gerente
        notas_gerente.init()
        self.db, self.notas = db, notas_gerente

    def job(self, historia):
        return self.db.one("INSERT INTO jobs (title, issue, repo, agent, status, ticket, result) VALUES ('t', 'i', 'dw3', 'a', 'running', %s, %s) RETURNING id",
                           self.db.j({"kind": "projeto", "projeto": 5}), self.db.j(historia["result"]))["id"]

    def test_nota_com_gates_rodando_grava_e_fecha(self):
        jid = self.job(hist((0, False, {"smoke": False})))
        self.db.q("INSERT INTO tasks (job_id, key, step, payload, status, claimed_at) VALUES (%s, 'gates-1', 'gates', '{}', 'running', now())", jid)
        self.notas.adicionar(jid, "a troca do B está na tela A", "victor")
        d = self.db.one("SELECT * FROM decisoes WHERE ponto = 'falhar_cedo'")
        self.assertEqual((d["escolha"], d["escolha_modelo"], d["projeto"], d["contexto"]["falharam_antes"]), ("esperar", "cortar", 5, ["smoke"]))
        self.db.q("UPDATE tasks SET status = 'done', finished_at = now() + interval '5 minutes' WHERE job_id = %s", jid)
        self.db.q("UPDATE jobs SET result = %s WHERE id = %s", self.db.j(hist((0, False, {"smoke": False}), (1, False, {"smoke": False}))["result"]), jid)
        decisoes.fechar_abertas()
        d = self.db.one("SELECT * FROM decisoes WHERE id = %s", d["id"])
        self.assertEqual((d["status"], d["recompensa"], d["resultado"]["mesma_falha"]), ("fechada", 1.0, True))
        self.assertGreater(d["resultado"]["poupados_s"], 250)

    def test_sem_falha_antes_nao_grava(self):
        jid = self.job(hist((0, True, {"smoke": True})))
        self.db.q("INSERT INTO tasks (job_id, key, step, payload, status, claimed_at) VALUES (%s, 'gates-1', 'gates', '{}', 'running', now())", jid)
        self.notas.adicionar(jid, "nada", "victor")
        self.assertIsNone(self.db.one("SELECT 1 FROM decisoes WHERE ponto = 'falhar_cedo'"))


if __name__ == "__main__":
    unittest.main()
