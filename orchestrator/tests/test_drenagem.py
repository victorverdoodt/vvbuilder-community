"""Drenagem (drenagem.py): o worker marcado não pega task nova, os passos dele terminam, o GET diz quando está vazio e o
processo novo (outro boot) volta a pegar sozinho. Contra Postgres (VVBUILDER_TEST_DB):

    cd orchestrator && python3 -m unittest discover tests
"""

import os
import unittest
from unittest import mock

DB = os.environ.get("VVBUILDER_TEST_DB")
if DB:
    os.environ["DATABASE_URL"] = DB

from app import largada  # noqa: F401
from app import extensoes, agent_keys, api_worker, clients, db, drenagem  # noqa: E402


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class Drenagem(unittest.TestCase):
    def setUp(self):
        # A largada escalonada (largada.py) segura passos iguais de propósito; aqui a fila é a de antes.
        p = mock.patch.object(largada, "LARGADA_S", 0)
        p.start()
        self.addCleanup(p.stop)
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
        from app import esteira
        esteira.init()  # repos.esteira: a regra de worker do repositório (recursos.sql_worker_do_repo)
        from app import leases
        db.script(leases.SCHEMA)
        db.q("INSERT INTO repos (name, kind) VALUES ('d/r', 'github')")
        self.patches = [mock.patch.object(api_worker, "repo_for_worker", return_value={"name": "d/r", "kind": "github"}),
                        mock.patch.object(clients, "for_worker", return_value=None),
                        mock.patch.object(agent_keys, "for_worker", return_value={}),
                        mock.patch.object(agent_keys, "a_repassar", return_value=[]),
                        mock.patch.object(extensoes, "entregas_pendentes", return_value=[])]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def heartbeat(self, nome, boot):
        return api_worker.heartbeat(api_worker.Heartbeat(name=nome, boot=boot), None)

    def task(self):
        j = db.one("INSERT INTO jobs (title, issue, repo, agent) VALUES ('t', 'i', 'd/r', 'simulado') RETURNING id")
        db.q("INSERT INTO tasks (job_id, key, step, payload) VALUES (%s, 'code', 'code', %s)", j["id"],
             db.j({"step": "code", "job": {"id": j["id"], "repo": "d/r"}}))
        return j["id"]

    def claim(self, nome):
        r = api_worker.claim(api_worker.Claim(name=nome, requeue=False), None)
        return r if isinstance(r, dict) else None

    def test_drena_termina_o_que_tem_e_o_processo_novo_volta(self):
        self.assertFalse(self.heartbeat("pc", "boot-1")["drenar"])
        self.task()
        self.assertIsNotNone(self.claim("pc"))  # um passo rodando
        self.task()
        e = drenagem.drenar("pc", drenagem.Pedido(by="script"))
        self.assertEqual((e["drenar"], e["rodando"], e["pronto"]), (True, 1, False))
        self.assertTrue(self.heartbeat("pc", "boot-1")["drenar"])
        self.assertIsNone(self.claim("pc"))  # nada novo
        db.q("UPDATE tasks SET status = 'done' WHERE status = 'running'")
        self.assertTrue(drenagem.consultar("pc")["pronto"])
        # O contêiner recriado (outro boot) pega de novo, sem desfazer a drenagem.
        self.assertFalse(self.heartbeat("pc", "boot-2")["drenar"])
        self.assertIsNotNone(self.claim("pc"))

    def test_pausa_devolve_o_passo_sem_gastar_tentativa_e_com_a_sessao(self):
        self.heartbeat("pc", "boot-1")
        jid = self.task()
        t = self.claim("pc")
        e = drenagem.drenar("pc", drenagem.Pedido(by="script", pausar=True))
        self.assertEqual((e["pausar"], e["pronto"]), (True, False))
        self.assertTrue(self.heartbeat("pc", "boot-1")["pausar"])
        api_worker.task_pausar(t["id"], drenagem.Pausa(worker="pc", sessao="ses-1"))
        row = db.one("SELECT status, attempts, payload->>'_retomar_sessao' AS s FROM tasks WHERE id = %s", t["id"])
        self.assertEqual((row["status"], row["attempts"], row["s"]), ("queued", 0, "ses-1"))
        self.assertTrue(drenagem.consultar("pc")["pronto"])
        ev = [x["text"] for x in db.q("SELECT text FROM job_events WHERE job_id = %s", jid)]
        self.assertIn("code: pausado para atualizar pc; volta para a fila e continua da sessão ses-1", ev)
        # De outro worker (lease vencido), recusado.
        from fastapi import HTTPException
        with self.assertRaises(HTTPException):
            api_worker.task_pausar(t["id"], drenagem.Pausa(worker="outro"))
        # O processo novo pega com a sessão, uma vez só; e não pausa mais.
        self.assertFalse(self.heartbeat("pc", "boot-2")["pausar"])
        volta = self.claim("pc")
        self.assertEqual((volta["id"], volta["_retomar_sessao"]), (t["id"], "ses-1"))
        self.assertIsNone(db.one("SELECT payload->>'_retomar_sessao' AS s FROM tasks WHERE id = %s", t["id"])["s"])

    def test_fixa_barra_o_passo_que_ja_estava_na_fila(self):
        # DW3, 05/11: o fix-2 do 423 estava na fila antes da drenagem fixa; o claim depois dela não o entrega.
        self.heartbeat("pc", "boot-1")
        self.task()
        drenagem.drenar("pc", drenagem.Pedido(by="script", fixa=True))
        self.assertIsNone(self.claim("pc"))
        self.heartbeat("pc", "boot-2")  # o worker recriado: a fixa continua
        self.assertIsNone(self.claim("pc"))
        e = drenagem.consultar("pc")
        self.assertEqual((e["linha"]["boot"], e["linha"]["boot_atual"], e["linha"]["autor"]), ("boot-1", "boot-2", "script"))
        self.assertTrue(e["linha"]["desde"])

    def test_pausa_guarda_os_arquivos_que_o_passo_ja_mudou(self):
        # Job 420 do DW3: a volta noutra máquina não tem a pasta; os arquivos de antes da pausa vêm no passo.
        self.heartbeat("pc", "boot-1")
        self.task()
        t = self.claim("pc")
        api_worker.task_pausar(t["id"], drenagem.Pausa(worker="pc", sessao="ses-1", arquivos=["b.py", "a.py", "a.py"]))
        volta = self.claim("pc")
        self.assertEqual(volta["_rodada_pausada"], ["a.py", "b.py"])
        # Sem arquivos, a pausa não apaga os de uma pausa anterior do mesmo passo.
        api_worker.task_pausar(t["id"], drenagem.Pausa(worker="pc"))
        self.assertEqual(self.claim("pc")["_rodada_pausada"], ["a.py", "b.py"])

    def test_heartbeat_devolve_os_sandboxes_de_jobs_terminados(self):
        rodando = self.task()
        falhou = self.task()
        db.q("UPDATE jobs SET status = 'failed' WHERE id = %s", falhou)
        db.q("UPDATE tasks SET status = 'failed' WHERE job_id = %s", falhou)
        # Terminado, mas com passo na fila (uma continuação, a release): fica.
        na_fila = self.task()
        db.q("UPDATE jobs SET status = 'delivered' WHERE id = %s", na_fila)
        r = api_worker.heartbeat(api_worker.Heartbeat(name="pc", boot="b", sandboxes=[rodando, falhou, na_fila, 99999]), None)
        self.assertEqual(r["encerrados"], [falhou])
        self.assertEqual(self.heartbeat("pc", "b")["encerrados"], [])

    def test_regressao_job_440_caso_do_benchmark_esperando_o_oracle_guarda_o_sandbox(self):
        from app import benchmark
        db.script(benchmark.SCHEMA)
        run = db.one("INSERT INTO bench_runs (conjunto, prompts, config) VALUES ('x', 'v', '{}') RETURNING id")["id"]
        entregue = self.task()
        db.q("UPDATE jobs SET status = 'delivered' WHERE id = %s", entregue)
        db.q("UPDATE tasks SET status = 'done' WHERE job_id = %s", entregue)
        db.q("INSERT INTO bench_results (run_id, caso, agent, rep, job_id, status) VALUES (%s, 'c', 'a', 1, %s, 'running')", run, entregue)
        r = api_worker.heartbeat(api_worker.Heartbeat(name="pc", boot="b", sandboxes=[entregue]), None)
        self.assertEqual(r["encerrados"], [])
        db.q("UPDATE bench_results SET status = 'done' WHERE job_id = %s", entregue)
        r = api_worker.heartbeat(api_worker.Heartbeat(name="pc", boot="b", sandboxes=[entregue]), None)
        self.assertEqual(r["encerrados"], [entregue])

    def test_heartbeat_devolve_as_pastas_de_jobs_terminados_ha_mais_que_a_retencao(self):
        def job(status: str, dias: float, delivery: dict | None = None) -> int:
            j = self.task()
            db.q("UPDATE tasks SET status = 'done' WHERE job_id = %s", j)
            db.q("UPDATE jobs SET status = %s, updated_at = now() - make_interval(secs => %s), result = %s WHERE id = %s",
                 status, dias * 86400, db.j({"delivery": delivery or {}}), j)
            return j
        velho = job("failed", 3)
        novo = job("failed", 1)
        andando = job("running", 30)
        pr_aberto = job("delivered", 5, {"pr_url": "https://github.com/d/r/pull/1"})
        pr_mergeado = job("delivered", 5, {"pr_url": "https://github.com/d/r/pull/2", "merged": True})
        pr_esquecido = job("delivered", 20, {"pr_url": "https://github.com/d/r/pull/3"})
        com_fila = job("delivered", 5)
        db.q("UPDATE tasks SET status = 'queued' WHERE job_id = %s", com_fila)
        todos = [velho, novo, andando, pr_aberto, pr_mergeado, pr_esquecido, com_fila, 99999]
        r = api_worker.heartbeat(api_worker.Heartbeat(name="pc", boot="b", pastas=todos), None)
        self.assertEqual(r["limpar_pastas"], sorted([velho, pr_mergeado, pr_esquecido]))
        with mock.patch.object(api_worker, "RETENCAO_DIAS", 0.5):
            self.assertIn(novo, api_worker.limpar_pastas(todos))
        self.assertEqual(self.heartbeat("pc", "b")["limpar_pastas"], [])

    def test_critique_pega_o_modelo_do_item_de_agora(self):
        from app import projetos
        db.script(projetos.SCHEMA)
        p = db.one("INSERT INTO projetos (repo, objetivo, agent, model, teto_usd, itens) VALUES ('d/r', 'o', 'opencode', 'deepseek/deepseek-flash', 10, %s) RETURNING id",
                   db.j([{"id": "26", "status": "rodando", "modelo_revisor": "deepseek/deepseek-v4-pro"}]))
        j = db.one("INSERT INTO jobs (title, issue, repo, agent, ticket) VALUES ('t', 'i', 'd/r', 'opencode', %s) RETURNING id",
                   db.j({"kind": "projeto", "projeto": p["id"], "item": "26", "model": "deepseek/deepseek-flash"}))
        db.q("INSERT INTO tasks (job_id, key, step, payload) VALUES (%s, 'critique', 'critique', %s)", j["id"],
             db.j({"step": "critique", "job": {"id": j["id"], "repo": "d/r"}, "reviewer": {"agent": "opencode", "model": "deepseek/deepseek-flash"}}))
        t = self.claim("pc")
        self.assertEqual(t["payload"]["reviewer"]["model"] if "payload" in t else t["reviewer"]["model"], "deepseek/deepseek-v4-pro")
        row = db.one("SELECT payload->'reviewer'->>'model' AS m FROM tasks WHERE id = %s", t["id"])
        self.assertEqual(row["m"], "deepseek/deepseek-v4-pro")

    def test_worker_antigo_sem_boot_tambem_drena(self):
        self.heartbeat("pc-794b631", None)
        self.task()
        drenagem.drenar("pc-794b631")
        self.assertIsNone(self.claim("pc-794b631"))
        drenagem.desfazer("pc-794b631")
        self.assertIsNotNone(self.claim("pc-794b631"))

    def test_drenagem_com_prazo_vence_sozinha_no_mesmo_processo(self):
        # O script que troca só o orquestrador: o worker é o mesmo boot e o DELETE do fim pode não chegar.
        self.heartbeat("pc", "boot-1")
        self.task()
        e = drenagem.drenar("pc", drenagem.Pedido(by="script", pausar=True, expira_s=600))
        self.assertTrue(e["drenar"])
        self.assertIsNotNone(e["expira_em"])
        self.assertIsNone(self.claim("pc"))
        db.q("UPDATE drenagem SET ate = now() - interval '1 second' WHERE name = 'pc'")
        e = drenagem.consultar("pc")
        self.assertEqual((e["drenar"], e["pausar"], e["expira_em"]), (False, False, None))
        self.assertFalse(self.heartbeat("pc", "boot-1")["drenar"])
        self.assertIsNotNone(self.claim("pc"))
        from pydantic import ValidationError
        with self.assertRaises(ValidationError):
            drenagem.Pedido(expira_s=5)

    def test_fixa_vale_para_o_worker_recriado_e_sobrevive_ao_script_de_troca(self):
        # DW3: o operador drenado de propósito (cota esgotada) voltou a pegar passos na troca de imagem e no reinício
        # do orquestrador (o script drena com prazo e desfaz no fim).
        self.heartbeat("pc", "boot-1")
        self.task()
        self.assertTrue(drenagem.drenar("pc", drenagem.Pedido(by="operador", fixa=True))["fixa"])
        drenagem.drenar("pc", drenagem.Pedido(by="script", pausar=True, expira_s=600))
        drenagem.desfazer("pc")
        e = drenagem.consultar("pc")
        self.assertEqual((e["drenar"], e["pausar"], e["fixa"]), (True, False, True))
        self.assertTrue(self.heartbeat("pc", "boot-2")["drenar"])  # o contêiner recriado
        self.assertIsNone(self.claim("pc"))
        db.q("UPDATE drenagem SET ate = now() - interval '1 second' WHERE name = 'pc'")
        self.assertIsNone(self.claim("pc"))
        drenagem.desfazer("pc", fixa=True)
        self.assertIsNotNone(self.claim("pc"))

    def test_drenado_solta_o_job_para_outra_maquina(self):
        # DW3, job 430: o plano rodou no operador, que foi drenado, e o código esperou 1h45 com o PC parado.
        self.heartbeat("op", "boot-1")
        self.heartbeat("pc", "boot-1")
        j = self.task()
        self.assertIsNotNone(self.claim("op"))
        db.q("UPDATE tasks SET status = 'done' WHERE job_id = %s", j)
        db.q("INSERT INTO tasks (job_id, key, step, payload) VALUES (%s, 'fix', 'fix', %s)", j,
             db.j({"step": "fix", "job": {"id": j, "repo": "d/r"}}))
        drenagem.drenar("op", drenagem.Pedido(by="script"))
        self.assertIsNone(self.claim("pc"))  # drenagem recente: a troca comum termina logo e o job fica com o disco
        db.q("UPDATE drenagem SET desde = now() - make_interval(mins => %s) WHERE name = 'op'", drenagem.SOLTA_MIN)
        r = self.claim("pc")
        self.assertEqual(r["key"], "fix")
        self.assertEqual(db.one("SELECT worker FROM jobs WHERE id = %s", j)["worker"], "pc")

    def test_drenagem_fixa_solta_o_job_na_hora(self):
        self.heartbeat("op", "boot-1")
        self.heartbeat("pc", "boot-1")
        j = self.task()
        self.assertIsNotNone(self.claim("op"))
        db.q("UPDATE tasks SET status = 'done' WHERE job_id = %s", j)
        db.q("INSERT INTO tasks (job_id, key, step, payload) VALUES (%s, 'fix', 'fix', %s)", j,
             db.j({"step": "fix", "job": {"id": j, "repo": "d/r"}}))
        drenagem.drenar("op", drenagem.Pedido(by="operador", fixa=True))
        self.assertEqual(self.claim("pc")["key"], "fix")

    def test_worker_desconhecido(self):
        from fastapi import HTTPException
        with self.assertRaises(HTTPException):
            drenagem.drenar("nao-existe")


if __name__ == "__main__":
    unittest.main()
