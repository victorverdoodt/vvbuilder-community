"""O prompt de sistema do agente no esteira.yaml (prompt_sistema e sistema): validação, o que vai ao passo e o arquivo
exportado. O worker aplica em cada CLI (worker/tests/test_prompt_sistema.py). Sem banco:

    cd orchestrator && python3 -m unittest discover tests
"""

import unittest
from unittest import mock

import yaml

from app import esteira

SISTEMA = "Você é o agente de código da Acme. Leia antes de editar; rode os testes antes de dizer que terminou."


class PromptSistema(unittest.TestCase):
    def aplicar(self, agente: dict, step: str = "code", prompt: str = "PEDIDO"):
        p = esteira.validar_agentes({"dev": agente})["dev"]
        with mock.patch.object(esteira, "perfil", return_value=p):
            return esteira.aplicar_perfil({"repo": "loja", "agent": agente["cli"]}, step, {"prompt": prompt})

    def test_substituir_leva_o_texto_e_o_mandato_ao_sistema_e_o_pedido_fica_limpo(self):
        _, extra = self.aplicar({"cli": "codex", "persona": "Engenheira .NET.", "entrega": "PR pequeno.",
                                 "prompt_sistema": "substituir", "sistema": SISTEMA})
        self.assertEqual(extra["prompt"], "PEDIDO")
        self.assertEqual(extra["sistema"]["modo"], "substituir")
        texto = extra["sistema"]["texto"]
        pos = [texto.index(x) for x in (SISTEMA, "Quem você é", "Como entregar")]
        self.assertEqual(pos, sorted(pos))

    def test_anexar_sem_texto_leva_so_o_mandato(self):
        _, extra = self.aplicar({"cli": "claude-code", "persona": "Revisora chata.", "prompt_sistema": "anexar"})
        self.assertEqual(extra, {"prompt": "PEDIDO", "sistema": {"modo": "anexar", "texto": "## Quem você é nesta esteira\n\nRevisora chata."}})

    def test_sem_prompt_sistema_o_mandato_segue_no_pedido(self):
        _, extra = self.aplicar({"cli": "gemini", "persona": "P."})
        self.assertNotIn("sistema", extra)
        self.assertTrue(extra["prompt"].startswith("## Quem você é"))

    def test_recusa_modo_desconhecido_substituir_sem_texto_e_texto_sem_modo(self):
        for agente in ({"cli": "codex", "prompt_sistema": "trocar", "sistema": SISTEMA},
                       {"cli": "codex", "prompt_sistema": "substituir", "persona": "P."},
                       {"cli": "codex", "sistema": SISTEMA},
                       {"cli": "codex", "prompt_sistema": "anexar", "sistema": "x" * (esteira.SISTEMA_MAX + 1)}):
            with self.assertRaises(esteira.Invalido):
                esteira.validar_agentes({"dev": agente})

    def test_arquivo_exportado_le_de_volta(self):
        agentes = esteira.validar_agentes({"dev": {"cli": "opencode", "prompt_sistema": "substituir", "sistema": SISTEMA + "\nLinha 2."}})
        with mock.patch.object(esteira, "explicar", return_value={"sequencia": "só o PR", "etapas": []}):
            texto = esteira.para_yaml({"cliente": None, "nome": None, "agentes": agentes, "telemetria": None, "repositorios": []})
        self.assertEqual(esteira.validar_agentes(yaml.safe_load(texto)["agentes"]), agentes)
        self.assertIn("prompt de sistema: substituir", esteira._nome_agente(agentes["dev"]))


if __name__ == "__main__":
    unittest.main()
