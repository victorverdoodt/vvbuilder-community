"""O pedido de reinício do worker pela API dos workers (recuperacao_worker.py): o vigia local lê e marca o pedido com a
credencial do próprio worker, porque o painel público fica atrás do login. Sem credencial, 401; a máquina pareada só lê
e marca o próprio pedido (403 no de outra). Com VVBUILDER_TEST_DB:

    cd orchestrator && python3 -m unittest tests.test_recuperacao_worker
"""

import os
import unittest
from unittest import mock

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import extensoes, main, recuperacao_worker as rw

DB = os.environ.get("VVBUILDER_TEST_DB")


class Rotas(unittest.TestCase):
    def test_sem_credencial_do_worker_e_401(self):
        cliente = TestClient(main.app)
        with mock.patch.object(extensoes, "TOKEN", "segredo"):
            self.assertEqual(cliente.get("/api/worker/recuperacao", params={"name": "pc"}).status_code, 401)
            self.assertEqual(cliente.get("/api/worker/recuperacao", params={"name": "pc"},
                                         headers={"Authorization": "Bearer outro"}).status_code, 401)
            self.assertEqual(cliente.post("/api/worker/recuperacao/feito", json={"name": "pc", "pedido": 1}).status_code, 401)

    def test_as_rotas_do_painel_ficam(self):
        caminhos = main.app.openapi()["paths"]
        for c in ("/api/worker/recuperacao", "/api/worker/recuperacao/feito", "/api/workers/{name}/recuperacao",
                  "/api/workers/{name}/recuperacao/feito"):
            self.assertIn(c, caminhos)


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
        db.script(rw.SCHEMA)
        for nome in ("pc", "outro"):
            db.q("INSERT INTO workers (name, last_seen, info) VALUES (%s, now() - interval '20 minutes', '{}')", nome)
        rw.pedir_reinicio()
        self.db = db

    def test_a_maquina_le_e_marca_so_o_proprio_pedido(self):
        r = rw.worker_consultar("pc", who="pc")
        self.assertEqual((r["worker"], r["pedido"], r["reiniciar"]), ("pc", 1, True))
        with self.assertRaises(HTTPException) as e:
            rw.worker_consultar("outro", who="pc")
        self.assertEqual(e.exception.status_code, 403)
        with self.assertRaises(HTTPException) as e:
            rw.worker_feito(rw.FeitoDoWorker(name="outro", pedido=1), who="pc")
        self.assertEqual(e.exception.status_code, 403)
        self.assertEqual(rw.consultar("outro")["feito"], 0)
        self.assertEqual(rw.worker_feito(rw.FeitoDoWorker(name="pc", pedido=1, por="vigia-worker em pc"), who="pc")["feito"], 1)
        self.assertFalse(rw.worker_consultar("pc", who="pc")["reiniciar"])

    def test_pelo_token_do_compose(self):
        cliente = TestClient(main.app)
        with mock.patch.object(extensoes, "TOKEN", "segredo"):
            r = cliente.get("/api/worker/recuperacao", params={"name": "pc"}, headers={"Authorization": "Bearer segredo"})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertTrue(r.json()["reiniciar"])
            r = cliente.post("/api/worker/recuperacao/feito", json={"name": "pc", "pedido": 1, "por": "vigia"},
                             headers={"Authorization": "Bearer segredo"})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(cliente.post("/api/worker/recuperacao/feito", json={"name": "pc", "pedido": 5},
                                          headers={"Authorization": "Bearer segredo"}).status_code, 409)

    def test_pedido_de_worker_desconhecido_e_404(self):
        with self.assertRaises(HTTPException) as e:
            rw.worker_consultar("nao-existe", who=None)
        self.assertEqual(e.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()
