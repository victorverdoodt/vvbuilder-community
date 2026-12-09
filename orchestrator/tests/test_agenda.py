"""Jobs agendados (agenda.py), item 5 dos aprendizados do Orca: a expressão cron, o disparo pela entrada de tickets e as
regras da recuperação só com prova (o disjuntor e o estado desconhecido seguram o disparo). Com VVBUILDER_TEST_DB:

    cd orchestrator && python3 -m unittest tests.test_agenda
"""

import os
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException

from app import agenda, parada

DB = os.environ.get("VVBUILDER_TEST_DB")
UTC = timezone.utc


def utc(*a):
    return datetime(*a, tzinfo=UTC)


class Cron(unittest.TestCase):
    def test_noite_em_brasilia(self):
        # 03:00 em São Paulo é 06:00 UTC.
        self.assertEqual(agenda.proxima("0 3 * * *", utc(2026, 12, 9, 5, 0)), utc(2026, 12, 9, 6, 0))
        self.assertEqual(agenda.proxima("0 3 * * *", utc(2026, 12, 9, 6, 0)), utc(2026, 12, 10, 6, 0))  # estritamente depois
        self.assertEqual(agenda.proxima("@nightly", utc(2026, 12, 9, 5, 0)), utc(2026, 12, 9, 6, 0))
        self.assertEqual(agenda.proxima("0 3 * * *", utc(2026, 12, 9, 5, 0), "UTC"), utc(2026, 12, 10, 3, 0))

    def test_passos_listas_e_faixas(self):
        self.assertEqual(agenda.proximas("*/20 * * * *", utc(2026, 12, 9, 10, 5), "UTC"),
                         [utc(2026, 12, 9, 10, 20), utc(2026, 12, 9, 10, 40), utc(2026, 12, 9, 11, 0)])
        # Dia útil: 12/12/2026 é sábado; a próxima volta de sexta 11/12 depois das 9h é segunda 14/12.
        self.assertEqual(agenda.proxima("0 9 * * 1-5", utc(2026, 12, 11, 10, 0), "UTC"), utc(2026, 12, 14, 9, 0))
        self.assertEqual(agenda.proxima("30 8,18 * * *", utc(2026, 12, 9, 9, 0), "UTC"), utc(2026, 12, 9, 18, 30))

    def test_domingo_e_7_e_dia_do_mes_ou_semana(self):
        self.assertEqual(agenda.proxima("0 0 * * 7", utc(2026, 12, 9), "UTC"), utc(2026, 12, 13))
        # Dia 1 OU segunda: de 09/12 (quarta), a primeira é segunda 14/12.
        self.assertEqual(agenda.proxima("0 0 1 * 1", utc(2026, 12, 9), "UTC"), utc(2026, 12, 14))
        self.assertEqual(agenda.proxima("0 0 29 2 *", utc(2026, 12, 9), "UTC"), utc(2028, 2, 29))

    def test_expressao_invalida_diz_o_campo(self):
        for expr, trecho in (("0 3 * *", "cinco campos"), ("61 * * * *", "minuto"), ("0 25 * * *", "hora"),
                             ("0 0 * 13 *", "mês"), ("x * * * *", "minuto"), ("*/0 * * * *", "passo"), ("0 0 31 2 *", "cinco anos")):
            with self.assertRaises(ValueError) as e:
                agenda.proxima(expr, utc(2026, 12, 9), "UTC")
            self.assertIn(trecho, str(e.exception))
        with self.assertRaises(ValueError):
            agenda.fuso("Marte/Olimpo")

    def test_slot_no_fuso_da_agenda(self):
        self.assertEqual(agenda.slot(utc(2026, 12, 9, 6, 0), None), "2026-12-09T03:00")


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class NoBanco(unittest.TestCase):
    def setUp(self):
        from app import db, esteira, leases, projetos, replicas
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
        db.script(leases.SCHEMA)
        db.script(replicas.SCHEMA)
        db.script(projetos.SCHEMA)
        db.script(esteira.SCHEMA)
        db.script(agenda.SCHEMA)
        db.q("INSERT INTO workers (name, last_seen, info) VALUES ('pc', now(), '{}')")
        self.repo = db.one("INSERT INTO repos (name, kind) VALUES ('app', 'local') RETURNING id")["id"]
        self.db, self.iniciados = db, []

    def start(self, job_id):
        self.iniciados.append(job_id)

    def criar(self, cron="0 3 * * *", **kw):
        return agenda.criar_agenda(agenda.AgendaInput(repo_id=self.repo, nome="Dependências", cron=cron,
                                               prompt="Atualize as dependências.", **kw))

    def vencer(self, aid, quando):
        self.db.q("UPDATE ticket_sources SET config = config || %s WHERE id = %s", self.db.j({"proxima": quando.isoformat()}), aid)

    def job(self, jid, status):
        self.db.q("UPDATE jobs SET status = %s WHERE id = %s", status, jid)

    def test_cria_o_job_pela_entrada_de_tickets_uma_vez(self):
        a = self.criar(labels=["vvbuilder:simples"])
        self.assertIsNotNone(a["proxima"])
        self.assertEqual(agenda.tick(self.start), [])  # ainda não venceu
        self.vencer(a["id"], utc(2026, 12, 9, 6, 0))
        agora = utc(2026, 12, 9, 6, 0, 20)
        [r] = agenda.tick(self.start, agora)
        self.assertEqual(r["slot"], "2026-12-09T03:00")
        j = self.db.one("SELECT id, title, issue, repo, ticket FROM jobs WHERE id = %s", r["job_id"])
        self.assertEqual(self.iniciados, [j["id"]])
        self.assertEqual(j["repo"], "app")
        self.assertIn("Atualize as dependências.", j["issue"])
        self.assertEqual(j["ticket"]["kind"], "agenda")
        self.assertEqual(j["ticket"]["source_id"], a["id"])
        self.assertEqual(j["ticket"]["external_id"], "agenda:2026-12-09T03:00")
        self.assertEqual(j["ticket"]["labels"], ["vvbuilder:simples"])
        self.assertEqual(parada.cadeia(j["id"]), f"agenda-{a['id']}")
        # A próxima volta passou para amanhã; a mesma volta não cria outro job.
        self.assertEqual(agenda._vista(agenda._uma(a["id"]))["proxima"], utc(2026, 12, 10, 6, 0).isoformat())
        self.assertEqual(agenda.disparar(agenda._uma(a["id"]), utc(2026, 12, 9, 6, 0), self.start)["repetido"], True)
        self.assertEqual(self.db.one("SELECT count(*) AS n FROM jobs")["n"], 1)

    def test_voltas_perdidas_viram_um_disparo(self):
        a = self.criar(cron="0 * * * *")
        self.vencer(a["id"], utc(2026, 12, 9, 1, 0))
        feitos = agenda.tick(self.start, utc(2026, 12, 9, 7, 30))  # seis horas fora do ar
        self.assertEqual(len(feitos), 1)
        self.assertEqual(agenda.tick(self.start, utc(2026, 12, 9, 7, 31)), [])
        self.assertEqual(agenda._uma(a["id"])["config"]["proxima"], utc(2026, 12, 9, 8, 0).isoformat())

    def test_nao_sobrepoe_o_anterior(self):
        a = self.criar(cron="0 * * * *")
        self.vencer(a["id"], utc(2026, 12, 9, 1, 0))
        [r1] = agenda.tick(self.start, utc(2026, 12, 9, 1, 0))
        self.job(r1["job_id"], "running")
        self.vencer(a["id"], utc(2026, 12, 9, 2, 0))
        [r2] = agenda.tick(self.start, utc(2026, 12, 9, 2, 0))
        self.assertIn(f"job #{r1['job_id']}", r2["pulado"])
        self.job(r1["job_id"], "delivered")
        self.vencer(a["id"], utc(2026, 12, 9, 3, 0))
        [r3] = agenda.tick(self.start, utc(2026, 12, 9, 3, 0))
        self.assertIsNotNone(r3.get("job_id"))
        hist = agenda.disparos_agenda(a["id"])
        self.assertEqual([d["slot"] for d in hist], ["2026-12-09T00:00", "2026-12-08T23:00", "2026-12-08T22:00"])
        self.assertIsNotNone(hist[1]["pulado"])

    def test_estado_desconhecido_segura_o_disparo(self):
        a = self.criar(cron="0 * * * *")
        self.vencer(a["id"], utc(2026, 12, 9, 1, 0))
        [r1] = agenda.tick(self.start, utc(2026, 12, 9, 1, 0))
        # O job foi cancelado, mas a parada do passo que rodava não foi confirmada.
        t = self.db.one("""INSERT INTO tasks (job_id, key, step, payload, status, worker, claimed_at)
                           VALUES (%s, 'code', 'code', '{}', 'running', 'pc', now()) RETURNING id""", r1["job_id"])["id"]
        self.db.q("UPDATE tasks SET status = 'cancelled' WHERE id = %s", t)
        self.job(r1["job_id"], "cancelled")
        self.vencer(a["id"], utc(2026, 12, 9, 2, 0))
        [r2] = agenda.tick(self.start, utc(2026, 12, 9, 2, 0))
        self.assertIn("estado desconhecido", r2["pulado"])
        self.assertIn(f"/api/tasks/{t}/parou", r2["pulado"])
        with self.assertRaises(HTTPException) as e:
            agenda.disparar_agenda(a["id"])
        self.assertEqual(e.exception.status_code, 409)
        parada.confirmar_parada(t)  # a pessoa confirma
        self.vencer(a["id"], utc(2026, 12, 9, 3, 0))
        [r3] = agenda.tick(self.start, utc(2026, 12, 9, 3, 0))
        self.assertIsNotNone(r3.get("job_id"))

    def test_disjuntor_da_agenda_segura_ate_a_pessoa_reabrir(self):
        a = self.criar(cron="0 * * * *")
        jobs = []
        for h in (1, 2, 3):  # três disparos seguidos que não conseguem começar: a cadeia é a agenda, não o job
            self.vencer(a["id"], utc(2026, 12, 9, h, 0))
            [r] = agenda.tick(self.start, utc(2026, 12, 9, h, 0))
            jobs.append(r["job_id"])
            aberto = parada.falha_de_inicio(r["job_id"], "code", "pc", "infraestrutura: o clone falhou")
            self.job(r["job_id"], "failed")
        self.assertIsNotNone(aberto)
        self.assertEqual(aberto["cadeia"], f"agenda-{a['id']}")
        self.assertIsNotNone(agenda._vista(agenda._uma(a["id"]))["disjuntor"])
        self.vencer(a["id"], utc(2026, 12, 9, 4, 0))
        [r] = agenda.tick(self.start, utc(2026, 12, 9, 4, 0))
        self.assertIn("disjuntor aberto", r["pulado"])
        parada.reabrir_disjuntor(aberto["id"])
        self.vencer(a["id"], utc(2026, 12, 9, 5, 0))
        [r] = agenda.tick(self.start, utc(2026, 12, 9, 5, 0))
        self.assertIsNotNone(r.get("job_id"))

    def test_api_valida_desliga_e_apaga(self):
        with self.assertRaises(HTTPException) as e:
            self.criar(cron="0 3 * *")
        self.assertEqual(e.exception.status_code, 400)
        a = self.criar()
        self.assertEqual([x["id"] for x in agenda.listar_agendas()], [a["id"]])
        off = agenda.mudar_agenda(a["id"], agenda.AgendaPatch(enabled=False))
        self.assertIsNone(off["proxima"])
        self.vencer(a["id"], utc(2026, 1, 1))
        self.assertEqual(agenda.tick(self.start), [])  # desligada não dispara
        on = agenda.mudar_agenda(a["id"], agenda.AgendaPatch(enabled=True))
        self.assertGreater(datetime.fromisoformat(on["proxima"]), datetime.now(UTC))  # ligar não dispara o que venceu
        mudou = agenda.mudar_agenda(a["id"], agenda.AgendaPatch(cron="0 4 * * 6", fuso="UTC"))
        self.assertEqual(datetime.fromisoformat(mudou["proxima"]).weekday(), 5)
        with mock.patch("app.conducao.start", lambda job_id, _: self.start(job_id)):
            r = agenda.disparar_agenda(a["id"])
        self.assertIsNotNone(r["job_id"])
        self.job(r["job_id"], "delivered")
        agenda.apagar_agenda(a["id"])
        self.assertEqual(agenda.listar_agendas(), [])
        self.assertTrue(self.db.one("SELECT ticket FROM jobs WHERE id = %s", r["job_id"])["ticket"]["agenda_apagada"])
        with self.assertRaises(HTTPException):
            agenda.disparos_agenda(a["id"])

    def test_modelos_tem_cron_valido_e_nao_pulam_teste(self):
        for m in agenda.modelos_agenda():
            agenda.proxima(m["cron"], datetime.now(UTC))
        self.assertIn("Nunca pule", next(m for m in agenda.MODELOS if m["id"] == "testes-instaveis")["prompt"])


if __name__ == "__main__":
    unittest.main()
