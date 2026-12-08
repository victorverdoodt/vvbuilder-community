"""O passo de evidência que falha no worker com os gates aprovados roda de novo (job #301), sem falhar o job."""

import unittest
from unittest import mock

from app import graph

JOB = {"id": 301, "repo": "d/r", "agent": "claude"}


class EvidenciaRepete(unittest.TestCase):
    def rodar(self, efeitos, state=None):
        chaves, merges, eventos = [], [], []

        def dispatch(job, key, step, *a, **k):
            chaves.append(key)
            e = efeitos.pop(0)
            if isinstance(e, Exception):
                raise e
            return e

        with mock.patch.object(graph, "job_of", return_value=JOB), mock.patch.object(graph, "dispatch", side_effect=dispatch), \
             mock.patch.object(graph.db, "merge_result", side_effect=lambda j, patch: merges.append(patch)), \
             mock.patch.object(graph.db, "event", side_effect=lambda *a: eventos.append(a)), \
             mock.patch.object(graph.time, "sleep"):
            try:
                return graph.evidence(state or {"job_id": 301}), chaves, merges, eventos
            except graph.StepFailed as e:
                return e, chaves, merges, eventos

    def test_sem_falha_roda_uma_vez(self):
        r, chaves, merges, _ = self.rodar([{"files": ["a"]}])
        self.assertEqual((r, chaves), ({"evidence": {"files": ["a"]}}, ["evidence"]))
        self.assertEqual(merges, [{"evidence": {"files": ["a"]}}])

    def test_falha_do_sandbox_roda_de_novo_com_outra_chave(self):
        falha = graph.StepFailed("evidence-1: o sandbox saiu com 0 sem devolver o resultado")
        r, chaves, merges, eventos = self.rodar([falha, {"files": ["a"]}], {"job_id": 301, "critiques": 1})
        self.assertEqual(chaves, ["evidence-1", "evidence-1-e2"])
        self.assertEqual(r, {"evidence": {"files": ["a"]}})
        self.assertNotIn("falha_infra", {k for m in merges for k in m})
        self.assertTrue(any(e[1] == "info" and "roda de novo" in e[2] for e in eventos))

    def test_esgotadas_as_repeticoes_falha_como_infraestrutura(self):
        falhas = [graph.StepFailed(f"x{n}") for n in range(graph.EVIDENCIA_REPETICOES + 1)]
        r, chaves, merges, _ = self.rodar(falhas)
        self.assertIsInstance(r, graph.StepFailed)
        self.assertTrue(str(r).startswith("infraestrutura: "))
        self.assertEqual(len(chaves), graph.EVIDENCIA_REPETICOES + 1)
        self.assertEqual(merges[-1]["falha_infra"]["passo"], "evidence")

    def test_cancelado_nao_repete(self):
        with self.assertRaises(graph.Cancelled):
            self.rodar([graph.Cancelled("evidence")])


if __name__ == "__main__":
    unittest.main()
