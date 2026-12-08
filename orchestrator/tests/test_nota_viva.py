"""Esteira nova nota_viva no orquestrador (notas_gerente.py): a nota urgente, o payload do passo e o alerta do agente que
empacou (DW3, 05/11: a nota 128 chegou ao 421 às 12:57 e o fix-7 desistiu às 12:59 sem lê-la). Contra Postgres
(VVBUILDER_TEST_DB):

    cd orchestrator && python3 -m unittest discover tests
"""

import os
import unittest
from unittest import mock

from tests import test_notas_gerente as base

from app import api_jobs, api_worker, db, notas_gerente, projetos  # noqa: E402


@unittest.skipUnless(base.DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class NotaViva(unittest.TestCase):
    def setUp(self):
        base.NotaDoGerente.setUp(self)
        db.script(projetos.SCHEMA)
        self.jid = base.NotaDoGerente.job(self, "28", projeto=7)
        self.task = db.one("""INSERT INTO tasks (job_id, key, step, payload, status, worker) VALUES (%s, 'fix-7', 'fix', '{}', 'running', 'w')
                              RETURNING id, job_id, key""", self.jid)
        db.q("UPDATE jobs SET status = 'running' WHERE id = %s", self.jid)

    def test_nota_urgente(self):
        r = self.c.post(f"/api/jobs/{self.jid}/nota", json={"texto": "pare de reverter", "by": "victor", "urgente": True})
        self.assertEqual(r.status_code, 200)
        self.assertEqual([(n["texto"], n["urgente"]) for n in notas_gerente.do_job(self.jid)], [("pare de reverter", True)])
        ev = db.one("SELECT text FROM job_events WHERE job_id = %s ORDER BY id DESC LIMIT 1", self.jid)["text"]
        self.assertIn("(victor, urgente)", ev)

    def log(self, *linhas):
        return api_worker.task_events(self.task["id"], api_worker.Lines(lines=list(linhas)), "w")

    def test_alerta_so_com_a_esteira_ligada(self):
        self.log("Desisti: o teste depende do save que não existe.")
        self.assertIsNone(db.one("SELECT result->'alerta_agente' AS a FROM jobs WHERE id = %s", self.jid)["a"])
        with mock.patch.dict(os.environ, {"VVBUILDER_ESTEIRA_NOVA": "nota_viva"}):
            self.log("→ shell grep -rn bloqueio src", "← erro: fora do escopo", "Vou ler o teste.")
            self.assertIsNone(db.one("SELECT result->'alerta_agente' AS a FROM jobs WHERE id = %s", self.jid)["a"])
            self.log("Reverti a mudança no hook: está fora do escopo do item.")
            self.log("Desisti do caminho pela RAM.")  # um alerta por passo
        a = db.one("SELECT result->'alerta_agente' AS a FROM jobs WHERE id = %s", self.jid)["a"]
        self.assertEqual((a["passo"], a["sinal"]), ("fix-7", "reverti"))
        ev = [e["text"] for e in db.q("SELECT text FROM job_events WHERE job_id = %s AND kind = 'warn'", self.jid)]
        self.assertEqual(len(ev), 1)
        self.assertIn('o agente escreveu "Reverti"', ev[0])
        with mock.patch.object(api_jobs.saidas, "problemas", return_value=[]), mock.patch.object(api_jobs.agent_keys, "invalidas", return_value=[]), \
             mock.patch.object(api_jobs.cotas, "ativas", return_value=[]):
            itens = [x for x in api_jobs.espera()["itens"] if x["tipo"] == "alerta"]
            self.assertEqual([(x["job_id"], x["titulo"]) for x in itens], [(self.jid, "t")])
            db.q("UPDATE jobs SET status = 'delivered' WHERE id = %s", self.jid)
            self.assertFalse([x for x in api_jobs.espera()["itens"] if x["tipo"] == "alerta"])


if __name__ == "__main__":
    unittest.main()
