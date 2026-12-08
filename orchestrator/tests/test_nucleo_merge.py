"""O trem de merge pelo núcleo (nucleo_merge.py): o peso do merge no conectoma, quando sobe e quando volta. Sem banco,
salvo a classe do fim (VVBUILDER_TEST_DB).

    cd orchestrator && python3 -m unittest tests.test_nucleo_merge
"""

from __future__ import annotations

import os
import unittest
from unittest import mock

from app import nucleo, nucleo_conectoma, nucleo_merge

DB = os.environ.get("VVBUILDER_TEST_DB")


def grafo(itens: int, merge_por_item: int) -> dict:
    jobs, tasks, k = [], [], 0
    for j in range(1, itens + 1):
        jobs.append({"id": j, "status": "done", "delivered": True})
        for chave, passo in [("plan", "plan"), ("code", "code"), ("gates", "gates"), ("deliver", "deliver")] + \
                [(f"deliver-atualizar-{i}", "deliver") for i in range(merge_por_item)] + \
                [(f"gates-atualizar-{i}", "gates") for i in range(merge_por_item)]:
            k += 1
            tasks.append({"id": k, "job_id": j, "key": chave, "step": passo, "minutos": 5, "usd": 0})
    return nucleo_conectoma.montar(jobs, tasks)


class Sinal(unittest.TestCase):
    def test_peso_do_merge(self):
        w = nucleo_merge.peso(grafo(6, 1))
        self.assertEqual((w["entregues"], w["passagens"], w["por_entrega"]), (6, 12, 2.0))
        self.assertEqual(nucleo_merge.peso(grafo(6, 0))["por_entrega"], 0.0)

    def test_sobe_so_com_paralelo_dado_e_merge_pesado(self):
        self.assertTrue(nucleo_merge.evidencia({"paralelo": 3}, grafo(6, 1))[0])
        self.assertFalse(nucleo_merge.evidencia({"paralelo": 1}, grafo(6, 1))[0])
        self.assertFalse(nucleo_merge.evidencia({"paralelo": 3}, grafo(3, 1))[0])
        self.assertFalse(nucleo_merge.evidencia({"paralelo": 3}, grafo(6, 0))[0])

    def test_guarda_volta_se_o_merge_nao_alivia(self):
        g = lambda com, sem: (None, "ok")  # noqa: E731
        self.assertEqual(nucleo_merge.julgar(grafo(6, 1), grafo(6, 1), [], [], g)[0], "voltar")
        self.assertIsNone(nucleo_merge.julgar(grafo(6, 2), grafo(6, 0), [], [], g)[0])
        self.assertEqual(nucleo_merge.julgar(grafo(6, 2), grafo(6, 0), [], [], lambda c, s: ("voltar", "caiu"))[0], "voltar")


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class Escada(unittest.TestCase):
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
        from app import benchmark, esteira, metrics, observability, projetos
        for s in (observability.SCHEMA, metrics.SCHEMA, benchmark.SCHEMA, projetos.SCHEMA, nucleo.SCHEMA):
            db.script(s)
        esteira.init()
        nucleo_merge._cache.clear()
        self.db = db

    def tearDown(self):
        nucleo_merge._cache.clear()

    def test_merge_pesado_liga_o_trem(self):
        from app import nucleo_decisoes, nucleo_esteira, trem
        pid = self.db.one("""INSERT INTO projetos (repo, objetivo, agent, teto_usd, status, paralelo)
                             VALUES ('dono/dw3', 'x', 'claude', 100, 'executando', 3) RETURNING id""")["id"]
        self.assertFalse(trem.ligado(pid))
        with mock.patch.object(nucleo_esteira, "tick", return_value=0), mock.patch.object(nucleo_decisoes, "tick", return_value=0), \
                mock.patch("app.contexto.bracos.campanhas", return_value=[]), \
                mock.patch.object(nucleo_conectoma, "conectoma", return_value=grafo(8, 1)):
            nucleo.tick()
        self.assertEqual(nucleo.degraus()[f"merge:trem@{pid}"]["degrau"], "guarda")
        self.assertTrue(trem.ligado(pid))


if __name__ == "__main__":
    unittest.main()
