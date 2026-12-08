"""A rodada do SWE-bench de ponta a ponta contra Postgres (VVBUILDER_TEST_DB): importar, criar a rodada, o job terminar,
a predição ficar à espera da nota, o braço puro (um job do OpenCode só com o Coder), a nota do harness voltar e o export sair com tudo inteiro.
O worker é simulado (a tabela tasks é respondida à mão); o grafo não roda."""

import os
import unittest

from app import benchmark, benchmark_swe as swe

DB = os.environ.get("VVBUILDER_TEST_DB")
BASE = "b" * 40
IID = "psf__requests-1234"


@unittest.skipUnless(DB, "sem VVBUILDER_TEST_DB")
class Rodada(unittest.TestCase):
    def setUp(self):
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool
        from app import db
        self.db = db
        if db.DATABASE_URL != DB or db.pool.closed:
            db.DATABASE_URL = DB
            db.pool = ConnectionPool(DB, min_size=1, max_size=5, open=False, kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row})
        if db.pool.closed:
            db.pool.open(wait=True)
        with db.pool.connection() as c:
            c.execute("DROP SCHEMA public CASCADE")
            c.execute("CREATE SCHEMA public")
        db.init()
        from app import observability
        db.script(observability.SCHEMA)
        db.script(benchmark.SCHEMA)
        swe.init()
        self._start = benchmark._start
        benchmark._start = None  # o job nasce, mas o grafo não anda: o teste faz o papel do worker

    def tearDown(self):
        benchmark._start = self._start

    def test_ponta_a_ponta(self):
        db = self.db
        swe.importar(swe.ImportarInput(conjunto="verified-mini", instancias=[swe.Instancia(
            instance_id=IID, repo="psf/requests", base_commit=BASE, problem_statement="Session.get ignora o timeout", difficulty="15 min - 1 hour")]))
        self.assertEqual(benchmark.caso_of_repo(f"bench-{IID}"), IID)
        self.assertEqual(benchmark.seed(IID)["commit"], BASE)
        run = benchmark.create(benchmark.RodadaInput(swe="verified-mini", agentes=[{"agent": "opencode", "model": "nvidia/m"},
                                                                                  {"agent": swe.PURO, "model": "nvidia/m"}], plano="sempre", paralelo=2))
        benchmark.tick()
        rows = {r["agent"]: r for r in db.q("SELECT agent, job_id, status FROM bench_results WHERE run_id = %s", run["id"])}
        self.assertEqual({a: r["status"] for a, r in rows.items()}, {"opencode": "running", swe.PURO: "running"})
        job = db.one("SELECT issue, repo, agent, max_fixes, ticket FROM jobs WHERE id = %s", rows["opencode"]["job_id"])
        self.assertEqual((job["issue"], job["repo"], job["agent"]), ("Session.get ignora o timeout", f"bench-{IID}", "opencode"))
        self.assertEqual((job["ticket"]["plano"], job["ticket"].get("puro")), ("sempre", None))
        # O braço puro é um job do OpenCode, com o mesmo modelo, sem plano nem Fixer: o worker e o portão são os mesmos.
        pj = db.one("SELECT agent, max_fixes, ticket FROM jobs WHERE id = %s", rows[swe.PURO]["job_id"])
        self.assertEqual((pj["agent"], pj["max_fixes"], pj["ticket"]["plano"], pj["ticket"]["puro"], pj["ticket"]["model"]),
                         ("opencode", 0, "nunca", True, "nvidia/m"))
        # Os dois entregaram; o tick pede a predição ao worker.
        db.q("UPDATE jobs SET status = 'delivered', result = %s WHERE id = %s", db.j({"delivery": {"branch": "x"}}), rows["opencode"]["job_id"])
        db.q("UPDATE jobs SET status = 'delivered', result = %s WHERE id = %s", db.j({"delivery": {"puro": True}}), rows[swe.PURO]["job_id"])
        benchmark.tick()
        patch = "diff --git a/requests/sessions.py b/requests/sessions.py\n" + "+x\n" * 5000
        for agente, diff in (("opencode", patch), (swe.PURO, "")):
            task = db.one("SELECT id, payload FROM tasks WHERE job_id = %s AND key = 'oracle'", rows[agente]["job_id"])
            self.assertEqual(task["payload"]["oraculo"], {"tipo": "predicao", "base": BASE})
            db.q("UPDATE tasks SET status = 'done', result = %s, finished_at = now() WHERE id = %s",
                 db.j({"tipo": "predicao", "ok": bool(diff), "patch": diff, "arquivos": []}), task["id"])
        db.q("INSERT INTO agent_runs (job_id, step, agent, model, turns, input_tokens) VALUES (%s, 'code', 'opencode', 'nvidia/m', 3, 9)",
             rows[swe.PURO]["job_id"])
        benchmark.tick()
        self.assertEqual({r["status"] for r in db.q("SELECT status FROM bench_results WHERE run_id = %s", run["id"])}, {"avaliacao"})
        preds = swe.predicoes(run["id"])
        self.assertEqual([p["model_name_or_path"] for p in preds], [f"vvb{run['id']}__opencode__nvidia-m__r1", f"vvb{run['id']}__puro-opencode__nvidia-m__r1"])
        self.assertEqual(preds[0]["model_patch"], patch)  # inteiro, sem corte
        benchmark.tick()
        self.assertEqual(db.one("SELECT status FROM bench_runs WHERE id = %s", run["id"])["status"], "running")  # falta a nota
        status = {"FAIL_TO_PASS": {"success": ["t1"], "failure": []}, "PASS_TO_PASS": {"success": ["t2"], "failure": []}}
        out = benchmark.post_avaliacao(run["id"], swe.AvaliacaoInput(harness="swebench 4", avaliados=[
            swe.Avaliado(instance_id=IID, model_name_or_path=preds[0]["model_name_or_path"], resolved=True, tests_status=status, log="ok"),
            swe.Avaliado(instance_id=IID, model_name_or_path=preds[1]["model_name_or_path"], resolved=False, erro="patch vazio")]))
        self.assertEqual(out["avaliados"], 2)
        benchmark.tick()
        self.assertEqual(db.one("SELECT status FROM bench_runs WHERE id = %s", run["id"])["status"], "done")
        view = benchmark.run_view(run["id"])
        por = {a["agent"]: a for a in view["agentes"]}
        self.assertEqual((por["opencode"]["acertou"], por[swe.PURO]["nao_corrigiu"]), (1, 1))
        self.assertNotIn("patch", view["resultados"][0]["oracle"])  # a tela não carrega o diff; o export sim
        exp = {x["tags"]["esteira"]: x for x in swe.exportar(run["id"])}
        self.assertEqual(exp[True]["patch"], patch)
        self.assertEqual(exp[True]["tests_status"], status)
        self.assertEqual(exp[True]["tags"], {"modelo": "nvidia/m", "agente": "opencode", "esteira": True, "repo": "psf/requests",
                                             "dificuldade": "15 min - 1 hour", "fonte": "benchmark-swe"})
        self.assertTrue(exp[True]["resolvido"] and exp[True]["entregou"])
        self.assertEqual(exp[False]["uso"]["turns"], 3)  # o uso do puro sai do mesmo leitor (agent_runs do job)
        self.assertEqual(exp[False]["resultado"], "nao_corrigiu")
        self.assertEqual(exp[False]["passos"][0]["step"], "code")

    def test_puro_so_no_swe_e_com_modelo(self):
        from fastapi import HTTPException
        swe.importar(swe.ImportarInput(conjunto="verified-mini", instancias=[swe.Instancia(
            instance_id=IID, repo="psf/requests", base_commit=BASE, problem_statement="x")]))
        with self.assertRaises(HTTPException):
            benchmark.create(benchmark.RodadaInput(swe="verified-mini", agentes=[{"agent": swe.PURO}]))


if __name__ == "__main__":
    unittest.main()
