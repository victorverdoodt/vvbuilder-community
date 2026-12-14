"""As travas da central do VVPost no orquestrador (central.py; pesquisa do Claude Code, C1 e C5): tetos fixos de frentes,
de tentativas e o disjuntor que só a pessoa rearma, e o que fica com a pessoa mesmo com a central autônoma. Sem banco, a
origem; com VVBUILDER_TEST_DB, as rotas:

    cd orchestrator && python3 -m unittest tests.test_central_travas
"""

import os
import unittest
from unittest import mock

from fastapi import HTTPException

from app import central

DB = os.environ.get("VVBUILDER_TEST_DB")


class Origem(unittest.TestCase):
    def test_so_a_central_e_central(self):
        for quem in ("central", "Central", "central:conversa-1"):
            self.assertTrue(central.e_central(quem), quem)
        for quem in (None, "", "painel", "vvpost-cli", "centralizado", "pessoa central"):
            self.assertFalse(central.e_central(quem), quem)
        self.assertEqual(central.origem_de("central"), "central")
        self.assertIsNone(central.origem_de("vvpost-cli"))

    def test_reservadas_so_para_a_central(self):
        with mock.patch.object(central.db, "log"):
            for acao in ("liberar", "permissao"):
                with self.assertRaises(HTTPException) as e:
                    central.reservada(acao, "central")
                self.assertEqual(e.exception.status_code, 403)
                central.reservada(acao, "painel")  # a pessoa pode


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class NoBanco(unittest.TestCase):
    def setUp(self):
        from app import db, metrics, parada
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
        db.script(metrics.SCHEMA)
        db.script(parada.SCHEMA)
        db.q("INSERT INTO repos (name) VALUES ('d/r') ON CONFLICT DO NOTHING")
        self.db = db

    def job(self, status="running", origem="central", retries=0, minutos=0):
        return self.db.one("""INSERT INTO jobs (title, issue, repo, agent, status, origem, retries, updated_at, created_at)
                              VALUES ('t', 'i', 'd/r', 'simulado', %s, %s, %s, now() - interval '1 hour' + %s * interval '1 minute',
                              now() - interval '2 hours') RETURNING id""", status, origem, retries, minutos)["id"]

    def codigo(self, fn, *a):
        with self.assertRaises(HTTPException) as e:
            fn(*a)
        return e.exception.status_code

    def test_teto_de_frentes_ao_mesmo_tempo_so_conta_as_da_central(self):
        for _ in range(central.FRENTES_SIMULTANEAS - 1):
            self.job()
        self.job(origem=None)  # da pessoa: não conta
        self.job(status="delivered")  # terminada: não conta
        central.exigir_abrir("central")
        self.job(status="awaiting_approval")
        self.assertEqual(self.codigo(central.exigir_abrir, "central"), 429)
        central.exigir_abrir("painel")  # a pessoa não tem esse teto

    def test_teto_por_hora(self):
        for _ in range(central.FRENTES_POR_HORA):
            self.db.q("INSERT INTO jobs (title, issue, repo, agent, status, origem) VALUES ('t', 'i', 'd/r', 's', 'cancelled', 'central')")
        self.assertEqual(self.codigo(central.exigir_abrir, "central"), 429)

    def test_disjuntor_abre_com_falhas_seguidas_e_so_a_pessoa_rearma(self):
        self.job(status="delivered", minutos=0)
        for i in range(central.DISJUNTOR):
            self.job(status="failed", minutos=i + 1)
        s = central.estado()
        self.assertTrue(s["disjuntor_aberto"])
        self.assertEqual(self.codigo(central.exigir_abrir, "central"), 423)
        self.assertEqual(self.codigo(central.rearmar, central.Rearme(by="central")), 403)
        central.rearmar(central.Rearme(by="painel"))
        self.assertFalse(central.estado()["disjuntor_aberto"])
        central.exigir_abrir("central")

    def test_a_pessoa_ajusta_os_tetos_e_a_central_nao(self):
        self.assertEqual(self.codigo(central.put_travas, central.Tetos(by="central", simultaneas=30)), 403)
        self.assertEqual(self.codigo(central.put_travas, central.Tetos(simultaneas=0)), 422)
        s = central.put_travas(central.Tetos(by="painel", simultaneas=1, disjuntor=1))
        self.assertEqual(s["tetos"]["simultaneas"], 1)
        self.assertEqual(s["tetos"]["por_hora"], central.FRENTES_POR_HORA)
        self.job()
        self.assertEqual(self.codigo(central.exigir_abrir, "central"), 429)
        self.job(status="failed", minutos=5)
        self.assertTrue(central.estado()["disjuntor_aberto"])
        central.put_travas(central.Tetos(padrao=True))
        self.assertEqual(central.tetos()["simultaneas"], central.FRENTES_SIMULTANEAS)

    def test_uma_entrega_no_meio_zera_a_sequencia(self):
        self.job(status="failed", minutos=1)
        self.job(status="failed", minutos=2)
        self.job(status="delivered", minutos=3)
        self.assertEqual(central.falhas_seguidas(), 0)

    def test_criar_pela_rota_grava_a_origem_e_respeita_o_teto(self):
        from app import api_jobs
        regras = {"max_fixes": 2, "require_approval": True}
        with mock.patch.object(api_jobs.conducao, "start"), mock.patch.object(api_jobs.esteira, "regras", return_value=regras), \
             mock.patch.object(api_jobs.esteira, "agente_padrao", return_value="simulado"):
            # A central abre com as quatro partes do brief (C10); sem elas, 422.
            self.assertEqual(self.codigo(api_jobs.create_job, api_jobs.JobInput(title="abc", issue="fazer", repo="d/r", origem="central")), 422)
            brief = "Objetivo: salas\nPronto quando: testes passam\nÁrea: src/salas/\nNão tocar: src/agenda/"
            r = api_jobs.create_job(api_jobs.JobInput(title="abc", issue=brief, repo="d/r", origem="central"))
            linha = self.db.one("SELECT origem, ticket, issue FROM jobs WHERE id = %s", r["id"])
            self.assertEqual((linha["origem"], linha["ticket"]), ("central", {"area": "src/salas/"}))
            # A segunda frente da central no repositório leva a primeira como irmã, com a área em comum.
            r2 = api_jobs.create_job(api_jobs.JobInput(title="def", issue=brief, repo="d/r", origem="central"))
            self.assertEqual([f["id"] for f in r2["irmas"]], [r["id"]])
            self.assertEqual(r2["sobreposicoes"], [f"#{r['id']} abc também mexe em src/salas"])
            self.assertIn("## Frentes irmãs abertas", self.db.one("SELECT issue FROM jobs WHERE id = %s", r2["id"])["issue"])
            r = api_jobs.create_job(api_jobs.JobInput(title="abc", issue="fazer", repo="d/r"))
            self.assertIsNone(self.db.one("SELECT origem FROM jobs WHERE id = %s", r["id"])["origem"])
            for _ in range(central.FRENTES_SIMULTANEAS - 2):
                self.job(status="queued")
            self.assertEqual(self.codigo(api_jobs.create_job, api_jobs.JobInput(title="abc", issue="fazer", repo="d/r", origem="central")), 429)

    def test_tentativas_da_central_por_execucao(self):
        from app import api_jobs
        jid = self.job(status="failed", retries=central.TENTATIVAS)
        self.assertEqual(self.codigo(api_jobs.retry, jid, api_jobs.RetryInput(by="central")), 429)
        jid = self.job(status="failed", retries=0)
        with mock.patch.object(api_jobs.conducao, "start"), mock.patch.object(api_jobs.parada, "reabrir") as reabrir:
            self.assertEqual(api_jobs.retry(jid, api_jobs.RetryInput(by="central")), {"ok": True})
            reabrir.assert_not_called()  # a central não reabre o disjuntor da cadeia, só a pessoa
        self.assertEqual(self.db.one("SELECT retries FROM jobs WHERE id = %s", jid)["retries"], 1)


if __name__ == "__main__":
    unittest.main()
