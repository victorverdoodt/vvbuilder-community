"""Recuperação só com prova (parada.py), item 4 dos aprendizados do Orca: o silêncio e o tempo esgotado não provam que o
agente parou, a parada sem confirmação fica desconhecida e três falhas de início na mesma cadeia abrem um disjuntor que
só a pessoa reabre. Com VVBUILDER_TEST_DB:

    cd orchestrator && python3 -m unittest tests.test_parada
"""

import os
import unittest

from fastapi import HTTPException

from app import parada

DB = os.environ.get("VVBUILDER_TEST_DB")


class Puro(unittest.TestCase):
    def test_passo_sem_os_sufixos_de_repeticao(self):
        self.assertEqual(parada.passo("code"), "code")
        self.assertEqual(parada.passo("code-c2"), "code")
        self.assertEqual(parada.passo("code-t1"), "code")
        self.assertEqual(parada.passo("fix-1-c2-t1"), "fix-1")
        self.assertEqual(parada.passo("gates-0"), "gates-0")
        self.assertEqual(parada.passo("critique"), "critique")


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class NoBanco(unittest.TestCase):
    def setUp(self):
        from app import db, leases, projetos, replicas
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
        db.q("INSERT INTO workers (name, last_seen, info) VALUES ('pc', now(), '{}')")
        self.db, self.leases = db, leases

    def job(self, status="running", ticket=None):
        return self.db.one("INSERT INTO jobs (title, issue, repo, agent, status, ticket) VALUES ('j', 'i', 'r', 'a', %s, %s) RETURNING id",
                           status, self.db.j(ticket) if ticket else None)["id"]

    def passo(self, jid, key="code", status="running", worker="pc", claimed="now()", heartbeat="now()"):
        return self.db.one(f"""INSERT INTO tasks (job_id, key, step, payload, status, worker, claimed_at, heartbeat_at)
                               VALUES (%s, %s, %s, '{{}}', %s, %s, {claimed}, {heartbeat}) RETURNING id""",
                           jid, key, parada.passo(key).split("-")[0], status, worker)["id"]

    def task(self, tid):
        return self.db.one("SELECT status, desconhecido_em, parada_confirmada_em, attempts, error FROM tasks WHERE id = %s", tid)

    def eventos(self, jid):
        return [e["text"] for e in self.db.q("SELECT text FROM job_events WHERE job_id = %s ORDER BY id", jid)]

    def sem_sinal(self, tid):
        self.db.q(f"UPDATE tasks SET heartbeat_at = now() - interval '{self.leases.LEASE_S + 5} seconds' WHERE id = %s", tid)

    # ------------------------------------------------------------ regras 1 e 2: silêncio e desconhecido

    def test_silencio_vira_desconhecido_e_o_sinal_de_volta_continua(self):
        jid = self.job()
        tid = self.passo(jid)
        self.sem_sinal(tid)
        self.assertEqual([t["id"] for t in self.leases.expire()], [tid])
        self.assertEqual(self.leases.expire(), [])  # uma vez só
        t = self.task(tid)
        self.assertEqual(t["status"], "running")
        self.assertIsNotNone(t["desconhecido_em"])
        self.assertTrue(any("estado desconhecido" in e for e in self.eventos(jid)))
        # Um ping de outro worker não prova nada; o do dono tira o passo do desconhecido.
        self.assertIsNotNone(self.leases.heartbeat(tid, "outro"))
        self.assertIsNotNone(self.task(tid)["desconhecido_em"])
        self.leases.heartbeat(tid, "pc")
        t = self.task(tid)
        self.assertEqual((t["status"], t["desconhecido_em"], t["attempts"]), ("running", None, 0))
        self.assertTrue(any("o sinal de pc voltou" in e for e in self.eventos(jid)))

    def test_desconhecido_segura_o_job_no_claim(self):
        from unittest import mock

        from app import api_worker, clients, esteira
        esteira.init()
        self.db.q("INSERT INTO repos (name, kind) VALUES ('d/r', 'github')")
        jid = self.db.one("INSERT INTO jobs (title, issue, repo, agent, worker) VALUES ('j', 'i', 'd/r', 'simulado', 'pc') "
                          "RETURNING id")["id"]
        tid = self.passo(jid)
        self.db.q("INSERT INTO tasks (job_id, key, step, payload) VALUES (%s, 'critique', 'critique', %s)", jid,
                  self.db.j({"step": "critique", "job": {"id": jid, "repo": "d/r"}}))
        self.db.q("UPDATE tasks SET desconhecido_em = now() WHERE id = %s", tid)
        self.db.q("UPDATE workers SET last_seen = now() - interval '1 hour' WHERE name = 'pc'")
        self.db.q("INSERT INTO workers (name, last_seen, info) VALUES ('outra', now(), '{}')")
        with mock.patch.object(api_worker, "repo_for_worker", return_value={"name": "d/r", "kind": "github"}), \
                mock.patch.object(clients, "for_worker", return_value=None):
            def claim():
                r = api_worker.claim(api_worker.Claim(name="outra", requeue=False), None)
                return r if isinstance(r, dict) else None
            self.assertIsNone(claim())  # a máquina do job sumiu, mas o agente dela pode estar vivo: nada do job anda
            parada.confirmar_parada(tid, parada.QuemConfirma(por="victor"))
            self.assertIsNotNone(claim())  # com a prova, outra máquina pega

    def test_maquina_viva_sem_o_passo_prova_e_devolve(self):
        jid = self.job()
        tid = self.passo(jid, claimed="now() - interval '1 hour'")
        outro = self.passo(jid, key="critique")
        self.db.q("UPDATE tasks SET desconhecido_em = now() WHERE job_id = %s", jid)
        self.assertEqual(parada.da_maquina("pc", None), [])  # sem a lista, nada se prova
        self.assertEqual([t["id"] for t in parada.da_maquina("pc", [outro])], [tid])
        t = self.task(tid)
        self.assertEqual((t["status"], t["desconhecido_em"], t["attempts"]), ("queued", None, 1))
        self.assertIsNotNone(t["parada_confirmada_em"])
        self.assertEqual(self.task(outro)["status"], "running")  # a máquina diz que ainda roda: segue desconhecido
        self.assertIsNotNone(self.task(outro)["desconhecido_em"])
        # Uma hora rodando não é falha de início.
        self.assertEqual(self.db.one("SELECT count(*) AS n FROM falhas_inicio")["n"], 0)

    def test_boot_do_worker_prova_e_o_limite_de_tentativas_vale(self):
        from app import api_worker
        jid = self.job()
        tid = self.passo(jid, claimed="now() - interval '1 hour'")
        self.db.q("UPDATE tasks SET attempts = %s WHERE id = %s", self.leases.MAX_ATTEMPTS - 1, tid)
        api_worker.requeue_worker("pc")
        t = self.task(tid)
        self.assertEqual(t["status"], "failed")
        self.assertIn("pc reiniciou no meio do passo", t["error"])

    def test_pessoa_confirma_so_o_desconhecido(self):
        jid = self.job()
        tid = self.passo(jid, claimed="now() - interval '1 hour'")
        with self.assertRaises(HTTPException) as e:
            parada.confirmar_parada(tid, parada.QuemConfirma(por="victor"))
        self.assertEqual(e.exception.status_code, 409)
        self.db.q("UPDATE tasks SET desconhecido_em = now() WHERE id = %s", tid)
        self.assertEqual([d["id"] for d in parada.listar_desconhecidos()], [tid])
        self.assertTrue(parada.confirmar_parada(tid, parada.QuemConfirma(por="victor"))["voltou_para_a_fila"])
        self.assertEqual(self.task(tid)["status"], "queued")
        self.assertTrue(any("victor confirmou que o agente parou" in e for e in self.eventos(jid)))

    def test_cancelar_pede_a_parada_e_o_worker_confirma(self):
        from app import api_worker
        jid = self.job("failed")
        tid = self.passo(jid)
        self.db.q("UPDATE tasks SET status = 'cancelled' WHERE id = %s", tid)  # o tempo esgotado ou o Cancelar
        self.assertIsNotNone(self.task(tid)["desconhecido_em"])
        with self.assertRaises(HTTPException) as e:
            parada.exigir_parados(jid)  # o Retomar não refaz o passo com o agente talvez vivo
        self.assertIn(f"POST /api/tasks/{tid}/parou", e.exception.detail)
        api_worker.task_complete(tid, api_worker.Completion(ok=False, error="cancelado", worker="pc"))
        t = self.task(tid)
        self.assertEqual((t["status"], t["desconhecido_em"]), ("cancelled", None))
        self.assertIsNotNone(t["parada_confirmada_em"])
        parada.exigir_parados(jid)  # agora pode

    def test_passo_da_fila_cancelado_nao_fica_desconhecido(self):
        jid = self.job()
        tid = self.passo(jid, status="queued", worker=None)
        self.db.q("UPDATE tasks SET status = 'cancelled' WHERE id = %s", tid)
        self.assertIsNone(self.task(tid)["desconhecido_em"])

    def test_retomar_do_painel_recusa_com_passo_desconhecido(self):
        from app import api_jobs
        jid = self.job("failed")
        tid = self.passo(jid)
        self.db.q("UPDATE tasks SET status = 'cancelled' WHERE id = %s", tid)
        with self.assertRaises(HTTPException) as e:
            api_jobs.retry(jid)
        self.assertEqual(e.exception.status_code, 409)
        self.assertEqual(self.task(tid)["status"], "cancelled")  # o passo não foi apagado

    def test_assumir_no_terminal_espera_a_prova(self):
        from app import assumir
        jid = self.job("failed")
        tid = self.passo(jid)
        self.db.q("UPDATE tasks SET status = 'cancelled' WHERE id = %s", tid)
        with self.assertRaises(HTTPException) as e:
            assumir.assumir_job(jid, None, assumir.Pessoa(por="victor"))
        self.assertIn("estado desconhecido", e.exception.detail)

    # ------------------------------------------------------------ regra 3: o disjuntor

    def falhar_rapido(self, jid, key="code", erro="infraestrutura: erro no código do worker pc (NameError: x)"):
        from app import api_worker
        tid = self.passo(jid, key=key, claimed="now() - interval '20 seconds'")
        api_worker.task_complete(tid, api_worker.Completion(ok=False, error=erro, worker="pc"))
        return tid

    def test_tres_falhas_de_inicio_abrem_o_disjuntor(self):
        jid = self.job()
        self.falhar_rapido(jid, "code")
        self.falhar_rapido(jid, "code-c2")
        self.assertIsNone(parada.aberto(jid))
        fila = self.passo(jid, key="code-t1", status="queued", worker=None)
        self.falhar_rapido(jid, "code-c3")
        d = parada.aberto(jid)
        self.assertEqual((d["cadeia"], d["key"], d["falhas"]), (f"job-{jid}", "code", 3))
        t = self.task(fila)
        self.assertEqual(t["status"], "failed")  # o que esperava na fila não roda
        self.assertIn("disjuntor aberto", t["error"])
        self.assertEqual(self.db.one("SELECT result FROM jobs WHERE id = %s", jid)["result"]["disjuntor"]["falhas"], 3)
        from app import graph
        with self.assertRaises(graph.StepFailed):
            parada.exigir_fechado(jid, "code")
        from app import api_jobs
        with self.assertRaises(HTTPException):
            api_jobs.retomar_automatico(jid)  # o job parado não reabre
        self.assertIsNotNone(parada.aberto(jid))

    def test_o_que_nao_e_falha_de_inicio_nao_conta(self):
        from app import api_worker
        jid = self.job()
        for k in range(3):
            self.falhar_rapido(jid, f"code-c{k + 2}", erro="429 rate limit: quota exceeded")  # a cota é do provedor
            self.falhar_rapido(jid, f"fix-{k}", erro="AssertionError no teste do job")  # o código do job
            tid = self.passo(jid, key=f"plan-{k}", claimed="now() - interval '1 hour'")  # passou da janela
            api_worker.task_complete(tid, api_worker.Completion(ok=False, error="infraestrutura: x", worker="pc"))
        self.assertEqual(self.db.one("SELECT count(*) AS n FROM falhas_inicio")["n"], 0)
        self.assertIsNone(parada.aberto(jid))

    def test_morte_logo_depois_do_claim_conta_e_a_cadeia_e_o_item(self):
        from app import api_worker
        ticket = {"kind": "projeto", "projeto": 5, "item": "12", "external_id": "projeto-5-12"}
        jobs = [self.job(ticket=ticket) for _ in range(3)]
        for jid in jobs:  # três tentativas do item, de job em job: a mesma cadeia
            self.passo(jid, claimed="now() - interval '10 seconds'")
            api_worker.requeue_worker("pc")
        d = parada.aberto(jobs[-1])
        self.assertEqual((d["cadeia"], d["falhas"]), ("projeto-5-12", 3))
        self.assertEqual(parada.aberto(jobs[0])["id"], d["id"])
        self.assertEqual(self.db.one("SELECT count(*) AS n FROM tasks WHERE job_id = %s AND status = 'queued'", jobs[-1])["n"], 0)
        outro = self.job(ticket={**ticket, "item": "13", "external_id": "projeto-5-13"})
        self.assertIsNone(parada.aberto(outro))
        self.assertEqual([r["cadeia"] for r in parada.reabrir_projeto(5, "o Retomar do projeto")], ["projeto-5-12"])
        self.assertIsNone(parada.aberto(jobs[-1]))

    def test_so_a_pessoa_reabre_e_a_contagem_recomeca(self):
        jid = self.job()
        for k in ("code", "code-c2", "code-c3"):
            self.falhar_rapido(jid, k)
        d = parada.aberto(jid)
        self.assertEqual(parada.listar_disjuntores()[0]["id"], d["id"])
        r = parada.reabrir_disjuntor(d["id"], parada.QuemConfirma(por="victor"))
        self.assertEqual(r["cadeia"], f"job-{jid}")
        with self.assertRaises(HTTPException):
            parada.reabrir_disjuntor(d["id"])
        self.assertIsNone(parada.aberto(jid))
        self.falhar_rapido(jid, "code-c4")
        self.falhar_rapido(jid, "code-c5")
        self.assertIsNone(parada.aberto(jid))  # as falhas antes da reabertura não contam
        self.falhar_rapido(jid, "code-c6")
        self.assertIsNotNone(parada.aberto(jid))
        self.assertEqual(len(parada.listar_disjuntores(todos=True)), 2)

    def test_o_retomar_do_painel_reabre(self):
        from unittest import mock

        from app import api_jobs, conducao, metrics, projetos
        self.db.script(metrics.SCHEMA)
        jid = self.job("failed")
        for k in ("code", "code-c2", "code-c3"):
            self.falhar_rapido(jid, k)
        self.assertIsNotNone(parada.aberto(jid))
        with mock.patch.object(conducao, "start") as start, mock.patch.object(projetos, "adotar", return_value=None):
            with self.assertRaises(HTTPException):
                api_jobs.retomar_automatico(jid)
            start.assert_not_called()
            api_jobs.retry(jid)
            start.assert_called_once()
        self.assertIsNone(parada.aberto(jid))
        self.assertEqual(parada.listar_disjuntores(todos=True)[0]["reaberto_por"], "o Retomar do job no painel")

    def test_claim_com_credencial_quebrada_conta(self):
        jid = self.job()
        for _ in range(3):
            parada.falha_de_inicio(jid, "plan", "pc", "credencial do repositório no claim: 401")
        self.assertEqual(parada.aberto(jid)["key"], "plan")


if __name__ == "__main__":
    unittest.main()
