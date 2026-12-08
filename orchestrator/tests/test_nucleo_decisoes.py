"""A sombra que passa a agir pelo núcleo (nucleo_decisoes.py): a evidência do replay e do sintético, a triagem que age e o
caminho do grafo. Sem banco, salvo a classe do fim (VVBUILDER_TEST_DB).

    cd orchestrator && python3 -m unittest tests.test_nucleo_decisoes
"""

from __future__ import annotations

import os
import unittest
from unittest import mock

from app import decisoes_replay, graph, nucleo, nucleo_decisoes, sintetico, triagem

DB = os.environ.get("VVBUILDER_TEST_DB")


class Evidencia(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.replay = decisoes_replay.rodar()
        cls.sint = sintetico.rodar("dw3", 60, 1)

    def test_triagem_ganha_nas_duas_fontes(self):
        pode, motivo, ev, est = nucleo_decisoes.evidencia("triagem", self.replay, self.sint)
        self.assertTrue(pode, motivo)
        self.assertGreater(est["valor"]["diferenca"], 0)
        self.assertGreater(ev["replay"]["casos"], 0)

    def test_sem_sombra_ou_perdendo_nao_age(self):
        self.assertFalse(nucleo_decisoes.evidencia("dividir", self.replay, self.sint)[0])
        pior = {"pontos": [{"ponto": "triagem", "casos": 2, "tem_sombra": True, "regra": {"certa": 1, "parcial": 0, "errada": 1, "valor": -1},
                            "sombra": {"certa": 0, "parcial": 0, "errada": 2, "valor": -2}}]}
        self.assertFalse(nucleo_decisoes.evidencia("triagem", pior, self.sint)[0])


class Acao(unittest.TestCase):
    def test_age_so_com_o_nucleo_e_com_a_sugestao_da_sombra(self):
        caso = next(c for c in decisoes_replay.casos(projeto="dw3") if c["id"] == "dw3-0511-01")
        e = caso["entrada"]
        job = {"id": 1, "max_fixes": e["max_fixes"]}
        with mock.patch.object(nucleo_decisoes, "age", return_value=False):
            self.assertIsNone(triagem.acao(job, e["rodada"], e["gates"], e["historia"]))
        with mock.patch.object(nucleo_decisoes, "age", return_value=True), mock.patch.object(triagem, "_nota_nova", return_value=False):
            self.assertEqual(triagem.acao(job, e["rodada"], e["gates"], e["historia"]), "medir")
            self.assertIsNone(triagem.acao({**job, "max_fixes": e["rodada"]}, e["rodada"], e["gates"], e["historia"]))

    def test_mesma_falha_vai_ao_planner(self):
        st = {"gates": {"ok": False}, "fixes": 3, "triagem_acao": "replanejar", "job_id": 1}
        with mock.patch.object(graph, "job_of", return_value={"id": 1, "max_fixes": 10}), \
                mock.patch("app.grafo_dividir.desviar", return_value="fix"):
            self.assertEqual(graph.after_gates(st), "replan")
            self.assertEqual(graph.after_gates({**st, "replanos": graph.REPLANOS_MAX}), "fix")
            self.assertEqual(graph.after_gates({**st, "triagem_acao": "medir"}), "fix")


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
        nucleo._cache.clear()
        nucleo_decisoes._cache.clear()
        nucleo_decisoes._cache["f"] = (9e18, (decisoes_replay.rodar(), sintetico.rodar("dw3", 60, 1)))

    def tearDown(self):
        nucleo_decisoes._cache.clear()

    def test_triagem_sobe_e_passa_a_agir(self):
        with mock.patch("app.contexto.bracos.campanhas", return_value=[]):
            nucleo.tick()
        self.assertEqual(nucleo.degraus()["decisao:triagem"]["degrau"], "guarda")
        self.assertTrue(nucleo_decisoes.age("triagem"))
        from app import nucleo_fluxo
        linha = nucleo_fluxo.api_historico(alvo="decisao:triagem")["linhas"][0]
        self.assertEqual(linha["desfecho"], "subiu")
        self.assertIn("replay", nucleo_fluxo.api_fluxo(linha["id"])["nos"][0]["rotulo"])


if __name__ == "__main__":
    unittest.main()
