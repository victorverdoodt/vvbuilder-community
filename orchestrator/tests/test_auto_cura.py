"""A auto-cura do item parado por tempo ou pela máquina (esteira nova auto_cura, seção 3.3 do artigo do DW3: 37
mensagens do dono para retomar depois de o Docker, o disco ou a sessão voltarem). Sem banco, a regra; com
VVBUILDER_TEST_DB, o worker saudável:

    cd orchestrator && python3 -m unittest tests.test_auto_cura
"""

import os
import time
import unittest
from unittest import mock

from app import projetos

DB = os.environ.get("VVBUILDER_TEST_DB")


def item(**extra):
    return {"id": "62", "titulo": "t", "status": "parado", "parado_por": "tempo", "parado_em": time.time() - 3600,
            "tentativas": [{"job_id": 9, "status": "tempo", "erro": "saiu com -9"}], **extra}


class Regra(unittest.TestCase):
    def curar(self, p, ligada=True, worker="pc"):
        with mock.patch.object(projetos.esteira_nova, "ligadas", return_value={"auto_cura"} if ligada else set()), \
             mock.patch.object(projetos, "worker_saudavel", return_value=worker), \
             mock.patch.object(projetos, "_salvar") as salvar, mock.patch.object(projetos.db, "log") as log:
            projetos._curar_parados_por_tempo(p)
            return salvar, log

    def test_volta_para_a_fila_com_o_checkpoint(self):
        p = {"id": 1, "itens": [item()]}
        salvar, log = self.curar(p)
        i = p["itens"][0]
        self.assertEqual((i["status"], i["auto_curas"], i["herdar"]), ("pendente", 1, 9))
        self.assertNotIn("parado_por", i)
        self.assertEqual(i["tentativas"][0]["status"], "tempo_retomado")
        salvar.assert_called_once()
        self.assertIn("auto-cura", log.call_args.args[1])

    def test_limites(self):
        casos = {"desligada": ({}, False, "pc"), "sem worker": ({}, True, None), "cedo": ({"parado_em": time.time()}, True, "pc"),
                 "esgotou": ({"auto_curas": projetos.AUTO_CURA_MAX}, True, "pc"),
                 "cota": ({"tentativas": [{"job_id": 9, "status": "tempo", "erro": "x"}]}, True, "pc")}
        for nome, (extra, ligada, worker) in casos.items():
            with self.subTest(nome), mock.patch.object(projetos.cotas, "do_erro", return_value=("claude", 1) if nome == "cota" else None):
                p = {"id": 1, "itens": [item(**extra)]}
                salvar, _ = self.curar(p, ligada, worker)
                self.assertEqual(p["itens"][0]["status"], "parado")
                salvar.assert_not_called()

    def test_o_projeto_espera_o_curavel(self):
        p = {"id": 1, "itens": [item()]}
        with mock.patch.object(projetos.esteira_nova, "ligadas", return_value={"auto_cura"}):
            self.assertTrue(projetos.curavel(p, p["itens"][0]))
            self.assertFalse(projetos.curavel(p, {**p["itens"][0], "auto_curas": projetos.AUTO_CURA_MAX}))
        with mock.patch.object(projetos.esteira_nova, "ligadas", return_value=set()):
            self.assertFalse(projetos.curavel(p, p["itens"][0]))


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
        self.db = db

    def worker(self, nome, idade_s, info):
        self.db.q("INSERT INTO workers (name, last_seen, info) VALUES (%s, now() - make_interval(secs => %s), %s)",
                  nome, idade_s, self.db.j(info))

    def test_worker_saudavel(self):
        self.assertIsNone(projetos.worker_saudavel())
        self.worker("velho", 600, {})
        self.worker("cheio", 5, {"carga": {"disco": {"pouco": True}}})
        self.assertIsNone(projetos.worker_saudavel())
        self.worker("pc", 5, {"boot": "b1", "carga": {"disco": {"pouco": False}}})
        self.assertEqual(projetos.worker_saudavel(), "pc")
        self.db.q("INSERT INTO drenagem (name, boot, autor) VALUES ('pc', 'b1', 't')")
        self.assertIsNone(projetos.worker_saudavel())


if __name__ == "__main__":
    unittest.main()
