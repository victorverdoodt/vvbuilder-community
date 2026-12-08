"""A pausa de um job só, aguardando a nota do gerente (espera_nota.py). DW3, 05/11: o fix-22 do 423 rodou vazio esperando
o mapa do gerente (US$ 0,18, 9 turnos). Com VVBUILDER_TEST_DB:

    cd orchestrator && python3 -m unittest tests.test_espera_nota
"""

import os
import unittest
from unittest import mock

from app import budget, espera_nota

DB = os.environ.get("VVBUILDER_TEST_DB")


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class EsperaNota(unittest.TestCase):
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
        from app import decisoes, notas_gerente, observability
        db.script(decisoes.SCHEMA)
        db.script(observability.SCHEMA)
        notas_gerente.init()
        budget.init(lambda job_id: None)
        self.db, self.notas = db, notas_gerente

    def job(self):
        return self.db.one("INSERT INTO jobs (title, issue, repo, agent, status) VALUES ('t', 'i', 'dw3', 'a', 'running') RETURNING id")["id"]

    def task(self, jid, key, step, status="running"):
        self.db.q("INSERT INTO tasks (job_id, key, step, payload, status) VALUES (%s, %s, %s, '{}', %s)", jid, key, step, status)

    def test_o_proximo_passo_de_agente_espera_e_a_nota_retoma(self):
        a, b = self.job(), self.job()
        espera_nota.esperar(a, espera_nota.Esperar(by="victor", agora=False))
        with self.assertRaises(budget.Stopped):
            budget.check({"id": a}, "fix-22", "fix")
        self.assertEqual(self.db.one("SELECT status FROM jobs WHERE id = %s", a)["status"], "paused")
        self.assertEqual(budget.check({"id": b}, "fix-3", "fix")["limits"]["max_turns"], 80)  # o outro job segue
        self.assertEqual(budget.check({"id": a}, "gates-22", "gates"), {})  # os gates não gastam com modelo
        with mock.patch.object(budget, "_resume") as volta:
            self.notas.adicionar(a, "o mapa: a troca está em 0x80A1", "victor")
        volta.assert_called_once_with(a)
        self.assertEqual(self.db.one("SELECT status FROM jobs WHERE id = %s", a)["status"], "running")
        self.assertIsNone(espera_nota.motivo(a))

    def test_agora_para_o_passo_em_curso_so_daquele_job(self):
        a, b = self.job(), self.job()
        self.task(a, "fix-22", "fix")
        self.task(a, "gates-21", "gates", "done")
        self.task(b, "fix-3", "fix")
        r = espera_nota.esperar(a, espera_nota.Esperar(by="victor"))  # o padrão para o que já roda
        self.assertEqual(r["parados"], ["fix-22"])
        st = {x["key"]: x["status"] for x in self.db.q("SELECT key, status FROM tasks")}
        self.assertEqual(st, {"fix-22": "cancelled", "gates-21": "done", "fix-3": "running"})
        self.assertEqual(self.db.one("SELECT status FROM jobs WHERE id = %s", a)["status"], "paused")

    def test_soltar_sem_nota(self):
        a = self.job()
        espera_nota.esperar(a, espera_nota.Esperar())
        self.assertTrue(espera_nota.liberar(a)["soltou"])
        self.assertEqual(budget.check({"id": a}, "fix-1", "fix")["limits"]["max_turns"], 80)
        self.assertFalse(espera_nota.liberar(a)["soltou"])

    def test_o_botao_geral_nao_solta_quem_espera_a_nota(self):
        a = self.job()
        espera_nota.esperar(a, espera_nota.Esperar())
        self.db.q("UPDATE jobs SET status = 'paused' WHERE id = %s", a)
        with mock.patch.object(budget, "_resume") as volta:
            budget.pause(budget.PauseInput(paused=False))
        volta.assert_not_called()

    def test_a_espera_da_esteira_vence_e_a_nota_dela_entra(self):
        a, b = self.job(), self.job()
        espera_nota.esperar(a, espera_nota.Esperar(by="o teto de 6 rodadas de correção", agora=False, auto="meça o tempo"))
        espera_nota.esperar(b, espera_nota.Esperar(by="victor", agora=False))  # quem pediu é quem escreve: não vence
        self.assertIn("(Brasília), a esteira escreve a dela", espera_nota.motivo(a))
        self.assertEqual(espera_nota.vencidas(), [])  # ainda no prazo
        self.db.q("""UPDATE jobs SET status = 'paused', updated_at = now() - interval '2 hours',
                     result = jsonb_set(result, '{esperar_nota,desde}', to_jsonb(extract(epoch FROM now()) - %s))""",
                  espera_nota.PRAZO_S + 5)
        with mock.patch.object(budget, "_resume") as volta:
            self.assertEqual(espera_nota.vencidas(), [a])
        volta.assert_called_once_with(a)
        nota = self.db.one("SELECT autor, texto FROM notas_gerente WHERE job_id = %s", a)
        self.assertEqual(nota["texto"], "meça o tempo")
        self.assertTrue(nota["autor"].startswith("esteira"))
        self.assertIsNone(espera_nota.motivo(a))
        self.assertIsNotNone(espera_nota.motivo(b))
        self.assertEqual(espera_nota.vencidas(), [])  # a nota já entrou: não repete

    def test_a_espera_do_teto_de_antes_do_auto_tambem_vence(self):
        a = self.job()
        self.db.merge_result(a, {"esperar_nota": {"by": "o teto de 6 rodadas de correção"}})  # como o 471 ficou
        self.db.q("UPDATE jobs SET status = 'paused', updated_at = now() - interval '2 hours' WHERE id = %s", a)
        with mock.patch.object(budget, "_resume"):
            self.assertEqual(espera_nota.vencidas(), [a])
        self.assertIn("Nota automática", self.db.one("SELECT texto FROM notas_gerente WHERE job_id = %s", a)["texto"])


if __name__ == "__main__":
    unittest.main()
