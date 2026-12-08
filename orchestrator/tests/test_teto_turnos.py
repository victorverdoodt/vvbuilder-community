"""O teto de turnos que se ajusta sozinho (teto_turnos.py): o passo que bate no teto roda de novo com teto maior em vez
de parar o job, e o fator do modelo sobe e desce com o que aconteceu (benchmark de 07/11, rodada 8: os casos do MiniMax
barrados com 23 e 38 turnos contra tetos de 21 e 36).

    VVBUILDER_TEST_DB=postgresql://... python3 -m unittest tests.test_teto_turnos
"""

import os
import unittest
from unittest import mock

from app import db, graph, teto_turnos

DB = os.environ.get("VVBUILDER_TEST_DB")
JOB = {"id": 5, "title": "t", "issue": "i", "repo": "r", "agent": "opencode"}
ERRO = "limite: 23 turnos, acima do teto de 21 por execução"


class Erro(unittest.TestCase):
    def test_so_o_teto_de_turnos(self):
        self.assertTrue(teto_turnos.e_teto(ERRO))
        self.assertTrue(teto_turnos.e_teto("limite: o Claude Code parou no teto de 80 turnos por execução"))
        self.assertFalse(teto_turnos.e_teto("limite: US$ 2.10 gastos, acima dos US$ 2.00 que restavam do orçamento"))
        self.assertFalse(teto_turnos.e_teto("espiral: 12 leituras do mesmo arquivo"))
        self.assertFalse(teto_turnos.e_teto(None))


class Retomada(unittest.TestCase):
    """graph.dispatch: o passo que bate no teto roda de novo, com a nota, até RETOMADAS vezes."""

    def rodar(self, efeitos):
        chamadas = []

        def rota(job, k, step, extra, timeout_s, nivel):
            chamadas.append((k, dict(extra)))
            e = efeitos[len(chamadas) - 1]
            if isinstance(e, Exception):
                raise e
            return e

        with mock.patch.object(graph, "_dispatch_rota", side_effect=rota), mock.patch.object(graph.db, "event"), \
             mock.patch.object(graph.budget, "step_failed", return_value=True) as parou:
            try:
                r = graph.dispatch(JOB, "code", "code", {"prompt": "faça", "resume": "s1"})
            except graph.Cancelled:
                r = "parou"
        return r, chamadas, parou

    def test_regressao_rodada_8_bate_no_teto_e_termina_na_retomada(self):
        r, chamadas, parou = self.rodar([teto_turnos.TetoDeTurnos("code", ERRO), {"ok": 1}])
        self.assertEqual(r, {"ok": 1})
        self.assertEqual([k for k, _ in chamadas], ["code", "code-t1"])
        self.assertIn(teto_turnos.NOTA, chamadas[1][1]["prompt"])
        self.assertIsNone(chamadas[1][1]["resume"])
        parou.assert_not_called()

    def test_depois_das_retomadas_para_como_antes(self):
        bate = [teto_turnos.TetoDeTurnos(k, ERRO) for k in ("code", "code-t1", "code-t2")]
        r, chamadas, parou = self.rodar(bate)
        self.assertEqual(r, "parou")
        self.assertEqual([k for k, _ in chamadas], ["code", "code-t1", "code-t2"])
        self.assertEqual(chamadas[2][1]["prompt"].count(teto_turnos.NOTA), 1)
        parou.assert_called_once_with(5, "code-t2", ERRO)


class Passo(unittest.TestCase):
    """graph._dispatch: o erro de teto de turnos do worker sobe o fator e vira TetoDeTurnos; o de custo para o job."""

    def rodar(self, erro):
        def one(sql, *a):
            if "FROM tasks" in sql:
                return {"status": "failed", "result": None, "error": erro}
            return {"status": "running", "ticket": {}}

        espera = mock.Mock()
        with mock.patch.object(graph.db, "one", side_effect=one), mock.patch.object(graph.db, "q"), \
             mock.patch.object(graph.db, "set_job"), mock.patch.object(graph.db, "event"), \
             mock.patch.object(graph, "extra_do_passo", return_value=({"model": "minimax"}, {"limits": {"max_turns": 21}})), \
             mock.patch.object(graph.cotas, "do_passo"), mock.patch.object(graph.budget, "step_failed", return_value=True) as parou, \
             mock.patch.object(teto_turnos, "bateu", return_value=1.5) as bateu, \
             mock.patch.object(graph.replicas, "task_waiter") as w, mock.patch.object(graph.replicas, "lost", return_value=False):
            w.return_value.__enter__.return_value = espera
            self.parou, self.bateu = parou, bateu
            graph._dispatch(JOB, "code", "code", {}, 3600)

    def test_teto_de_turnos_sobe_o_fator(self):
        with self.assertRaises(teto_turnos.TetoDeTurnos):
            self.rodar(ERRO)
        self.bateu.assert_called_once_with("opencode", "minimax", "code")
        self.parou.assert_not_called()

    def test_teto_de_custo_para_o_job(self):
        with self.assertRaises(graph.Cancelled):
            self.rodar("limite: US$ 2.10 gastos, acima dos US$ 2.00 que restavam do orçamento")
        self.bateu.assert_not_called()


