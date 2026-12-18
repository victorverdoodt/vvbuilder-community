"""A esteira em arquivo com um repositório da pasta do VVPost (repo_vvpost.py, sem GitHub): o arquivo exportado o traz
só com a etapa desenvolver, e aplicar grava as regras dele (as ferramentas do relay) sem mexer no projeto nem na branch
do workspace. Victor (18/12) colou só o "- desenvolver:" do dashzappts, que não tinha lugar no arquivo. Contra Postgres:

    cd orchestrator && VVBUILDER_TEST_DB=postgresql://... python3 -m unittest tests.test_esteira_pasta_vvpost
"""

import os
import unittest

DB = os.environ.get("VVBUILDER_TEST_DB")
if DB:
    os.environ["DATABASE_URL"] = DB

import yaml  # noqa: E402
from fastapi import HTTPException  # noqa: E402

from app import db, esteira, repo_vvpost  # noqa: E402

FERRAMENTAS = {"code": {"permitir": ["relay:*", "plugin:vvpost-ferramenta-blender/*"], "bloquear": ["relay:rodar"]}}
ARQUIVO = """versao: 1
repositorios:
  - repo: dashzappts
    etapas:
      - desenvolver:
          ferramentas:
            code: {permitir: ["relay:*", "plugin:vvpost-ferramenta-blender/*"], bloquear: ["relay:rodar"]}
"""


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class EsteiraDaPasta(unittest.TestCase):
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
        esteira.init()
        repo_vvpost.init()
        db.q("""INSERT INTO repos (name, kind, default_branch, vvpost_project) VALUES ('dashzappts', 'vvpost', 'trabalho', 'dashzappts')""")

    def tearDown(self):
        db.pool.close()

    def repo(self):
        return db.one("SELECT * FROM repos WHERE name = 'dashzappts'")

    def test_aplicar_grava_as_ferramentas_sem_mexer_no_workspace(self):
        simulado = esteira.aplicar(ARQUIVO, simular=True)
        self.assertEqual([m["repo"] for m in simulado["mudancas"]], ["dashzappts"])
        self.assertEqual(list(simulado["mudancas"][0]["campos"]), ["esteira"])
        antes = self.repo()
        self.assertIsNone(antes["esteira"])
        esteira.aplicar(ARQUIVO)
        row = self.repo()
        self.assertEqual(row["esteira"], {"regras": {"ferramentas": FERRAMENTAS}})
        self.assertEqual({k: v for k, v in row.items() if k not in ("esteira", "updated_at")},
                         {k: v for k, v in antes.items() if k not in ("esteira", "updated_at")})
        self.assertEqual(esteira.regras("dashzappts")["ferramentas"], FERRAMENTAS)
        self.assertEqual(db.q("SELECT * FROM ticket_sources"), [])
        # Aplicar de novo o que o arquivo exportado traz não muda nada.
        texto = esteira.exportar(None)["yaml"]
        self.assertIn("- repo: dashzappts", texto)
        self.assertEqual(yaml.safe_load(texto)["repositorios"][0]["etapas"][0]["desenvolver"]["ferramentas"], FERRAMENTAS)
        self.assertEqual(esteira.aplicar(texto, simular=True)["mudancas"], [])

    def test_nome_que_nao_existe_ou_que_e_do_github(self):
        with self.assertRaises(HTTPException) as e:
            esteira.aplicar(ARQUIVO.replace("dashzappts", "outro"))
        self.assertIn("Não há repositório outro da pasta do VVPost", e.exception.detail)
        db.q("INSERT INTO repos (name, kind, full_name) VALUES ('api', 'github', 'acme/api')")
        with self.assertRaises(HTTPException) as e:
            esteira.aplicar(ARQUIVO.replace("dashzappts", "api"))
        self.assertIn("vai como dono/nome", e.exception.detail)


if __name__ == "__main__":
    unittest.main()
