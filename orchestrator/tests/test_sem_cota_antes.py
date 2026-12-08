"""O passo cujo provedor já está marcado sem cota não sai para a fila (grafo_despacho.sem_cota_agora). Vídeo, job 530
(10/11): o OpenCode sem cota ficou mudo por 10 min em cada uma das três tentativas do Revisor, com o "Go usage limit
exceeded" já registrado pelo teste da chave. Sem banco.

    cd orchestrator && python3 -m unittest discover tests
"""

import unittest
from unittest import mock

from app import cotas, graph, grafo_despacho, roteador

JOB = {"id": 530, "title": "t", "issue": "i", "repo": "video", "agent": "opencode"}


class SemCotaAgora(unittest.TestCase):
    def recusa(self, model, marcados, job=JOB):
        with mock.patch.object(roteador, "sem_cota", return_value=set(marcados)):
            return grafo_despacho.sem_cota_agora(job, model)

    def test_provedor_marcado_vira_a_recusa_de_cota(self):
        r = self.recusa({"model": "opencode-go/deepseek-v4-pro"}, {"opencode-go"})
        self.assertEqual(cotas.do_erro(f"critique-2: {r}")[:2], ("opencode-go", "opencode-go/deepseek-v4-pro"))

    def test_outro_provedor_ou_sem_marca_segue(self):
        self.assertIsNone(self.recusa({"model": "nvidia/nvidia/nemotron-3-ultra-550b-a55b"}, {"opencode-go"}))
        self.assertIsNone(self.recusa({"model": "opencode-go/deepseek-v4-pro"}, set()))

    def test_cli_sem_modelo_e_a_propria_cli(self):
        self.assertIsNotNone(self.recusa({"agent": "claude-code"}, {"claude-code"}, {**JOB, "agent": "codex"}))

    def test_agente_auto_fica_com_o_roteador(self):
        self.assertIsNone(self.recusa({}, {"opencode-go"}, {**JOB, "agent": roteador.AUTO}))

    def test_o_passo_novo_nao_entra_na_fila(self):
        q = []
        with mock.patch.object(graph.db, "one", return_value=None), \
             mock.patch.object(graph.db, "q", side_effect=lambda sql, *a: q.append(sql) or []), \
             mock.patch.object(graph, "extra_do_passo", return_value=({"model": "opencode-go/deepseek-v4-pro"}, {})), \
             mock.patch.object(roteador, "sem_cota", return_value={"opencode-go"}), self.assertRaises(graph.StepFailed) as e:
            graph._dispatch(JOB, "critique-2", "critique", {}, 600)
        self.assertTrue(cotas.do_erro(str(e.exception)))
        self.assertFalse(any("INSERT INTO tasks" in sql for sql in q))


if __name__ == "__main__":
    unittest.main()
