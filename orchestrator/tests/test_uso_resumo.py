"""Uso e custo enxuto: os quatro números do alto (metrics.resumo, GET /api/metrics/resumo) na janela e na anterior, e a
página com as seções Desempenho, Custo e Prova (rotas e contexto por bloco foram para a Esteira, projetos para Execuções).

    VVBUILDER_TEST_DB=postgresql://vvbuilder:vvbuilder@localhost:5432/vvbuilder python -m unittest tests.test_uso_resumo
"""

from __future__ import annotations

import os
import unittest
from pathlib import Path

from app import db, metrics, observability

DB = os.environ.get("VVBUILDER_TEST_DB")
STATIC = Path(__file__).parents[1] / "app" / "static"


class Pagina(unittest.TestCase):
    @unittest.skipUnless(STATIC.is_dir(), "o painel web é da nuvem (app/painel.py)")
    def test_secoes_e_o_que_mudou_de_lugar(self):
        from tests.test_painel_forma import fonte
        html = fonte()
        uso = html[html.index("function viewUsage()"):html.index("async function loadResumo()")]
        for trecho in ("uResumo", "Desempenho", "Custo", "Prova", "Benchmark dos agentes", "Sintético do núcleo", "/api/esteira/sintetico/nucleo"):
            self.assertIn(trecho, html if trecho.startswith("/") else uso)
        for saiu in ("pRotas", "pBlocos", "pjList"):
            self.assertNotIn(saiu, uso)
        self.assertIn("/api/metrics/resumo?days=", html)
        jobs = html[html.index("function viewJobs()"):html.index("function newJobDialog()")]
        self.assertIn("pjList", jobs)  # os projetos ficam em Execuções
        self.assertIn("'/api/roteador/condutancia', rotas]", (STATIC / "alvos-mesa.js").read_text())
        self.assertIn("/api/esteira/contexto?dias=", (STATIC / "esteira-viva.js").read_text())

    def test_a_rota_esta_no_app(self):
        from app import main
        self.assertIn("/api/metrics/resumo", main.app.openapi()["paths"])


class SinteticoNoPainel(unittest.TestCase):
    """O botão Rodar não segura o orquestrador: subprocesso, um por vez (409 para a segunda), cache de uma hora."""

    def tearDown(self):
        from app import sintetico_nucleo as sn
        sn._painel_cache.clear()

    def test_409_enquanto_roda_e_cache(self):
        import asyncio
        import time
        from fastapi import HTTPException
        from app import sintetico_nucleo as sn

        async def roda():
            async with sn._painel_lock:
                with self.assertRaises(HTTPException) as e:
                    await sn.api_nucleo_sintetico("dw3", 200, 2)
                self.assertEqual(e.exception.status_code, 409)
            sn._painel_cache[("dw3", 200, 2)] = (time.time(), {"politicas": {}})
            self.assertEqual(await sn.api_nucleo_sintetico("dw3", 200, 2), {"politicas": {}})  # do cache, sem subprocesso
            with self.assertRaises(HTTPException) as e:
                await sn.api_nucleo_sintetico("nao-existe")
            self.assertEqual(e.exception.status_code, 422)
        asyncio.run(roda())

    @unittest.skipUnless(STATIC.is_dir(), "o painel web é da nuvem (app/painel.py)")
    def test_o_painel_rele_no_409(self):
        from tests.test_painel_forma import fonte
        html = fonte()
        corpo = html[html.index("async function loadSintetico()"):]
        self.assertIn("já está rodando", corpo[:2000])


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class Resumo(unittest.TestCase):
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
        db.script(observability.SCHEMA)
        db.script(metrics.SCHEMA)

    def job(self, dias_atras: float, entregue: bool, usd: float, horas: float, status: str = "delivered") -> None:
        j = db.one("""INSERT INTO jobs (title, issue, repo, agent, status, created_at, result) VALUES ('t', 'i', 'r', 'claude', %s,
                      now() - make_interval(secs => %s), %s::jsonb) RETURNING id""",
                   status, dias_atras * 86400, '{"delivery": {}}' if entregue else '{}')["id"]
        t = db.one("""INSERT INTO tasks (job_id, key, step, payload, status, claimed_at, finished_at) VALUES (%s, 'code', 'code', '{}', 'done',
                      now() - make_interval(secs => %s), now()) RETURNING id""", j, horas * 3600)["id"]
        db.q("INSERT INTO agent_runs (task_id, job_id, agent, cost_usd) VALUES (%s, %s, 'claude', %s)", t, j, usd)

    def test_janela_e_anterior(self):
        self.job(1, True, 1.0, 1.0)
        self.job(2, False, 3.0, 3.0, status="gates_failed")
        self.job(10, True, 0.5, 0.5)
        self.job(3, False, 9.0, 1.0, status="running")  # em andamento não conta
        r = metrics.resumo(7)
        a, b = r["atual"], r["anterior"]
        self.assertEqual((a["jobs"], a["entregues"], a["acerto"]), (2, 1, 0.5))
        self.assertAlmostEqual(a["usd_por_job"], 2.0)
        self.assertAlmostEqual(a["horas_por_job"], 2.0, places=2)
        self.assertEqual((b["jobs"], b["acerto"]), (1, 1.0))
        self.assertGreater(b["v_por_job"], a["v_por_job"])  # a anterior entregou tudo, mais barato


if __name__ == "__main__":
    unittest.main()
