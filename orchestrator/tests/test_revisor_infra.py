"""O Revisor que caiu pela máquina roda de novo (grafo_revisao.critique). DW3, 05/11:
o pc-casa-2 perdeu a conexão, a critique-4 do 421 saiu com 137 e a auditoria-4 começou sem revisão. A auditoria
roda igual (é gate). Sem banco.

    cd orchestrator && python3 -m unittest discover tests
"""

import unittest
from unittest import mock

from app import db, graph, grafo_auditoria

QUEDA = "critique-4: o sandbox saiu com 137 sem devolver o resultado"


class RevisorQueCaiu(unittest.TestCase):
    def rodar(self, efeitos, pedidos=None):
        chaves, eventos = [], []

        def dispatch(job, chave, passo, extra):
            chaves.append(chave)
            if pedidos is not None:
                pedidos.append(extra)
            e = efeitos.pop(0)
            if isinstance(e, Exception):
                raise e
            return e
        with mock.patch.object(graph, "job_of", return_value={"id": 421, "agent": "claude-code", "repo": "d/r", "title": "t"}), \
             mock.patch.object(graph, "reviewer_for", return_value={"agent": "codex"}), \
             mock.patch.object(db, "one", return_value={"ticket": {}}), mock.patch.object(db, "merge_result"), \
             mock.patch.object(db, "event", side_effect=lambda j, k, t, *a: eventos.append((k, t))), \
             mock.patch.object(graph, "pedido_da_revisao", return_value={}), mock.patch.object(graph, "dispatch", side_effect=dispatch), \
             mock.patch.object(graph, "com_visual", side_effect=lambda job, key, r, pedido: {**r, "visual": key}), \
             mock.patch.object(graph, "revisao_concluida", side_effect=lambda job, st, who, n, key, t, r: {"critique": r, "critiques": n + 1}):
            out = graph.critique({"job_id": 421, "critiques": 4})
        return out, chaves, eventos

    def test_a_queda_da_maquina_roda_a_revisao_de_novo(self):
        out, chaves, eventos = self.rodar([graph.StepFailed(QUEDA), {"veredito": "aprovar"}])
        self.assertEqual(chaves, ["critique-4", "critique-4-i2"])
        self.assertEqual(out["critique"], {"veredito": "aprovar"})
        self.assertTrue(any(k == "warn" and "roda de novo" in t for k, t in eventos))

    def test_cai_sempre_e_segue_sem_revisao(self):
        out, chaves, _ = self.rodar([graph.StepFailed(QUEDA)] * (graph.REVISOR_INFRA_TENTATIVAS + 1))
        self.assertEqual(len(chaves), graph.REVISOR_INFRA_TENTATIVAS + 1)
        self.assertIn("137", out["critique"]["error"])

    def test_revisor_parado_por_tempo_tenta_a_enxuta(self):
        # Vídeo, job 530: o Revisor gastou o tempo inteiro duas vezes; a segunda tentativa só lê o diff, e a visual vai à parte.
        pedidos = []
        out, chaves, eventos = self.rodar([graph.StepFailed("critique: o agente saiu com -9"), {"veredito": "aprovar"}], pedidos)
        self.assertEqual(chaves, ["critique-4", "critique-4-i2"])
        self.assertNotIn("leve_forcado", pedidos[0])
        self.assertEqual({k: pedidos[1][k] for k in ("passadas", "sem_visual", "leve_forcado")},
                         {"passadas": 1, "sem_visual": True, "leve_forcado": True})
        self.assertEqual(out["critique"]["visual"], "critique-4-i2")
        self.assertTrue(any(k == "warn" and "esgotou o tempo" in t for k, t in eventos))

    def test_sem_o_formato_roda_de_novo_enxuta_uma_vez(self):
        # Vídeo, 566 e 648: o Revisor terminou sem o veredito em JSON e o job foi à aprovação sem revisão.
        fora = graph.StepFailed("critique-4: O Revisor não respondeu no formato pedido: {}")
        pedidos = []
        out, chaves, eventos = self.rodar([fora, {"veredito": "aprovar"}], pedidos)
        self.assertEqual(chaves, ["critique-4", "critique-4-i2"])
        self.assertTrue(pedidos[1].get("leve_forcado"))
        self.assertEqual(out["critique"]["veredito"], "aprovar")
        out, chaves, _ = self.rodar([fora, fora])
        self.assertEqual(len(chaves), 2)
        self.assertIn("error", out["critique"])

    def test_erro_do_revisor_nao_repete(self):
        out, chaves, _ = self.rodar([graph.StepFailed("critique-4: o Revisor não devolveu JSON")])
        self.assertEqual(chaves, ["critique-4"])
        self.assertIn("error", out["critique"])

    def test_sem_revisao_valida_a_auditoria_roda_igual(self):
        # A auditoria é gate: nada a pula, nem a revisão que caiu.
        state = {"job_id": 421, "fixes": 1, "critique": {"error": QUEDA, "agent": "codex"}}
        with mock.patch.object(graph, "job_of", return_value={"id": 421, "max_fixes": 3}), \
             mock.patch.object(graph, "_ticket", return_value={}), mock.patch.object(grafo_auditoria, "auditar", return_value={"criterio": "x"}):
            self.assertEqual(graph.after_critique(state), "auditoria")
            self.assertEqual(graph.after_critique({**state, "critique": {"findings": []}}), "auditoria")


if __name__ == "__main__":
    unittest.main()
