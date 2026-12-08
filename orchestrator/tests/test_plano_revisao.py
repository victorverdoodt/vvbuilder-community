"""O Revisor do plano em sombra (grafo_plano_revisao.py): lê o veredito, só roda na esteira nova e nunca muda o plano.

    cd orchestrator && python3 -m unittest tests.test_plano_revisao
"""

import os
import unittest
from unittest import mock

from app import graph, grafo_plano_revisao as pr  # noqa: I001 - o graph primeiro


class Ler(unittest.TestCase):
    def test_o_ultimo_bloco_e_a_decisao_aberta_forca_refazer(self):
        t = ('texto\n```json\n{"veredito": "pronto"}\n```\nmais\n```json\n{"veredito": "pronto", "decisoes_abertas": '
             '["\\"avaliar se usa cache\\""], "simplificar": [], "resumo": "quase"}\n```')
        self.assertEqual(pr.ler(t), {"veredito": "refazer", "decisoes_abertas": ['"avaliar se usa cache"'],
                                     "arquivos_inexistentes": [], "simplificar": [], "resumo": "quase"})
        self.assertIsNone(pr.ler("sem json"))
        self.assertEqual(pr.ler('{"veredito": "pronto", "simplificar": ["x"]}')["veredito"], "pronto")


class Sombra(unittest.TestCase):
    def rodar(self, ligada, resposta):
        job = {"id": 1, "title": "t", "issue": "i"}
        with mock.patch.object(graph, "_ticket", return_value={"kind": "projeto"}), \
                mock.patch.object(pr.esteira_nova, "ligada", return_value=ligada), \
                mock.patch.object(graph, "dispatch", return_value={"plan": resposta}) as d, \
                mock.patch.object(pr.db, "merge_result") as m, mock.patch.object(pr.db, "event"):
            out = pr.sombra(job, "o plano")
        return out, d, m

    def test_desligada_nao_roda(self):
        out, d, m = self.rodar(False, "")
        self.assertIsNone(out)
        d.assert_not_called()

    def test_ligada_registra_em_sessao_nova(self):
        out, d, m = self.rodar(True, '```json\n{"veredito": "refazer", "arquivos_inexistentes": ["src/x.py"]}\n```')
        self.assertEqual(out["veredito"], "refazer")
        self.assertEqual(d.call_args.args[1:3], ("plan-revisao", "plan"))
        self.assertNotIn("resume", d.call_args.args[3])  # sem a sessão do Planner
        self.assertTrue(m.call_args.args[1]["plano_revisao"]["sombra"])

    def test_falha_do_passo_nao_derruba(self):
        job = {"id": 1, "title": "t", "issue": "i"}
        with mock.patch.object(graph, "_ticket", return_value={}), mock.patch.object(pr.esteira_nova, "ligada", return_value=True), \
                mock.patch.object(graph, "dispatch", side_effect=graph.StepFailed("x")), mock.patch.object(pr.db, "event") as ev:
            self.assertIsNone(pr.sombra(job, "o plano"))
        self.assertIn("segue igual", ev.call_args.args[2])


DB = os.environ.get("VVBUILDER_TEST_DB")


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class Conferir(unittest.TestCase):
    def setUp(self):
        from app import codigo, db, observability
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
        db.script(codigo.SCHEMA.split("CREATE TABLE IF NOT EXISTS code_chunks")[0])  # só as tabelas que a conferência lê
        self.db = db

    def test_o_que_existe_no_indice_e_falso_positivo(self):
        self.assertEqual(pr.conferir("d/r", ["src/x.py"]), {"sem_indice": True})
        self.db.q("INSERT INTO code_commits (repo, commit, status, pronto_em) VALUES ('d/r', 'abc', 'pronto', now())")
        self.db.q("INSERT INTO code_files (repo, commit, path, blob) VALUES ('d/r', 'abc', 'app/src/x.py', 'b1')")
        out = pr.conferir("d/r", ["`src/x.py` não existe", "./lib/y.ts", "a função foo"])
        self.assertEqual((out["existem"], out["nao_existem"], out["sem_caminho"]), (["src/x.py"], ["lib/y.ts"], ["a função foo"]))
        j = self.db.one("""INSERT INTO jobs (title, issue, repo, agent, status, result) VALUES ('t', 'i', 'd/r', 'a', 'delivered', %s)
                           RETURNING id""", self.db.j({"delivery": {}, "plano_revisao": {"veredito": "refazer", "conferencia": out}}))
        self.assertTrue(j)
        r = pr.resumo(30)
        self.assertEqual((r["fracao_refazer"], r["falsos_positivos"]), (1.0, 0.5))


if __name__ == "__main__":
    unittest.main()
