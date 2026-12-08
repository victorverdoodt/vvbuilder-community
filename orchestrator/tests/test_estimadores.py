"""Os estimadores em sombra (estimadores.py): o tamanho do plano na chave dos turnos, a duração e os MCPs medidos de
cada passo, os tokens dos jobs que passaram nos gates de primeira e a comparação do número de hoje com o quantil."""

from __future__ import annotations

import os
import time
import unittest

from app import estimadores, registro


class Puro(unittest.TestCase):
    def test_faixa_do_plano_em_potencia_de_2(self):
        self.assertEqual(registro.faixa_plano(12), "p16")
        self.assertEqual(registro.faixa_plano(16), "p16")
        self.assertEqual(registro.faixa_plano(17), "p32")
        self.assertEqual(registro.faixa_plano(1), "p1")
        for nada in (None, 0, -3, "12", True):
            self.assertEqual(registro.faixa_plano(nada), "")

    def test_chaves_dos_turnos_com_o_plano_a_frente(self):
        self.assertEqual(registro.chaves_turnos("claude", "opus", "code", "p32"),
                         ["claude|opus|code|p32", "claude|opus|code", "claude|code", "code"])
        self.assertEqual(registro.chaves_turnos("claude", "opus", "code"), ["claude|opus|code", "claude|code", "code"])


