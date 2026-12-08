"""As visões de diagnóstico (diagnostico.py): por que o job ou o item está parado, e o tempo de cada passo com a fila
separada da execução. Contra Postgres (VVBUILDER_TEST_DB):

    cd orchestrator && python3 -m unittest discover tests
"""

import os
import unittest

DB = os.environ.get("VVBUILDER_TEST_DB")
if DB:
    os.environ["DATABASE_URL"] = DB

from app import db, diagnostico, drenagem  # noqa: E402


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class Diagnostico(unittest.TestCase):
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
        db.init()
        from app import leases, projetos
        db.script(leases.SCHEMA)
        db.script(projetos.SCHEMA)
        db.q("INSERT INTO repos (name, kind) VALUES ('d/r', 'github')")

    def worker(self, nome, disco_pouco=False):
        db.q("INSERT INTO workers (name, last_seen, info) VALUES (%s, now(), %s)", nome,
             db.j({"boot": "b1", "carga": {"disco": {"pouco": disco_pouco, "livre_gb": 3.0}}}))

    def job(self, status="running", worker=None, result=None):
        return db.one("INSERT INTO jobs (title, issue, repo, agent, status, worker, result) VALUES ('t', 'i', 'd/r', 'opencode', %s, %s, %s) RETURNING id",
                      status, worker, db.j(result or {}))["id"]

    def task(self, job_id, key, status="queued", worker=None, fila_s=0, exec_s=None, result=None):
        db.q("""INSERT INTO tasks (job_id, key, step, payload, status, worker, created_at, claimed_at, finished_at, result)
                VALUES (%s, %s, %s, '{}', %s, %s, now() - make_interval(secs => %s + coalesce(%s, 0)),
                        CASE WHEN %s::float IS NULL THEN NULL ELSE now() - make_interval(secs => %s::float) END,
                        CASE WHEN %s = 'done' THEN now() END, %s)""",
             job_id, key, key.split("-")[0], status, worker, fila_s, exec_s, exec_s, exec_s, status, db.j(result) if result else None)

    def test_tempos_separam_a_fila_da_execucao_e_mostram_os_grupos(self):
        j = self.job()
        self.task(j, "code", "done", "pc", fila_s=30, exec_s=600)
        self.task(j, "gates", "done", "pc", fila_s=5, exec_s=200,
                  result={"gates": {"tests": {"grupos": {"m1": {"ok": True, "segundos": 150}, "m2": {"ok": True, "reaproveitado": 9, "segundos": 40}}}}})
        self.task(j, "fix-1", "done", "pc", fila_s=10, exec_s=100)
        self.task(j, "fix-2", "running", "pc", fila_s=20, exec_s=50)
        d = diagnostico.job(j)
        code = d["passos"][0]
        self.assertAlmostEqual(code["fila_s"], 30, delta=2)
        self.assertAlmostEqual(code["execucao_s"], 600, delta=2)
        self.assertEqual(d["passos"][1]["grupos"]["m2"], {"segundos": 40, "ok": True, "reaproveitado": 9})
        self.assertEqual(d["por_etapa"]["fix"]["passos"], 2)
        self.assertEqual(d["motivos"][0]["codigo"], "rodando")

    def test_na_fila_sem_worker_com_drenagem_e_sem_disco(self):
        j = self.job()
        self.task(j, "critique", fila_s=60)
        self.assertEqual([m["codigo"] for m in diagnostico.job(j)["motivos"]], ["sem_worker"])
        self.worker("pc")
        drenagem.drenar("pc")
        self.assertEqual([m["codigo"] for m in diagnostico.job(j)["motivos"]], ["drenagem"])
        drenagem.desfazer("pc")
        self.worker("outro", disco_pouco=True)
        cods = [m["codigo"] for m in diagnostico.job(j)["motivos"]]
        self.assertEqual(cods, ["fila"])  # pc está apto
        db.q("DELETE FROM workers WHERE name = 'pc'")
        self.assertEqual([m["codigo"] for m in diagnostico.job(j)["motivos"]], ["disco"])

    def test_fila_conta_quem_esta_na_frente_e_a_maquina_do_job(self):
        self.worker("pc")
        outro = self.job()
        self.task(outro, "critique", fila_s=100)  # critique sai antes de code
        j = self.job(worker="pc")
        self.task(j, "code", fila_s=10)
        motivos = diagnostico.job(j)["motivos"]
        self.assertEqual([m["codigo"] for m in motivos], ["maquina", "fila"])
        self.assertEqual(motivos[1]["na_frente"], 1)

    def test_vez_aprovacao_e_terminado(self):
        j = self.job(result={"esperando_vez": {"item": "15", "desde": "2026-11-03T00:00:00Z"}})
        self.assertEqual(diagnostico.job(j)["motivos"][0]["codigo"], "vez")
        self.assertEqual(diagnostico.job(self.job("awaiting_approval"))["motivos"][0]["codigo"], "aprovacao")
        self.assertEqual(diagnostico.job(self.job("delivered"))["motivos"][0]["codigo"], "terminou")
        self.assertIsNone(diagnostico.job(99999))

    def test_itens_do_projeto(self):
        j = self.job("budget_exceeded")
        itens = [{"id": "1", "titulo": "a", "status": "feito", "depende_de": [], "tentativas": []},
                 {"id": "2", "titulo": "b", "status": "pendente", "depende_de": ["3"], "tentativas": []},
                 {"id": "3", "titulo": "c", "status": "parado", "job_id": j, "depende_de": [], "tentativas": []},
                 {"id": "4", "titulo": "d", "status": "pendente", "depende_de": ["1"], "tentativas": []}]
        p = db.one("""INSERT INTO projetos (repo, objetivo, agent, teto_usd, itens, status, paralelo) VALUES ('d/r', 'o', 'opencode', 10, %s, 'executando', 1)
                      RETURNING id""", db.j(itens))["id"]
        d = diagnostico.projeto(p)
        por = {i["id"]: [m["codigo"] for m in i["motivos"]] for i in d["itens"]}
        self.assertEqual(por, {"2": ["dependencia"], "3": ["segurado"], "4": ["vaga_projeto"]})
        db.q("UPDATE projetos SET status = 'parado', motivo = 'teto' WHERE id = %s", p)
        self.assertEqual(diagnostico.projeto(p)["itens"][2]["motivos"][0]["codigo"], "projeto")
        self.assertIsNone(diagnostico.projeto(99999))


if __name__ == "__main__":
    unittest.main()
