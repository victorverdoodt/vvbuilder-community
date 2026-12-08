"""Correções antes da primeira intervenção humana (metricas_intervencao.py, GET /api/metrics/intervencoes): a classe de
cada evento e a conta por projeto, com e sem as travas do gerente. A parte da conta roda contra Postgres:

    VVBUILDER_TEST_DB=postgresql://vvbuilder:vvbuilder@localhost:5432/vvbuilder python -m unittest tests.test_metricas_intervencao
"""

from __future__ import annotations

import os
import unittest

DB = os.environ.get("VVBUILDER_TEST_DB")
if DB:
    os.environ["DATABASE_URL"] = DB

from app import db, metricas_intervencao as mi  # noqa: E402


class Classe(unittest.TestCase):
    def test_eventos(self):
        self.assertEqual(mi.classe("review: aguardando aprovação humana no painel"), "painel")
        self.assertEqual(mi.classe("o teto de 4 rodadas de correção pôs o job para aguardar a nota do gerente: o próximo"), "teto")
        self.assertEqual(mi.classe("gerente, aguardando decisão do Victor pôs o job para aguardar a nota do gerente: x"), "trava_gerente")
        self.assertEqual(mi.classe("painel pôs o job para aguardar a nota do gerente"), "segurar")
        self.assertEqual(mi.classe("Nota do gerente nº 12 (gerente (Victor: pede mudança)), só para o job #1"), "nota")
        self.assertIsNone(mi.classe("Nota do gerente nº 13 (esteira (sem resposta em 20 min)), só para o job #1"))
        self.assertEqual(mi.classe("Mudança pedida por gerente: x"), "decisao")
        self.assertIsNone(mi.classe("Aprovado automaticamente (score 90 ≥ 80)."))
        self.assertIsNone(mi.classe("Cancelado por retomar nos gates do job #498."))
        self.assertEqual(mi.classe("Cancelado por painel."), "retomar_cancelar")
        self.assertIsNone(mi.classe("gates-1: pego por pc"))

    def test_faixas(self):
        self.assertEqual([mi.faixa(n) for n in (0, 1, 2, 3, 5, 6, 12)], ["0", "1", "2", "3-5", "3-5", "6+", "6+"])

    def test_a_rota_esta_no_app(self):
        from app import main
        self.assertIn("/api/metrics/intervencoes", main.app.openapi()["paths"])


@unittest.skipUnless(DB, "sem VVBUILDER_TEST_DB")
class Conta(unittest.TestCase):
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

    def job(self, projeto: int, passos: list[tuple[int, str]], eventos: list[tuple[int, str]]) -> int:
        """passos e eventos: (segundos depois da criação, chave ou texto)."""
        j = db.one("INSERT INTO jobs (title, issue, repo, agent, ticket) VALUES ('t', 'i', 'd/r', 'simulado', %s) RETURNING id",
                   db.j({"kind": "projeto", "projeto": projeto, "item": "1"}))["id"]
        for s, chave in passos:
            db.q("INSERT INTO tasks (job_id, key, step, payload, created_at) VALUES (%s, %s, %s, '{}', now() + make_interval(secs => %s))",
                 j, chave, chave.split("-")[0], s)
        for s, texto in eventos:
            db.q("INSERT INTO job_events (job_id, kind, text, at) VALUES (%s, 'info', %s, now() + make_interval(secs => %s))", j, texto, s)
        return j

    def test_correcoes_ate_a_primeira_intervencao_com_e_sem_travas(self):
        trava = "gerente, aguardando decisão do Victor pôs o job para aguardar a nota do gerente: o próximo"
        # 2 correções e o painel, sem nota: pausa
        self.job(7, [(1, "gates-0"), (2, "fix-1"), (3, "gates-1"), (4, "fix-2"), (5, "gates-2")],
                 [(9, "review: aguardando aprovação humana no painel")])
        # uma trava do gerente depois da 1ª correção, e o painel depois da 3ª
        self.job(7, [(1, "fix-1"), (3, "fix-2"), (4, "fix-3")],
                 [(2, trava), (8, "review: aguardando aprovação humana no painel")])
        # nota manual de verdade antes de qualquer correção
        self.job(7, [(5, "fix-1")], [(1, "Nota do gerente nº 3 (gerente (Victor: manda a nota)), só para o job"),
                                      (9, "review: aguardando aprovação humana no painel")])
        # sem intervenção nenhuma: fica de fora
        self.job(7, [(1, "fix-1")], [(2, "Nota do gerente nº 4 (esteira (sem resposta em 20 min)), só para o job")])
        r = mi.intervencoes(30)
        p = next(x for x in r["projetos"] if x["grupo"] == "projeto 7")
        todas, limpo = p["todas"], p["sem_travas"]
        self.assertEqual(todas["jobs"], 3)
        self.assertEqual(todas["correcoes"]["distribuicao"], {"0": 1, "1": 1, "2": 1, "3-5": 0, "6+": 0})
        self.assertEqual(todas["primeira"], {"pausa": 1, "nota manual no meio": 2})
        self.assertEqual((todas["chegaram_ao_painel"], todas["painel_sem_nota_manual"]), (3, 1))
        # sem as travas, o 2º job só para no painel, depois das 3 correções
        self.assertEqual(limpo["correcoes"]["distribuicao"], {"0": 1, "1": 0, "2": 1, "3-5": 1, "6+": 0})
        self.assertEqual(limpo["primeira"], {"pausa": 2, "nota manual no meio": 1})
        self.assertEqual((limpo["chegaram_ao_painel"], limpo["painel_sem_nota_manual"]), (3, 2))
        self.assertEqual(limpo["correcoes"]["max"], 3)


    def test_linha_de_log_nao_conta_como_intervencao(self):
        # O log do agente (kind log) pode citar o texto de um evento; só os eventos info/step contam, e a consulta
        # não varre o log, que é quase toda a tabela.
        j = self.job(8, [(1, "fix-1"), (5, "fix-2")], [(9, "review: aguardando aprovação humana no painel")])
        db.q("INSERT INTO job_events (job_id, kind, text, at) VALUES (%s, 'log', %s, now() + make_interval(secs => 2))",
             j, "Nota do gerente nº 9 (gerente (Victor: x)), só para o job")
        p = next(x for x in mi.intervencoes(30)["projetos"] if x["grupo"] == "projeto 8")
        self.assertEqual(p["todas"]["correcoes"]["distribuicao"]["2"], 1)
        self.assertEqual(p["todas"]["primeira"], {"pausa": 1, "nota manual no meio": 0})


if __name__ == "__main__":
    unittest.main()
