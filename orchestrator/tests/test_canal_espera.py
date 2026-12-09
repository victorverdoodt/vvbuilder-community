"""A pergunta com espera do canal (canal_espera.py, fase 3): a conversa em modo leitura que responde, os limites, e a
resposta que volta ao canal do job. Com VVBUILDER_TEST_DB:

    cd orchestrator && python3 -m unittest tests.test_canal_espera
"""

import os
import unittest
from unittest import mock

from app import canal, canal_espera
from app import conversa_painel as cp

DB = os.environ.get("VVBUILDER_TEST_DB")


@unittest.skipUnless(DB, "VVBUILDER_TEST_DB não definido")
class Espera(unittest.TestCase):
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
        from app import esteira, leases
        esteira.init()
        cp.init()
        canal.init()
        db.script(leases.SCHEMA)
        db.q("INSERT INTO repos (name) VALUES ('dw3')")
        self.db = db
        for p in (mock.patch.object(cp.replicas, "spawn", side_effect=lambda job_id, fn, *a, name="": fn(*a) or True),
                  mock.patch.object(canal_espera.mecanismos, "do_job", return_value={"canal": True, "canal_espera": True})):
            p.start()
            self.addCleanup(p.stop)
        self.job = db.one("INSERT INTO jobs (repo, title, issue, agent, status, ticket) VALUES ('dw3', 'M6', 'Faça o M6 com 3 acertos.', "
                          "'claude', 'running', '{}') RETURNING id")["id"]
        db.q("INSERT INTO job_checkpoints (job_id, base, patch, task_key) VALUES (%s, 'abc', 'diff --git a/x b/x', 'code-1')", self.job)
        self.pedidos = []

    def despacho(self, *respostas):
        fila = list(respostas)

        def dispatch(job, key, step, extra, timeout_s=0):
            self.pedidos.append({"job": job["id"], "key": key, "step": step, **extra})
            r = fila.pop(0)
            if isinstance(r, BaseException):
                raise r
            return r
        return mock.patch("app.graph.dispatch", side_effect=dispatch)

    def perguntar(self, passo="fix-2", para="revisor", **kw):
        return canal_espera.perguntar(self.job, canal_espera.PerguntaInput(texto="O achado 2 vale para o modo multi?", para=para, passo=passo, **kw))

    def test_a_conversa_responde_e_a_resposta_volta_ao_canal(self):
        with self.despacho({"resposta": "Vale: o multi-hit conta cada acerto.", "session": "s1"}):
            out = self.perguntar()
        conv = out["espera"]
        self.assertIsNotNone(conv)
        j = self.db.one("SELECT status, agent, ticket FROM jobs WHERE id = %s", conv)
        self.assertEqual(j["status"], "encerrada")
        self.assertEqual(j["agent"], "claude")
        self.assertEqual(j["ticket"]["modo"], "leitura")
        self.assertEqual(j["ticket"]["canal_resposta"], {"job": self.job, "passo": "fix-2", "mensagem": out["id"], "papel": "revisor"})
        self.assertEqual(self.db.one("SELECT base, patch FROM job_checkpoints WHERE job_id = %s", conv), {"base": "abc", "patch": "diff --git a/x b/x"})
        prompt = self.pedidos[0]["prompt"]
        self.assertIn("Você é o Revisor do job", prompt)
        self.assertIn("O achado 2 vale para o modo multi?", prompt)
        self.assertIn("Faça o M6", prompt)
        self.assertIn("NÃO altere", prompt)
        r = canal_espera.esperar(self.job, out["id"], 0)["resposta"]
        self.assertEqual((r["de"], r["texto"]), ("revisor", "Vale: o multi-hit conta cada acerto."))
        pergunta = self.db.one("SELECT de, para, tipo, estado FROM canal_mensagens WHERE id = %s", out["id"])
        self.assertEqual(pergunta, {"de": "fixer", "para": "revisor", "tipo": "pergunta", "estado": "respondida"})
        self.assertEqual(self.db.one("SELECT para FROM canal_mensagens WHERE id = %s", r["id"])["para"], "fixer")

    def test_turno_que_falha_deixa_a_pergunta_aberta(self):
        from app.graph import StepFailed
        with self.despacho(StepFailed("cota")):
            out = self.perguntar()
        espera = canal_espera.esperar(self.job, out["id"], 5)
        self.assertIsNone(espera["resposta"])
        self.assertEqual(espera["status"], "encerrada")
        self.assertEqual(self.db.one("SELECT estado FROM canal_mensagens WHERE id = %s", out["id"])["estado"], "aberta")

    def test_limites_deixam_a_pergunta_assincrona(self):
        with self.despacho({"resposta": "a"}, {"resposta": "b"}):
            self.assertIsNotNone(self.perguntar()["espera"])
            self.assertIsNotNone(self.perguntar()["espera"])
        terceira = self.perguntar()
        self.assertIsNone(terceira["espera"])
        self.assertIn("2 perguntas", terceira["motivo"])
        self.assertEqual(self.db.one("SELECT estado FROM canal_mensagens WHERE id = %s", terceira["id"])["estado"], "aberta")
        self.assertIn("próprio papel", self.perguntar(passo="critique-1")["motivo"])
        self.assertIn("só um papel", self.perguntar(para="pessoa")["motivo"])
        self.assertIn("não pediu", self.perguntar(esperar=False)["motivo"])
        with mock.patch.object(canal_espera.mecanismos, "do_job", return_value={"canal": True, "canal_espera": False}):
            self.assertIn("desligada", self.perguntar(passo="code-1")["motivo"])
        self.assertEqual(len(self.pedidos), 2)

    def test_tarefa_delegada_volta_com_o_diff_e_conta_no_teto_do_job(self):
        patch = "diff --git a/t.py b/t.py\nnew file mode 100644\n--- /dev/null\n+++ b/t.py\n@@ -0,0 +1 @@\n+ok\n"
        # Os bytes do anexo numa pasta temporária, sem o bucket (o volume /data/anexos não existe fora do compose).
        import tempfile
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        for p in (mock.patch.object(canal, "PASTA", pasta.name), mock.patch.object(canal.anexos_s3, "config", return_value=None)):
            p.start()
            self.addCleanup(p.stop)
        with self.despacho({"resposta": "Escrevi os testes do carrinho.", "session": "s1", "patch": patch, "diff_stat": "t.py | 1 +"}):
            out = self.perguntar(passo="code", para="fixer", delegar=True)
        self.assertEqual(out["espera_max_s"], canal_espera.DELEGACAO_MAX_S)
        conv = self.db.one("SELECT ticket FROM jobs WHERE id = %s", out["espera"])["ticket"]
        self.assertEqual((conv["modo"], conv["canal_resposta"]["delegacao"]), ("delegacao", True))
        self.assertIn("faça a tarefa nela", self.pedidos[0]["prompt"])
        self.assertEqual(self.pedidos[0]["modo"], "delegacao")
        r = canal_espera.esperar(self.job, out["id"], 0)["resposta"]
        self.assertEqual(r["texto"], "Escrevi os testes do carrinho.")
        self.assertEqual(len(r["anexos"]), 1)
        self.assertEqual(canal.ler(r["anexos"][0]).decode(), patch)
        tarefa = self.db.one("SELECT tipo, estado, para FROM canal_mensagens WHERE id = %s", out["id"])
        self.assertEqual(tarefa, {"tipo": "tarefa", "estado": "respondida", "para": "fixer"})
        # O custo da conversa entra no teto do job que delegou.
        from app import budget, observability
        self.db.script(observability.SCHEMA)
        self.db.q("INSERT INTO agent_runs (job_id, step, agent, cost_usd) VALUES (%s, 'conversa', 'claude', 0.4), (%s, 'code', 'claude', 0.1)",
                  out["espera"], self.job)
        self.assertAlmostEqual(budget.job_spent(self.job), 0.5)
        self.assertEqual(budget.conta_de(out["espera"]), self.job)
        self.assertEqual(budget.conta_de(self.job), self.job)

    def test_quem_responde_nao_delega(self):
        aninhado = self.db.one("INSERT INTO jobs (repo, title, issue, agent, status, ticket) VALUES ('dw3', 'c', '', 'claude', 'conversa', %s) "
                               "RETURNING id", self.db.j({"canal_resposta": {"job": self.job, "delegacao": True}}))["id"]
        out = canal_espera.perguntar(aninhado, canal_espera.PerguntaInput(texto="x", para="coder", passo="turno-1", delegar=True))
        self.assertIn("sem aninhamento", out["motivo"])

    def test_esperar_mensagem_de_outro_job_e_404(self):
        from fastapi import HTTPException
        outro = self.db.one("INSERT INTO jobs (repo, title, issue, agent) VALUES ('dw3', 'x', '', 'claude') RETURNING id")["id"]
        msg = canal.postar(outro, None, "pessoa", "pergunta", "oi", para="coder", estado="aberta")
        with self.assertRaises(HTTPException):
            canal_espera.esperar(self.job, msg, 0)


if __name__ == "__main__":
    unittest.main()
