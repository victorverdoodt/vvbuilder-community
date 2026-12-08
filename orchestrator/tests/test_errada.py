"""A entrega errada (errada.py): o revert, a issue reaberta e o gerente marcam o job entregue, e quem aprende passa a
ver 0 nele. Sem banco, o resultado; com VVBUILDER_TEST_DB, as marcas e os webhooks.

    cd orchestrator && python3 -m unittest tests.test_errada
"""

import os
import unittest
from unittest import mock

from app import condutancia as cd

DB = os.environ.get("VVBUILDER_TEST_DB")


class Resultado(unittest.TestCase):
    def test_a_errada_vale_zero_e_o_resto_como_antes(self):
        self.assertEqual(cd.resultado(True, "delivered", 0, 0), 1.0)
        self.assertEqual(cd.resultado(True, "delivered", 2, 0), 0.5)
        self.assertEqual(cd.resultado(True, "delivered", 0, 0, True), 0.0)
        self.assertEqual(cd.resultado(False, "gates_failed", 3, 0), 0.0)
        self.assertIsNone(cd.resultado(False, "cancelled", 0, 0, True))


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class Marcas(unittest.TestCase):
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
        from extensao import vvcloud
        if pipeline := vvcloud("pipeline"):
            db.script(pipeline.SCHEMA)
        self.db = db
        self.con = db.one("INSERT INTO connections (kind, name) VALUES ('github', 'gh') RETURNING id")["id"]
        db.q("""INSERT INTO repos (name, kind, connection_id, full_name, default_branch)
                VALUES ('d/r', 'github', %s, 'd/r', 'main')""", self.con)

    def job(self, titulo="Corrigir o login", pr=7, issue=None, entregue=True):
        res = {"delivery": {"pr_number": pr}} if entregue else {}
        ticket = {"kind": "github_issues", "external_id": f"#{issue}"} if issue else {}
        return self.db.one("""INSERT INTO jobs (title, issue, repo, agent, status, result, ticket)
                              VALUES (%s, 'i', 'd/r', 'a', %s, %s, %s) RETURNING id""",
                           titulo, "delivered" if entregue else "gates_failed", self.db.j(res), self.db.j(ticket))["id"]

    def errada(self, jid):
        return (self.db.one("SELECT result FROM jobs WHERE id = %s", jid)["result"] or {}).get("errada")

    def test_o_revert_do_pr_marca_so_o_job_dele(self):
        from app import hooks
        a, b = self.job(pr=7), self.job(titulo="Outra coisa", pr=8)
        out = hooks.handle(self.con, "push", {"ref": "refs/heads/main", "repository": {"full_name": "d/r"},
                                              "commits": [{"message": 'Revert "Corrigir o login" (#9)\n\nReverts d/r#7'}]})
        self.assertEqual(out["errada"], [a])
        self.assertEqual(self.errada(a)["por"], "revert")
        self.assertIsNone(self.errada(b))

    def test_o_revert_pelo_titulo_e_so_na_branch_padrao(self):
        from app import hooks
        a = self.job(pr=None)
        msg = [{"message": 'Revert "Corrigir o login"'}]
        hooks.handle(self.con, "push", {"ref": "refs/heads/outra", "repository": {"full_name": "d/r"}, "commits": msg})
        self.assertIsNone(self.errada(a))
        hooks.handle(self.con, "push", {"ref": "refs/heads/main", "repository": {"full_name": "d/r"}, "commits": msg})
        self.assertEqual(self.errada(a)["por"], "revert")

    def test_titulo_repetido_nao_marca_e_o_numero_do_squash_desempata(self):
        from app import errada
        a, b = self.job(pr=7), self.job(pr=8)  # duas tentativas do mesmo item: o mesmo título
        self.assertEqual(errada.revertidos(self.con, "d/r", [{"message": 'Revert "Corrigir o login"'}]), [])
        self.assertEqual(errada.revertidos(self.con, "d/r", [{"message": 'Revert "Corrigir o login (#8)"'}]), [b])
        self.assertIsNone(self.errada(a))

    def test_o_commit_revertido_acha_o_pr_pelo_github(self):
        from app import errada
        a, b = self.job(pr=7), self.job(pr=8)
        with mock.patch.object(errada, "_pr_do_commit", return_value=7) as gh:
            out = errada.revertidos(self.con, "d/r", [{"message": 'Revert "Corrigir o login"\n\nThis reverts commit abc1234.'}])
        gh.assert_called_once_with(self.con, "d/r", "abc1234")
        self.assertEqual(out, [a])
        self.assertIsNone(self.errada(b))

    def test_a_marca_nao_muda_a_epoca_do_job(self):
        from app import errada
        a = self.job()
        self.db.q("UPDATE jobs SET updated_at = now() - interval '10 days' WHERE id = %s", a)
        antes = self.db.one("SELECT updated_at FROM jobs WHERE id = %s", a)["updated_at"]
        errada.marcar(a, "gerente", "errado", "victor")
        errada.desmarcar(a)
        self.assertEqual(self.db.one("SELECT updated_at FROM jobs WHERE id = %s", a)["updated_at"], antes)

    def test_a_issue_reaberta_por_pessoa_marca_o_job_entregue(self):
        from app import hooks
        a, b = self.job(issue=12), self.job(issue=12, entregue=False)
        with mock.patch("app.tickets.take_issue", return_value=None):
            hooks.handle(self.con, "issues", {"action": "reopened", "repository": {"full_name": "d/r"},
                                              "sender": {"login": "vvbuilder[bot]"}, "issue": {"number": 12, "state": "open"}})
            self.assertIsNone(self.errada(a))  # o bot não conta
            hooks.handle(self.con, "issues", {"action": "reopened", "repository": {"full_name": "d/r"},
                                              "sender": {"login": "victor"}, "issue": {"number": 12, "state": "open"}})
        self.assertEqual(self.errada(a)["por"], "reaberta")
        self.assertIsNone(self.errada(b))  # não entregou: não há o que estar errado

    def test_o_gerente_marca_e_desmarca_e_a_primeira_marca_fica(self):
        from app import errada
        a = self.job()
        self.assertTrue(errada.marcar_api(a, errada.Marca(motivo="quebrou o cadastro", by="victor"))["marcou"])
        self.assertFalse(errada.marcar(a, "revert", "de novo", "github"))
        self.assertEqual(self.errada(a)["por"], "gerente")
        self.assertTrue(errada.desmarcar(a, by="victor")["tirou"])
        self.assertIsNone(self.errada(a))

    def test_a_condutancia_le_a_marca(self):
        from app import errada
        a = self.job()
        errada.marcar(a, "gerente", "errado", "victor")
        row = self.db.one("SELECT result ? 'delivery' AS delivered, result ? 'errada' AS errada, status FROM jobs WHERE id = %s", a)
        self.assertEqual(cd.resultado(bool(row["delivered"]), row["status"], 0, 0, bool(row["errada"])), 0.0)


if __name__ == "__main__":
    unittest.main()
