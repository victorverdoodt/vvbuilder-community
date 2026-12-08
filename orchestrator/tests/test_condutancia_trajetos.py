"""A condutância dos trajetos (condutancia_trajetos.py): o prior do sintético, o que o benchmark e a produção mudam nele.
Sem banco, salvo a classe do fim (VVBUILDER_TEST_DB).

    cd orchestrator && python3 -m unittest tests.test_condutancia_trajetos
"""

from __future__ import annotations

import os
import unittest

from app import condutancia_trajetos as ct

DB = os.environ.get("VVBUILDER_TEST_DB")
AGORA = 1_800_000_000.0
PRIOR = {"hoje": 0.50, "agentless": 0.55, "contexto_minimo": 0.48}


def obs(trajeto: str, v: float, dias: float = 0, nivel: str | None = "media", origem: str = "benchmark") -> dict:
    return {"origem": origem, "trajeto": trajeto, "nivel": nivel, "v": v, "em": AGORA - dias * 86400, "job": None}


class Conta(unittest.TestCase):
    def test_so_o_prior_escolhe_pelo_sintetico(self):
        r = ct.conta(PRIOR, [], "media", AGORA)
        self.assertEqual(r["escolheria"], "agentless")
        self.assertTrue(r["pelo_prior"])
        self.assertIn(r["explora"], {"hoje", "contexto_minimo"})
        self.assertEqual([x["trajeto"] for x in r["trajetos"]], ["agentless", "hoje", "contexto_minimo"])

    def test_benchmark_ruim_derruba_o_escolhido(self):
        o = [obs("agentless", -0.5) for _ in range(4)]
        r = ct.conta(PRIOR, o, "media", AGORA)
        self.assertEqual(r["escolheria"], "hoje")
        self.assertEqual(r["explora"], "contexto_minimo")  # o de menos peso fora o escolhido
        linha = next(x for x in r["trajetos"] if x["trajeto"] == "agentless")
        self.assertEqual((linha["benchmark"], linha["peso"]), (4, 4.0))

    def test_observacao_velha_afina_e_outro_nivel_nao_conta(self):
        velha = ct.conta(PRIOR, [obs("agentless", -0.5, dias=ct.MEIA_VIDA_DIAS * 6)] * 4, "media", AGORA)
        self.assertEqual(velha["escolheria"], "agentless")
        outro = ct.conta(PRIOR, [obs("agentless", -0.5, nivel="maxima")] * 4, "media", AGORA)
        self.assertTrue(outro["pelo_prior"])

    def test_empate_fica_com_hoje(self):
        r = ct.conta({"hoje": 0.5, "agentless": 0.5}, [], "media", AGORA)
        self.assertEqual(r["escolheria"], "hoje")

    def test_moeda_unica(self):
        # em entregas (entrega.normalizado): a entrega vale tudo, o custo entra como fração dela
        from app import entrega
        self.assertAlmostEqual(ct.valor(1.0, 2.5, 4.0), 1.0 - (2.5 * ct.dr.LAMBDA_USD + 4.0 * ct.dr.LAMBDA_H) / entrega.PESO)
        self.assertEqual(ct.valor(0.0, None, None, errada=True), -entrega.ERRADA_FATOR)


class TrajetoDoJob(unittest.TestCase):
    def test_mapeia_pelo_plano_e_mecanismos(self):
        self.assertEqual(ct.trajeto_do_job(True, None), "hoje")
        self.assertEqual(ct.trajeto_do_job(False, {"indice": True, "filtro_saida": True}), "agentless")
        self.assertEqual(ct.trajeto_do_job(True, {"filtro_saida": True, "ferramentas_evidencia": True}), "contexto_minimo")
        self.assertEqual(ct.trajeto_do_job(True, {"indice": True, "filtro_saida": True}), "hoje")  # com plano não é agentless
        self.assertEqual(ct.trajeto_do_job(True, {"filtro_saida": False}), "hoje")


class Priores(unittest.TestCase):
    def test_todo_nivel_tem_hoje(self):
        p = ct.priores("uniforme", 40, 1)
        self.assertEqual(set(p), set(ct.NIVEL_DOS_TIPOS))
        for nivel in p.values():
            self.assertIn("hoje", nivel)


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class Api(unittest.TestCase):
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
        from app import benchmark, metrics, observability
        db.script(observability.SCHEMA)
        db.script(metrics.SCHEMA)
        db.script(benchmark.SCHEMA)
        self.db = db

    def test_le_producao_e_benchmark(self):
        run = self.db.one("""INSERT INTO bench_runs (conjunto, prompts, config) VALUES ('v1', 'v1', %s) RETURNING id""",
                          self.db.j({"campanha": "x", "braco": "trajeto:agentless"}))["id"]
        self.db.q("""INSERT INTO bench_results (run_id, caso, agent, status, outcome, metrics, finished_at)
                     VALUES (%s, 'c1', 'claude', 'done', 'acertou', %s, now())""", run, self.db.j({"cost_usd": 1.0, "wall_s": 1800}))
        r = ct.api_condutancia()
        self.assertEqual(r["observacoes"], 1)
        self.assertEqual({n["nivel"] for n in r["niveis"]}, set(ct.NIVEL_DOS_TIPOS))
        for n in r["niveis"]:  # sem o nível do job, a rodada conta em todos
            linha = next(x for x in n["trajetos"] if x["trajeto"] == "agentless")
            self.assertEqual(linha["benchmark"], 1)


if __name__ == "__main__":
    unittest.main()
