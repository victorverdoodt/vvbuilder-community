"""O cartão "como estamos" e o vigia de eventos (status.py; seção 4.5 do artigo do DW3: 144 perguntas de status e 25
avisos que o dono deu antes do gerente). Sem banco, o texto e os eventos; com VVBUILDER_TEST_DB, o cartão e o vigia:

    cd orchestrator && python3 -m unittest tests.test_status
"""

import os
import unittest
from unittest import mock

from app import status

DB = os.environ.get("VVBUILDER_TEST_DB")

CARTAO = {"projeto": 3, "repo": "d/r", "status": "executando", "motivo": None, "feitos": 5, "total": 8, "gasto_usd": 12.5,
          "teto_usd": 50.0, "gasto_pct": 25, "rodando": [{"item": "6", "job": 40, "passo": "gates-1", "no_passo_min": 42.0,
                                                          "mediana_min": 9.0, "etapa": "gates", "no_passo_s": 2520.0}],
          "fila": ["7"], "espera": [], "falhas_2h": [], "risco": [{"item": "4", "falhas": 2}], "eta_h": 3.0, "entregues_6h": 2}


class Texto(unittest.TestCase):
    def test_cartao_em_linhas(self):
        t = status.texto(CARTAO)
        self.assertIn("5 de 8 itens feitos", t)
        self.assertIn("item 6 (job #40) em gates-1 há 42 min, mediana 9 min", t)
        self.assertIn("item 4 com 2 falhas", t)
        self.assertIn("ETA: ~3.0 h", t)


class Eventos(unittest.TestCase):
    def eventos(self, p, jobs=(), tempos=None):
        c = {**CARTAO, "texto": status.texto(CARTAO)}
        return {e[0]: e for e in status.eventos(p, c, tempos or {}, list(jobs))}

    def test_marco_feito_leva_o_cartao(self):
        p = {"id": 3, "status": "executando", "itens": [{"id": "5", "titulo": "m7", "status": "feito", "marco": True}]}
        ev = self.eventos(p)
        self.assertIn("5 de 8 itens feitos", ev["feito"][2])
        self.assertEqual(ev["feito"][1], "3:feito:5")

    def test_passo_lento_so_com_amostras(self):
        p = {"id": 3, "status": "executando", "itens": []}
        self.assertNotIn("lento", self.eventos(p, tempos={"gates": {"amostras": 2, "p90_s": 600}}))
        ev = self.eventos(p, tempos={"gates": {"amostras": 9, "p90_s": 1200}})
        self.assertIn("acima do p90", ev["lento"][2])

    def test_falha_e_espera(self):
        p = {"id": 3, "status": "parado", "motivo": "teto", "itens": []}
        ev = self.eventos(p, [{"id": 41, "status": "gates_failed", "current_step": None, "item": "6"},
                              {"id": 42, "status": "awaiting_approval", "current_step": "review", "item": "7"}])
        self.assertIn("gates_failed", ev["falhou"][2])
        self.assertIn("espera uma pessoa", ev["espera"][2])
        self.assertIn("parou: teto", ev["parado"][2])
        self.assertIn("resumo", ev)


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class NoBanco(unittest.TestCase):
    def setUp(self):
        from app import db, observability, projetos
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
        db.script(projetos.SCHEMA)
        db.script(observability.SCHEMA)
        db.script(status.SCHEMA)
        self.db = db
        self.job = db.one("""INSERT INTO jobs (title, issue, repo, agent, status, current_step, ticket) VALUES ('t', 'i', 'd/r',
                             'opencode', 'running', 'gates-1', %s) RETURNING id""", db.j({"kind": "projeto", "projeto": 1, "item": "2"}))["id"]
        db.q("INSERT INTO tasks (job_id, key, step, payload, status, claimed_at) VALUES (%s, 'gates-1', 'gates', '{}', 'running', now() - interval '30 minutes')", self.job)
        itens = [{"id": "1", "titulo": "a", "status": "feito", "tentativas": []},
                 {"id": "2", "titulo": "b", "status": "rodando", "job_id": self.job, "tentativas": [{"status": "failed"}, {"status": "gates_failed"}]},
                 {"id": "3", "titulo": "c", "status": "pendente", "depende_de": [], "tentativas": []}]
        self.pid = db.one("""INSERT INTO projetos (repo, objetivo, agent, teto_usd, itens, status, esteira_nova)
                             VALUES ('d/r', 'o', 'opencode', 10, %s, 'executando', %s) RETURNING id""", db.j(itens), db.j(["vigia"]))["id"]

    def test_cartao(self):
        c = status.cartao(self.pid)
        self.assertEqual((c["feitos"], c["total"], c["fila"]), (1, 3, ["3"]))
        self.assertEqual(c["rodando"][0]["passo"], "gates-1")
        self.assertGreaterEqual(c["rodando"][0]["no_passo_min"], 29)
        self.assertEqual(c["risco"], [{"item": "2", "falhas": 2}])
        self.assertIn("1 de 3 itens feitos", c["texto"])

    def test_vigia_grava_sem_repetir_e_a_primeira_volta_nao_despeja(self):
        with mock.patch.object(status, "AVISOS_URL", "https://exemplo.invalid/hook"), mock.patch.object(status, "enviar") as enviar:
            status.vigiar()
            # Na primeira volta, só o resumo sai pelo webhook; o item já feito fica gravado sem mandar.
            self.assertEqual(enviar.call_count, 1)
            avisos = status.get_avisos(self.pid)
            self.assertEqual(sorted(a["tipo"] for a in avisos), ["feito", "resumo"])
            status.vigiar()
            self.assertEqual(len(status.get_avisos(self.pid)), 2)
            self.db.q("UPDATE jobs SET status = 'awaiting_approval', current_step = 'review' WHERE id = %s", self.job)
            status.vigiar()
            self.assertEqual(enviar.call_count, 2)
        self.assertEqual(status.get_avisos(self.pid, desde=avisos[-1]["id"])[0]["tipo"], "espera")

    def test_desligado_nao_vigia(self):
        self.db.q("UPDATE projetos SET esteira_nova = '[]' WHERE id = %s", self.pid)
        status.vigiar()
        self.assertEqual(status.get_avisos(self.pid), [])


if __name__ == "__main__":
    unittest.main()
