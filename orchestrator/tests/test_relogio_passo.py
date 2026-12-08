"""O relógio do "sem resposta do worker" (graph._dispatch) só anda com o passo nas mãos de um worker: o tempo na fila,
esperando vaga numa lane ou devolvido pela drenagem, não conta (DW3, 03/11: o job 375 caiu com "code: sem resposta do
worker em 6300 s" depois de horas parado na fila). Sem banco:

    cd orchestrator && python3 -m unittest discover tests
"""

import unittest
from unittest import mock

from app import graph

JOB = {"id": 5, "title": "t", "issue": "i", "repo": "r", "agent": "opencode"}


def rodar(status_em, timeout_s=3600, passo=600):
    """Roda o _dispatch com um relógio falso: cada espera avança `passo` s, e status_em(t) diz o status da task em t."""
    relogio = [0.0]

    def one(sql, *a):
        if "FROM tasks" in sql:
            return {"status": status_em(relogio[0]), "result": {"ok": 1}, "error": "x"}
        return {"status": "running", "ticket": {}}

    espera = mock.Mock()
    espera.wait.side_effect = lambda s: relogio.__setitem__(0, relogio[0] + passo)
    with mock.patch.object(graph.db, "one", side_effect=one), mock.patch.object(graph.db, "q"), \
         mock.patch.object(graph.db, "set_job"), mock.patch.object(graph.db, "job_rodando", return_value=True), mock.patch.object(graph.db, "event"), \
         mock.patch.object(graph, "extra_do_passo", return_value=({}, {})), \
         mock.patch.object(graph.cotas, "do_passo"), mock.patch.object(graph.budget, "step_failed", return_value=False), \
         mock.patch.object(graph.time, "monotonic", side_effect=lambda: relogio[0]), \
         mock.patch.object(graph.replicas, "task_waiter") as w, mock.patch.object(graph.replicas, "lost", return_value=False):
        w.return_value.__enter__.return_value = espera
        return graph._dispatch(JOB, "code", "code", {}, timeout_s), relogio[0]


class RelogioDoPasso(unittest.TestCase):
    def test_duas_horas_na_fila_nao_falham(self):
        # 2 h esperando vaga, 30 min rodando e pronto: o teto de 1 h só conta os 30 min.
        r, fim = rodar(lambda t: "queued" if t < 7200 else "running" if t < 9000 else "done")
        self.assertEqual(r, {"ok": 1})
        self.assertGreaterEqual(fim, 9000)

    def test_rodando_alem_do_teto_falha(self):
        with self.assertRaisesRegex(graph.StepFailed, "sem resposta do worker em 3600 s"):
            rodar(lambda t: "running")

    def test_soma_as_vezes_que_rodou(self):
        # 40 min rodando, devolvido à fila pela drenagem por 3 h, e de novo rodando: cai 20 min depois de voltar.
        status = lambda t: "running" if t < 2400 or t >= 13200 else "queued"
        with self.assertRaises(graph.StepFailed):
            rodar(status)
        relogio = []
        try:
            rodar(lambda t: relogio.append(t) or status(t))
        except graph.StepFailed:
            pass
        self.assertLessEqual(max(relogio), 13200 + 1200 + 600)
        self.assertGreaterEqual(max(relogio), 13200 + 1200 - 600)


if __name__ == "__main__":
    unittest.main()
