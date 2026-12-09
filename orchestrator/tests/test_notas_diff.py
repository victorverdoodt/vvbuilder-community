"""Notas na linha do diff (notas_diff.py, item 2 dos aprendizados do Orca): o "Pedir mudança" leva notas presas ao
arquivo e à linha, que vão ao Fixer pelo texto do pedido e, com o mecanismo canal, como mensagens abertas para ele.
A parte do canal usa o banco (VVBUILDER_TEST_DB):

    cd orchestrator && python3 -m unittest tests.test_notas_diff
"""

import os
import unittest
from unittest import mock

from fastapi import HTTPException
from pydantic import ValidationError

from app import api_jobs, graph, notas_diff

DB = os.environ.get("VVBUILDER_TEST_DB")
JOB = {"id": 7, "title": "t", "issue": "i", "repo": "r", "require_approval": True, "max_fixes": 2, "agent": "claude-code"}
NOTA = {"arquivo": "src/pedidos.js", "linha": 12, "texto": "trate o 404 aqui", "trecho": "return null"}


class Decisao(unittest.TestCase):
    def test_nota_no_diff_basta_para_pedir_mudanca(self):
        d = api_jobs.Decision(approved=False, changes=True, notas=[NOTA])
        self.assertEqual(d.notas[0].lado, "proposta")
        self.assertEqual(d.model_dump()["notas"][0]["linha"], 12)
        with mock.patch.object(api_jobs.db, "one", return_value={"status": "awaiting_approval"}), \
             mock.patch.object(api_jobs.assumir, "exigir_livre"), mock.patch.object(api_jobs.conducao, "start") as start:
            api_jobs.decide(7, d)
            self.assertEqual(start.call_args[0][1]["notas"][0]["arquivo"], "src/pedidos.js")
            with self.assertRaises(HTTPException) as e:
                api_jobs.decide(7, api_jobs.Decision(approved=False, changes=True))
            self.assertEqual(e.exception.status_code, 400)

    def test_nota_invalida_e_recusada(self):
        for ruim in ({**NOTA, "linha": 0}, {**NOTA, "lado": "meio"}, {**NOTA, "texto": "   "}, {**NOTA, "arquivo": ""}):
            with self.assertRaises(ValidationError):
                api_jobs.Decision(approved=False, changes=True, notas=[ruim])
        with self.assertRaises(ValidationError):
            api_jobs.Decision(approved=False, changes=True, notas=[NOTA] * (notas_diff.NOTAS_MAX + 1))


class Texto(unittest.TestCase):
    def test_montar_com_arquivo_linha_trecho_e_id(self):
        notas = notas_diff.normalizar([NOTA, NOTA, {**NOTA, "linha": 3, "lado": "base", "trecho": ""}, {"linha": "x"}])
        self.assertEqual(len(notas), 2)
        t = notas_diff.montar("geral", notas, [41, None])
        self.assertTrue(t.startswith("geral\n\n"))
        self.assertIn("- `src/pedidos.js:12` (canal #41): trate o 404 aqui\n  > return null", t)
        self.assertIn("- `src/pedidos.js:3 (lado de antes)`: trate o 404 aqui", t)
        self.assertIn("canal_responder", t)
        self.assertNotIn("canal_responder", notas_diff.montar("", notas))
        self.assertEqual(notas_diff.montar("só o comentário", []), "só o comentário")


class Grafo(unittest.TestCase):
    def review(self, state: dict, decision: dict, canal_ligado: bool = False):
        events = []
        with mock.patch.object(graph, "job_of", return_value=JOB), \
             mock.patch.object(graph.db, "one", return_value={"ticket": {}}), \
             mock.patch.object(graph.db, "event", side_effect=lambda *a: events.append(a)), mock.patch.object(graph.db, "set_job"), \
             mock.patch.object(graph.esteira, "regras", return_value={"auto_approve_score": 90}), \
             mock.patch.object(graph, "pr_de_outra_pessoa", return_value=None), \
             mock.patch("app.mecanismos.do_job", return_value={"canal": canal_ligado}), \
             mock.patch("app.canal.postar", side_effect=[101, 102]) as postar, \
             mock.patch.object(graph, "interrupt", return_value=decision):
            out = graph.review({"job_id": 7, "score": 95, "gates": {"ok": True}, **state})
        return out, events, postar

    def test_notas_vao_ao_fixer_e_ao_revisor(self):
        out, events, postar = self.review({}, {"approved": False, "changes": True, "note": "", "by": "vvpost", "notas": [NOTA]})
        postar.assert_not_called()
        self.assertIn("src/pedidos.js:12", out["human_changes"])
        self.assertEqual(out["pedidos_humanos"][-1]["nota"], out["human_changes"])
        self.assertEqual(graph.after_review({"gates": {"ok": True}, **out}), "fix")
        self.assertTrue(any("1 nota(s) na linha do diff" in e[2] for e in events))
        self.assertIn("src/pedidos.js:12", graph.human_changes_text(out["human_changes"], "vvpost"))

    def test_com_o_canal_cada_nota_e_um_achado_aberto_para_o_fixer(self):
        notas = [NOTA, {**NOTA, "linha": 30, "texto": "falta o teste"}]
        out, _, postar = self.review({}, {"approved": False, "changes": True, "note": "ok no resto", "by": "victor", "notas": notas}, True)
        self.assertEqual(postar.call_count, 2)
        args, kw = postar.call_args_list[0]
        self.assertEqual(args[:4], (7, "review", "pessoa:victor", "achado"))
        self.assertEqual((kw["para"], kw["estado"]), ("fixer", "aberta"))
        self.assertIn("(canal #101)", out["human_changes"])
        self.assertIn("(canal #102)", out["human_changes"])


@unittest.skipUnless(DB, "VVBUILDER_TEST_DB não definido")
class Canal(unittest.TestCase):
    def setUp(self):
        from app import canal, db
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
        canal.init()
        self.canal, self.db = canal, db
        self.job = db.one("INSERT INTO jobs (title, issue, repo, agent) VALUES ('t', 'i', 'notas', 'simulado') RETURNING id")["id"]

    def test_o_fixer_le_responde_e_o_revisor_nao_supera(self):
        job = {"id": self.job, "repo": "notas"}
        with mock.patch("app.mecanismos.do_job", return_value={"canal": True}):
            ids = notas_diff.ao_canal(job, {}, notas_diff.normalizar([NOTA]), "painel")
        self.assertIn("pessoa → fixer (achado, aberta): [nota da revisão] src/pedidos.js:12: trate o 404 aqui", self.canal.bloco(self.job, "fix"))
        # Uma revisão nova do Revisor supera os achados dele, não as notas da pessoa.
        self.canal.achados_do_revisor(self.job, "critique-1", [{"gravidade": "importante", "arquivo": "b.py", "texto": "x"}])
        self.assertEqual(self.db.one("SELECT estado FROM canal_mensagens WHERE id = %s", ids[0])["estado"], "aberta")
        self.canal.escrever(self.job, self.canal.MensagemInput(passo="fix-1", texto="Feito: 404 com corpo.", responde_a=ids[0], estado="resolvida"))
        self.assertIn("resolvida", self.canal.bloco(self.job, "critique"))


if __name__ == "__main__":
    unittest.main()
