"""Vídeo, job 566: o Fixer declarou feitos pontos do "Pedir mudança" que não fez (o escapeXml e dois testes), e a revisão
incremental, que lê só o que mudou, aprovou sem bloqueante. As notas ficam no estado do job e o Revisor confere cada uma."""
import unittest
from unittest import mock

from app import graph, regua
from tests import test_superagente

JOB = test_superagente.JOB


class PedidosGuardados(unittest.TestCase):
    review = test_superagente.PedirMudanca.review

    def test_cada_pedido_fica_no_estado(self):
        out, _, _ = self.review({"human_review": True, "pedidos_humanos": [{"by": "victor", "nota": "trate o 404"}]},
                                {"approved": False, "changes": True, "note": "escreva o teste", "by": "victor"})
        self.assertEqual([p["nota"] for p in out["pedidos_humanos"]], ["trate o 404", "escreva o teste"])

    def test_guarda_no_maximo_os_ultimos(self):
        antes = [{"by": "v", "nota": str(i)} for i in range(regua.PEDIDOS_MAX)]
        out, _, _ = self.review({"human_review": True, "pedidos_humanos": antes},
                                {"approved": False, "changes": True, "note": "novo", "by": "v"})
        self.assertEqual(len(out["pedidos_humanos"]), regua.PEDIDOS_MAX)
        self.assertEqual(out["pedidos_humanos"][-1]["nota"], "novo")


class RevisorConfere(unittest.TestCase):

    def test_sem_pedido_nada_muda(self):
        self.assertEqual(regua.pedidos_text({}), "")
        self.assertEqual(regua.pedidos_text({"pedidos_humanos": [{"by": "v", "nota": "  "}]}), "")

    def test_texto_pede_conferir_cada_ponto_como_bloqueante(self):
        t = regua.pedidos_text({"pedidos_humanos": [{"by": "victor", "nota": "1. corrija o escapeXml"}, {"by": None, "nota": "2. teste"}]})
        self.assertIn("Pedido 1 (victor)", t)
        self.assertIn("Pedido 2 (painel)", t)
        self.assertIn("corrija o escapeXml", t)
        self.assertIn("bloqueante", t)
        self.assertIn('"issue"', t)
        # A categoria issue passa pela régua fixa das revisões seguintes (não vira importante por ser achado novo).
        self.assertIn("issue", regua.SEMPRE_BLOQUEIA)

    def test_o_prompt_do_revisor_leva_os_pedidos(self):
        state = {"plan": "", "critique": {}, "pedidos_humanos": [{"by": "victor", "nota": "corrija o escapeXml"}]}
        with mock.patch.object(regua, "contexto", return_value={"issue": "i", "plano": "", "anteriores": ""}), \
             mock.patch.object(graph, "revisor_passadas", return_value=1):
            pedido = graph.pedido_da_revisao(JOB, {}, {"agent": "claude-code"}, state, 1)
        self.assertIn("corrija o escapeXml", pedido["prompt"])
        self.assertIn("Pedidos de mudança", pedido["prompt"])


if __name__ == "__main__":
    unittest.main()


class VisualInconclusivaAvisa(unittest.TestCase):
    """Vídeo, job 566: com a revisão humana já pedida, o aviso da conferência visual que não viu nada não aparecia."""

    def test_aviso_mesmo_com_revisao_humana(self):
        crit = {"verdict": "mudar", "findings": [], "visual_exigido": True, "visual_quadros": 5, "visual_vistos": 0,
                "visual": {"bate": None, "imagem_mostra": "não consegui ver"}}
        _, _, events = PedidosGuardados.review(self, {"human_review": True, "critique": crit}, {"approved": True, "by": "victor"})
        avisos = [e for e in events if e[1] == "warn" and "Conferência visual inconclusiva" in e[2]]
        self.assertEqual(len(avisos), 1)

    def test_sem_aviso_quando_viu(self):
        crit = {"verdict": "aprovar", "findings": [], "visual_exigido": True, "visual_quadros": 5, "visual_vistos": 5,
                "visual": {"bate": True}}
        _, _, events = PedidosGuardados.review(self, {"human_review": True, "critique": crit}, {"approved": True, "by": "victor"})
        self.assertFalse([e for e in events if "inconclusiva" in e[2]])
