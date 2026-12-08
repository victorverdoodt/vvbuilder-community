"""Sombra × real (sintetico_real.py): a triagem do sintético no formato do registro real, a tabela por classe, a
convergência por duas proporções e a entrega. Sem banco, as tabelas; com VVBUILDER_TEST_DB, a leitura do registro e a API:

    cd orchestrator && python3 -m unittest tests.test_sintetico_real
"""

import contextlib
import io
import json
import os
import unittest

from app import sintetico as sn
from app import sintetico_real as sr

DB = os.environ.get("VVBUILDER_TEST_DB")


def triagem(classe="codigo", regra="fix", modelo="fix", fechou=True, repetida=False, tipo=None):
    return {"classe": classe, "repetida": repetida, "escolha_regra": regra, "escolha_modelo": modelo, "fechou": fechou, "tipo": tipo}


class Sintetico(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ts = sr.triagens_sinteticas("dw3", 60, 1)

    def test_triagem_sintetica_tem_a_forma_do_registro_real(self):
        self.assertTrue(self.ts)
        for x in self.ts:
            self.assertIn(x["classe"], ("codigo", "parado"))
            self.assertIn(x["escolha_regra"], ("fix", "parar"))
            self.assertIn(x["escolha_modelo"], ("fix", "medir", "replanejar", "parar", "corrigir_infra"))
            self.assertIn(x["fechou"], (True, False, None))
            if x["escolha_regra"] == "parar":
                self.assertIsNone(x["fechou"])  # parar não tem gates seguintes, como no real

    def test_o_fix_fecha_pouco_no_dw3_e_a_sombra_discorda_na_falha_repetida(self):
        c = sr.por_classe(self.ts)
        self.assertLess(c["codigo"]["fecha"], 0.3)          # os tipos que exigem medir antes: o fix sem medida quase não fecha
        self.assertGreater(c["codigo+repetida"]["discorda"], 0.5)  # a sombra replaneja a falha repetida
        self.assertIn("Z3", c["codigo"]["tipos"])
        self.assertEqual(sum(c["parado"]["sugestoes"].get(k, 0) for k in ("medir", "fix", "parar")), c["parado"]["n"])

    def test_entrega_sintetica(self):
        e = sr.entrega_sintetica("operador", 40, 1)
        self.assertEqual(e["n"], 40)
        self.assertGreater(e["acertou"], 0.7)
        self.assertGreater(e["usd"], 0)


class Convergencia(unittest.TestCase):
    def test_sem_dados_aguardando_converge_e_diverge(self):
        s = sr.por_classe([triagem(fechou=i % 2 == 0, tipo="Z3") for i in range(40)] + [triagem("parado", fechou=False) for _ in range(20)])
        real = ([triagem(fechou=i % 2 == 0) for i in range(30)]                    # codigo: 0,5 como o sintético
                + [triagem("parado", fechou=True) for _ in range(30)]             # parado: 1,0 contra 0,0
                + [triagem("tempo", fechou=None) for _ in range(30)]              # tempo: 30 abertas
                + [triagem("infra", fechou=True) for _ in range(3)])              # infra: 3 só
        c = sr.convergencia(s, sr.por_classe(real))
        self.assertEqual(c["codigo"]["veredito"], "converge")
        self.assertEqual(c["parado"]["veredito"], "diverge")
        self.assertEqual(c["tempo"]["veredito"], "aguardando fechamento")
        self.assertEqual(c["infra"]["veredito"], "sem dados")
        self.assertEqual(c["parado"]["recalibrar"], [])  # o sintético não tem tipo nessa classe para apontar
        self.assertEqual(c["codigo"]["delta_fecha"], 0.0)

    def test_so_no_real_e_o_resumo(self):
        s = sr.por_classe([triagem(fechou=True, tipo="Z1") for _ in range(20)])
        r = sr.comparar([triagem(fechou=True, tipo="Z1") for _ in range(20)],
                        [triagem("nao_alcancado", fechou=True) for _ in range(20)] + [triagem(fechou=True) for _ in range(20)],
                        sr._entrega([]), sr._entrega([]))
        self.assertEqual(r["classes"]["nao_alcancado"]["veredito"], "só no real")
        self.assertEqual(r["resumo"], "o sintético e o real apontam na mesma direção")
        r2 = sr.comparar([triagem(fechou=False, tipo="Z3") for _ in range(40)], [triagem(fechou=True) for _ in range(40)],
                         sr._entrega([]), sr._entrega([]))
        self.assertTrue(r2["resumo"].startswith("recalibrar: codigo (Z3)"))
        self.assertIn("diverge", sr.tabela({"mistura": "dw3", "dias": 7, **r2}))

    def test_entrega_vazia_e_cli(self):
        self.assertIsNone(sr._entrega([])["acertou"])
        with contextlib.redirect_stdout(io.StringIO()) as saida:
            self.assertEqual(sr.main(["--mistura", "operador", "--tarefas", "20", "--sementes", "1", "--json"]), 0)
        r = json.loads(saida.getvalue())
        self.assertEqual(r["resumo"], "sem dados reais suficientes")
        self.assertEqual(r["entrega"]["real"]["n"], 0)


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class NoBanco(unittest.TestCase):
    def setUp(self):
        from app import db, decisoes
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
        from app import observability
        db.script(observability.SCHEMA)
        self.db, self.decisoes = db, decisoes

    def test_le_o_registro_e_a_entrega(self):
        jid = self.db.one("INSERT INTO jobs (title, issue, repo, agent, status, result, created_at) VALUES ('t', 'i', 'dw3', 'a', 'delivered', %s, "
                          "now() - interval '2 hours') RETURNING id", self.db.j({"gate_history": [{"iteration": 0, "ok": False}, {"iteration": 1, "ok": True}]}))["id"]
        self.db.q("INSERT INTO agent_runs (job_id, step, agent, cost_usd) VALUES (%s, 'code', 'a', 1.5)", jid)
        for classe, fechou in (("codigo", True), ("codigo", False), ("parado", None)):
            did = self.decisoes.registrar("triagem", "fix", regra="fix", modelo="medir" if classe == "parado" else "fix",
                                          job_id=jid, repo="dw3", contexto={"classe": classe, "repetida": False})
            if fechou is not None:
                self.decisoes.fechar(did, {"gates_seguintes": fechou}, 1.0 if fechou else 0.0)
        ts = sr.triagens_reais(30)
        self.assertEqual(len(ts), 3)
        c = sr.por_classe(ts)
        self.assertEqual((c["codigo"]["fechadas"], c["codigo"]["fecha"]), (2, 0.5))
        self.assertEqual((c["parado"]["discorda"], c["parado"]["fechadas"]), (1.0, 0))
        e = sr.entrega_real(30, "dw3")
        self.assertEqual((e["n"], e["acertou"], e["rodadas_mediana"], e["usd"]), (1, 1.0, 1, 1.5))
        self.assertGreater(e["horas"], 1.9)
        r = sr.api_real(dias=30, mistura="x", repo="dw3", tarefas=20, sementes=1)
        self.assertEqual(r["mistura"], "dw3")
        self.assertEqual(r["classes"]["codigo"]["veredito"], "sem dados")
        self.assertEqual(r["entrega"]["real"]["n"], 1)
