"""A sombra da camada global na fila (fila_sombra.py): a escolha pura e, com VVBUILDER_TEST_DB, a decisão "fila"
gravada e fechada no claim:

    cd orchestrator && python3 -m unittest tests.test_fila_sombra
"""

import os
import unittest

from app import decisoes
from app import fila_sombra as fs

DB = os.environ.get("VVBUILDER_TEST_DB")


def c(id, cliente, step="code", espera_h=0.0, esforco_h=0.25, desb=0.0):
    return {"id": id, "cliente": cliente, "step": step, "espera_h": espera_h, "esforco_h": esforco_h, "desb": desb}


class Escolha(unittest.TestCase):
    def test_cliente_sem_nada_rodando_entra_pelo_piso(self):
        # Hoje sairia a task 1 (mais antiga, do cliente a, que já tem 5 rodando); a fórmula dá a vaga ao b.
        r = fs.escolher([c(1, "a", espera_h=2), c(2, "b")], {"a": 5})
        self.assertEqual(r["id"], 2)

    def test_mesmo_cliente_o_mais_perto_da_entrega(self):
        r = fs.escolher([c(1, "a"), c(2, "a", step="critique")], {})
        self.assertEqual(r["id"], 2)

    def test_desbloqueio_pesa(self):
        r = fs.escolher([c(1, "a", espera_h=1), c(2, "a", desb=3.0)], {})
        self.assertEqual(r["id"], 2)

    def test_vencido_vence(self):
        r = fs.escolher([c(1, "a", step="critique"), c(2, "a", espera_h=25)], {})
        self.assertEqual(r["id"], 2)

    def test_desbloqueios_do_dag(self):
        d = fs.desbloqueios([{"id": "1"}, {"id": "2", "depende_de": ["1"]}, {"id": "3", "depende_de": ["2"]}])
        self.assertEqual(d["1"], 1 + 0.5)
        self.assertEqual(d["3"], 0.0)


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
        fs._esforco_cache = (0.0, {})
        self.db = db

    def job(self, repo):
        return self.db.one("INSERT INTO jobs (title, issue, repo, agent, status, ticket) VALUES ('t', 'i', %s, 'a', 'running', '{}') RETURNING id",
                           repo)["id"]

    def task(self, jid, key, status="queued", step="code"):
        return self.db.one("INSERT INTO tasks (job_id, key, step, payload, status) VALUES (%s, %s, %s, '{}', %s) RETURNING id",
                           jid, key, step, status)["id"]

    def test_claim_grava_a_fila_e_fecha(self):
        a, b = self.job("ra"), self.job("rb")
        for n in range(3):
            self.task(a, f"run-{n}", "running")
        escolhida = self.task(a, "code")
        self.task(b, "code")
        self.db.q("UPDATE tasks SET status = 'running' WHERE id = %s", escolhida)
        did = fs.registrar({"id": escolhida, "job_id": a, "key": "code", "step": "code"}, None)
        d = self.db.one("SELECT * FROM decisoes WHERE id = %s", did)
        self.assertEqual((d["ponto"], d["escolha_regra"], d["status"]), ("fila", str(escolhida), "fechada"))
        self.assertNotEqual(d["escolha_modelo"], str(escolhida))  # o cliente rb não tinha nada rodando
        self.assertFalse(d["resultado"]["concorda"])
        self.assertEqual(d["contexto"]["clientes"], 2)

    def test_sem_concorrente_nao_grava(self):
        a = self.job("ra")
        t = self.task(a, "code", "running")
        self.assertIsNone(fs.registrar({"id": t, "job_id": a, "key": "code", "step": "code"}, None))


if __name__ == "__main__":
    unittest.main()
