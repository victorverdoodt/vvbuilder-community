"""A curva tempo × núcleos por grupo de gates (curvas.py) e a sombra do ponto "recursos". Sem banco, o ajuste; com
VVBUILDER_TEST_DB, a decisão gravada e fechada com o erro da curva:

    cd orchestrator && python3 -m unittest tests.test_curvas
"""

import os
import unittest

from app import curvas, decisoes

DB = os.environ.get("VVBUILDER_TEST_DB")


def linha(cpus, segundos, grupos=None, largura=1, uso=None, **m):
    return {"result": {"medida": {"cpus": cpus, "segundos": segundos, "uso_p90": uso, **m},
                       "gates": {"tests": {"largura": largura, "grupos": grupos or {}}}}}


class Ajuste(unittest.TestCase):
    def test_observacoes_dividem_as_cpus_pela_largura(self):
        obs = curvas.observacoes([linha(8, 900, {"gpu": {"ok": True, "segundos": 700}, "rede": {"ok": True, "reaproveitado": 3, "segundos": 9}},
                                        largura=2, uso=6.0)])
        self.assertEqual(obs["_passo"], [{"c": 8.0, "t": 900.0, "uso_p90": 6.0}])
        self.assertEqual(obs["gpu"], [{"c": 4.0, "t": 700.0, "uso_p90": 3.0}])
        self.assertNotIn("rede", obs)  # reaproveitado do cache não mede nada

    def test_rodada_quente_e_outra_curva(self):
        # DW3, job 424: o grupo GPU 881,8 s frio no gates-0 e 52,0 s quente no gates-1.
        obs = curvas.observacoes([{**linha(2, 900, {"gpu": {"ok": True, "segundos": 881.8}}), "key": "gates-0"},
                                  {**linha(2, 70, {"gpu": {"ok": True, "segundos": 52.0}}), "key": "gates-1"}])
        self.assertEqual([p["t"] for p in obs["gpu"]], [881.8])
        self.assertEqual([p["t"] for p in obs["gpu@quente"]], [52.0])
        self.assertEqual(curvas.estado("gates-3"), curvas.QUENTE)

    def test_dw3_dois_pontos(self):
        # Casos 15 e 18 do DW3: 923 s com -j 4 e 1065 s com -j 2.
        c = curvas.ajustar([{"c": 4, "t": 923, "uso_p90": 3.9}, {"c": 2, "t": 1064.75, "uso_p90": 2.0}])
        self.assertEqual(c["n"], 2)
        self.assertTrue(0.3 < c["sigma"] < 0.6, c)  # σ medido 0,58, encolhido para o prior 0,3
        self.assertAlmostEqual(curvas.prever(c, 4), 923, delta=60)
        self.assertAlmostEqual(curvas.prever(c, 2), 1065, delta=60)
        self.assertAlmostEqual(c["c_eff"], 4.88)

    def test_um_valor_de_c_fica_no_prior(self):
        c = curvas.ajustar([{"c": 4, "t": 100}, {"c": 4, "t": 120}])
        self.assertEqual(c["sigma"], curvas.SIGMA0)
        self.assertAlmostEqual(curvas.prever(c, 4), 110, delta=1)

    def test_sem_pontos(self):
        self.assertIsNone(curvas.ajustar([]))

    def test_sugerir_sobe_com_a_maquina_livre_e_segura_com_fila(self):
        c = {"serial_s": 780, "paralelo_s": 570, "sigma": 0.58, "c_eff": 12.0}
        self.assertEqual(curvas.sugerir(c, 12, na_fila=False), 12)
        self.assertLess(curvas.sugerir(c, 12, na_fila=True), 12)


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class NoBanco(unittest.TestCase):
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
        db.script(decisoes.SCHEMA)
        self.db = db

    def gates(self, jid, key, cpus, segundos):
        self.db.q("INSERT INTO tasks (job_id, key, step, payload, status, result, finished_at) VALUES (%s, %s, 'gates', '{}', 'done', %s, now())",
                  jid, key, self.db.j(linha(cpus, segundos, uso=cpus * 0.95, cpus_maquina=12)["result"]))

    def job(self):
        return self.db.one("INSERT INTO jobs (title, issue, repo, agent, status, ticket) VALUES ('t', 'i', 'dw3', 'a', 'running', %s) RETURNING id",
                           self.db.j({"kind": "projeto", "projeto": 5}))["id"]

    def test_sombra_grava_e_fecha_com_o_erro(self):
        self.gates(self.job(), "gates-0", 4, 923)
        self.gates(self.job(), "gates-0", 2, 1065)
        jid = self.job()
        r = {"ok": True, "medida": {"cpus": 2, "segundos": 1000, "uso_p90": 1.9, "cpus_maquina": 12, "na_fila": False}}
        self.gates(jid, "gates-0", 2, 1000)  # a própria rodada fica fora da curva (walk-forward)
        self.gates(jid, "gates-1", 2, 52)  # quente: a outra curva
        did = curvas.registrar_sombra({"id": jid, "repo": "dw3", "ticket": {"projeto": 5}}, 0, r)
        d = self.db.one("SELECT * FROM decisoes WHERE id = %s", did)
        self.assertEqual((d["ponto"], d["escolha_regra"], d["projeto"], d["status"]), ("recursos", "2", 5, "fechada"))
        self.assertGreater(int(d["escolha_modelo"]), 2)  # a máquina tinha 12 CPUs e nenhuma fila
        self.assertLess(d["resultado"]["erro"], 0.15)
        api = curvas.listar(repo="dw3")
        self.assertEqual(api["curvas"]["_passo"]["n"], 3)
        self.assertEqual(api["curvas"]["_passo@quente"]["n"], 1)
        self.assertEqual(api["calibragem"]["n"], 1)
        self.assertFalse(api["calibragem"]["sai_da_sombra"])  # menos de 30 rodadas

    def test_sem_medida_nao_grava(self):
        self.assertIsNone(curvas.registrar_sombra({"id": 1, "repo": "x"}, 0, {"ok": True}))


if __name__ == "__main__":
    unittest.main()
