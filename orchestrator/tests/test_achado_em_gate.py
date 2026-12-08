"""Achado do Revisor num arquivo de gate (vvbuilder.json, .github/workflows) não volta para o Fixer, que não pode mudar
esses arquivos (grafo_revisao.normalizar_achados). Vídeo, job 530 (10/11): 4 dos 9 achados eram do vvbuilder.json. Sem banco.

    cd orchestrator && python3 -m unittest discover tests
"""

import unittest

from app import graph


def achado(arquivo, gravidade="bloqueante"):
    return {"gravidade": gravidade, "arquivo": arquivo, "texto": "t", "confianca": 0.9}


class AchadoEmGate(unittest.TestCase):
    def test_gate_vira_menor_com_o_motivo(self):
        for arquivo in ("vvbuilder.json", "./vvbuilder.json", ".github/workflows/ci.yml"):
            for gravidade in ("bloqueante", "importante"):
                f = graph.normalizar_achados([achado(arquivo, gravidade)])[0]
                self.assertEqual(f["gravidade"], "menor", arquivo)
                self.assertIn("arquivo de gate", f["rebaixado"])

    def test_outros_arquivos_ficam(self):
        for arquivo in ("projeto/backlog.json", "kit/vvbuilder.json", "github/workflows/x.yml", ".github/CODEOWNERS", None):
            self.assertEqual(graph.normalizar_achados([achado(arquivo)])[0]["gravidade"], "bloqueante", arquivo)

    def test_teste_sem_sinal_nunca_bloqueia(self):
        # O Revisor pede menos testes ou testes menores como sugestão (critique.md, item 6; o test-signal do t3code).
        for gravidade in ("bloqueante", "importante"):
            f = graph.normalizar_achados([{**achado("tests/test_x.py", gravidade), "classe": "Teste sem sinal"}])[0]
            self.assertEqual(f["gravidade"], "menor")
            self.assertIn("teste sem sinal", f["rebaixado"])

    def test_menor_no_gate_fica_como_veio(self):
        self.assertNotIn("rebaixado", graph.normalizar_achados([achado("vvbuilder.json", "menor")])[0])


if __name__ == "__main__":
    unittest.main()