@unittest.skipUnless(os.environ.get("VVBUILDER_TEST_DB"), "sem VVBUILDER_TEST_DB")
class Banco(unittest.TestCase):
    def setUp(self):
        from app import db
        url = os.environ["VVBUILDER_TEST_DB"]
        if db.DATABASE_URL != url or db.pool.closed:
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool
            db.DATABASE_URL = url
            db.pool = ConnectionPool(url, min_size=1, max_size=5, open=False,
                                     kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row})
        if db.pool.closed:
            db.pool.open(wait=True)
        from app import observability
        db.init()
        observability.init()
        registro.init()
        db.q("DELETE FROM nucleo_estatisticas WHERE alvo IN ('duracao', 'mcp_partida', 'mcp_memoria', 'orcamento', 'entrada_passo', 'turnos')")
        self.db = db

    def _job(self, repo: str = "dono/est") -> dict:
        return self.db.one("INSERT INTO jobs (title, issue, repo, agent) VALUES ('t', 'i', %s, 'opencode') RETURNING id, repo",
                           repo)

    def test_passo_grava_duracao_e_mcps(self):
        job = self._job()
        mcps = [{"mcp": "vvpost", "partida_s": 1.5, "memoria_kb": 300 * 1024}, {"mcp": "x", "partida_s": None}, "lixo"]
        for i in range(9):  # N_MIN = 8: com o decaimento entre gravar e ler, 8 dá 7,99
            self.db.q("""INSERT INTO tasks (job_id, key, step, payload, status, result, claimed_at, finished_at)
                         VALUES (%s, %s, 'code', '{}', 'done', %s, now() - interval '120 seconds', now())""",
                      job["id"], f"code-{i}", self.db.j({"mcps_medidos": mcps}))
            estimadores.observar_passo(job, f"code-{i}", "code-1", None)
        q = estimadores.tempo_limite(job["repo"], "code")
        self.assertEqual(q["chave"], "dono/est|code")
        self.assertTrue(170 <= q["valor"] <= 200, q)  # p99 de ~120 s × 1,5
        self.assertIsNone(estimadores.tempo_limite("outro/repo", "plan"))
        lim = estimadores.limiares_mcp()
        self.assertEqual(lim["partida_s"]["valor"], 2)  # ceil(1,5)
        self.assertTrue(290 <= lim["memoria_mb"]["valor"] <= 320, lim)

    def test_gates_gravam_a_duracao_de_cada_grupo(self):
        job = self._job("dono/grupos")
        grupos = {"recomp": {"ok": True, "segundos": 600}, "node": {"ok": True, "segundos": 20},
                  "cache": {"ok": True, "segundos": 900, "reaproveitado": 7}}
        for i in range(9):
            self.db.q("""INSERT INTO tasks (job_id, key, step, payload, status, result, claimed_at, finished_at)
                         VALUES (%s, %s, 'gates', '{}', 'done', %s, now() - interval '650 seconds', now())""",
                      job["id"], f"gates-{i}", self.db.j({"gates": {"tests": {"grupos": grupos}}}))
            estimadores.observar_passo(job, f"gates-{i}", "gates", None)
        self.assertEqual(estimadores.tempo_limite("dono/grupos", "gates", "node")["valor"], 30)  # 20 × 1,5
        self.assertEqual(estimadores.tempo_limite("dono/grupos", "gates", "recomp")["valor"], 900)
        self.assertEqual(estimadores.tempo_limite("dono/grupos", "gates", "cache")["chave"], "dono/grupos|gates")

    def test_recalcular_refaz_a_duracao_de_tasks(self):
        self.test_gates_gravam_a_duracao_de_cada_grupo()
        self.db.q("DELETE FROM nucleo_estatisticas WHERE alvo = 'duracao'")
        self.assertIsNone(estimadores.tempo_limite("dono/grupos", "gates", "node"))
        registro.recalcular_duracao(1)
        self.assertEqual(estimadores.tempo_limite("dono/grupos", "gates", "node")["valor"], 30)
        self.assertEqual(estimadores.tempo_limite("dono/grupos", "gates")["chave"], "dono/grupos|gates")

    def test_gates_de_primeira_vao_para_o_orcamento_por_nivel(self):
        for _ in range(9):
            job = self._job()
            self.db.merge_result(job["id"], {"rotas": {"code": {"nivel": "simples"}}})
            itens = [{"nome": "regras", "classe": "prefixo", "tokens": 20000}, {"nome": "job", "classe": "variavel", "tokens": 13000}]
            self.db.q("""INSERT INTO agent_runs (job_id, step, agent, outcome, input_tokens, data) VALUES
                         (%s, 'code', 'opencode', 'ok', 400000, %s), (%s, 'plan-1', 'opencode', 'ok', 5000, '{}')""",
                      job["id"], self.db.j({"blocos": {"itens": itens}}), job["id"])
            estimadores.observar_gates_de_primeira(job)
        q = estimadores.orcamento("code", "simples")
        self.assertEqual(q["chave"], "code|simples")
        # O preço do prompt (20000 × 0,1 + 13000 = 15000), não a entrada somada dos turnos (400000).
        self.assertTrue(13000 <= q["valor"] <= 18000, q)  # a faixa do histograma tem 1/8 de década
        self.assertIsNone(estimadores.orcamento("plan", "complexa"))  # o plan sem blocos não entra no orçamento
        e = registro.quantil("entrada_passo", ["plan"], 0.5)
        self.assertEqual(e[1], "plan")
        self.assertTrue(4000 <= e[0] <= 6000, e)

    def test_turnos_pelo_tamanho_do_plano_e_comparar(self):
        agora = time.time()
        for i in range(10):
            registro.observar_execucao("code", "opencode", "m", 20 + i, None, agora, plano="p16")
            registro.observar_execucao("code", "opencode", "m", 60 + i, None, agora, plano="p64")
        p16 = estimadores.teto_turnos("opencode", "m", "code", "p16")
        p64 = estimadores.teto_turnos("opencode", "m", "code", "p64")
        self.assertEqual(p16["chave"], "opencode|m|code|p16")
        self.assertLess(p16["valor"], p64["valor"])
        self.assertEqual(estimadores.teto_turnos("opencode", "m", "code", "p8")["chave"], "opencode|m|code")
        linhas = {r["estimador"]: r for r in estimadores.comparar()}
        self.assertIsNotNone(linhas["turnos:code"]["quantil"])
        self.assertIn("duracao:gates", linhas)
        self.assertEqual(linhas["orcamento:code|media"]["hoje"], 40000)
        self.assertIn("mcp:partida_s", linhas)


if __name__ == "__main__":
    unittest.main()