class RevisorLeve(unittest.TestCase):
    """Vídeo, job 530 (10/11): o fator do MiniMax chegou a 4, e a revisão enxuta parava nos 12 turnos dela nas 3 tentativas."""

    def payload(self, extra, fator):
        from app import projetos
        eventos = []
        with mock.patch.object(graph.esteira, "aplicar_perfil", side_effect=lambda j, s, e: ({"model": "minimax"}, e)), \
             mock.patch.object(projetos, "modelo_do_item", return_value=None), \
             mock.patch.object(graph.mecanismos, "do_job", return_value={}), \
             mock.patch("app.grafo_despacho.budget.check", return_value={}), \
             mock.patch("app.grafo_despacho.esteira_nova.ligada", return_value=False), \
             mock.patch("app.grafo_despacho.notas_gerente.do_job", return_value=None), \
             mock.patch("app.grafo_despacho.estimadores.teto_turnos", return_value=None), \
             mock.patch.object(graph, "notas_do_item", return_value=None), mock.patch.object(graph.db, "one", return_value={}), \
             mock.patch.object(graph.db, "event", side_effect=lambda j, k, t, *a: eventos.append(t)), \
             mock.patch.object(teto_turnos, "fator", return_value=fator):
            return graph.extra_do_passo(JOB, {}, "critique-1", "critique", extra, nova=True)[1], eventos

    def test_o_fator_aprendido_sobe_o_teto_da_revisao_leve(self):
        out, eventos = self.payload({"limits": {"max_turns": 40}, "revisor_leve_turnos": 12, "leve_forcado": True}, 4.0)
        self.assertEqual(out["revisor_leve_turnos"], 48)
        self.assertEqual(out["limits"]["max_turns"], 160)
        self.assertTrue(any("48 na revisão leve" in t for t in eventos))

    def test_sem_limits_o_teto_da_leve_sobe_igual(self):
        out, _ = self.payload({"revisor_leve_turnos": 12}, 1.5)
        self.assertEqual(out["revisor_leve_turnos"], 18)
        self.assertNotIn("limits", out)

    def test_fator_1_nao_muda(self):
        out, eventos = self.payload({"limits": {"max_turns": 40}, "revisor_leve_turnos": 12}, 1.0)
        self.assertEqual((out["revisor_leve_turnos"], out["limits"]["max_turns"]), (12, 40))
        self.assertFalse(any("aprendeu" in t for t in eventos))


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class Fator(unittest.TestCase):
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
        teto_turnos.init()

    def test_sobe_quando_bate_e_desce_devagar_quando_cabe(self):
        self.assertEqual(teto_turnos.fator("opencode", "minimax", "code"), 1.0)
        self.assertAlmostEqual(teto_turnos.bateu("opencode", "minimax", "code-t1"), 1.5)
        self.assertAlmostEqual(teto_turnos.bateu("opencode", "minimax", "code"), 2.25)
        # Outro modelo e outro passo não mudam.
        self.assertEqual(teto_turnos.fator("opencode", "nemotron", "code"), 1.0)
        self.assertEqual(teto_turnos.fator("opencode", "minimax", "fix"), 1.0)
        limits, f = teto_turnos.aplicar({"max_turns": 21, "budget_usd": 1.0}, "opencode", "minimax", "code")
        self.assertEqual(limits, {"max_turns": 48, "budget_usd": 1.0})
        teto_turnos.dentro("opencode", "minimax", "code")
        self.assertAlmostEqual(teto_turnos.fator("opencode", "minimax", "code"), 2.25 * teto_turnos.FATOR_DESCE, places=4)
        for _ in range(200):
            teto_turnos.dentro("opencode", "minimax", "code")
        self.assertEqual(teto_turnos.fator("opencode", "minimax", "code"), 1.0)

    def test_teto_do_fator(self):
        for _ in range(10):
            f = teto_turnos.bateu("opencode", "minimax", "code")
        self.assertAlmostEqual(f, teto_turnos.FATOR_MAX)


if __name__ == "__main__":
    unittest.main()
