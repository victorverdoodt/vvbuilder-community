"""Conversas em paralelo (regra conversas_em_paralelo do painel): o claim não entrega mais turnos de conversa do que o
número, somando as máquinas, e o heartbeat leva o número às vagas da faixa conversa de cada worker. Os outros passos não
contam. Roda contra Postgres (VVBUILDER_TEST_DB):

    cd orchestrator && python3 -m unittest tests.test_conversas_em_paralelo
"""

import os
import unittest
from unittest import mock

from pydantic import ValidationError

DB = os.environ.get("VVBUILDER_TEST_DB")
if DB:
    os.environ["DATABASE_URL"] = DB

from app import api_cliente, api_worker, clients, db  # noqa: E402


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class ConversasEmParalelo(unittest.TestCase):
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
        from app import esteira, leases
        esteira.init()
        db.script(leases.SCHEMA)
        db.q("INSERT INTO repos (name, kind) VALUES ('demo', 'github')")
        for i in range(3):
            db.q("INSERT INTO workers (name, last_seen, info) VALUES (%s, now(), '{}')", f"w{i}")
        self.patches = [mock.patch.object(api_worker, "repo_for_worker", side_effect=lambda r: {"name": r, "kind": "github"}),
                        mock.patch.object(clients, "for_worker", return_value=None)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def job(self, step: str = "conversa") -> int:
        j = db.one("INSERT INTO jobs (title, issue, repo, agent, ticket) VALUES ('t', 'i', 'demo', 'simulado', '{}') RETURNING id")
        db.q("INSERT INTO tasks (job_id, key, step, payload) VALUES (%s, %s, %s, %s)", j["id"], step, step,
             db.j({"step": step, "job": {"id": j["id"], "repo": "demo"}}))
        return j["id"]

    def claim(self, nome: str, steps: list[str] | None = None) -> int | None:
        r = api_worker.claim(api_worker.Claim(name=nome, steps=steps, requeue=False), None)
        return r["job"]["id"] if isinstance(r, dict) else None

    def test_o_claim_respeita_o_numero_do_painel_somando_as_maquinas(self):
        api_cliente.put_settings(api_cliente.SettingsInput(conversas_em_paralelo=2))
        conversas = [self.job() for _ in range(3)]
        code = self.job("code")
        self.assertEqual(self.claim("w0", ["conversa"]), conversas[0])
        self.assertEqual(self.claim("w1", ["conversa"]), conversas[1])
        # Duas rodando: a terceira espera, em qualquer máquina, mas o passo de código não conta.
        self.assertIsNone(self.claim("w2", ["conversa"]))
        self.assertEqual(self.claim("w2"), code)
        db.q("UPDATE tasks SET status = 'done' WHERE job_id = %s", conversas[0])
        self.assertEqual(self.claim("w2", ["conversa"]), conversas[2])
        # Subir o número vale no próximo claim, sem reiniciar nada.
        api_cliente.put_settings(api_cliente.SettingsInput(conversas_em_paralelo=5))
        outra = self.job()
        self.assertEqual(self.claim("w0", ["conversa"]), outra)

    def test_o_heartbeat_leva_o_numero_e_o_padrao_e_tres(self):
        self.assertEqual(db.settings()["conversas_em_paralelo"], 3)
        self.assertEqual(api_worker.conversas_em_paralelo(), 3)
        api_cliente.put_settings(api_cliente.SettingsInput(conversas_em_paralelo=6))
        self.assertEqual(api_worker.conversas_em_paralelo(), 6)
        with self.assertRaises(ValidationError):
            api_cliente.SettingsInput(conversas_em_paralelo=0)
        with self.assertRaises(ValidationError):
            api_cliente.SettingsInput(conversas_em_paralelo=api_cliente.CONVERSAS_TETO + 1)


if __name__ == "__main__":
    unittest.main()
