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


class SistemaCoder(unittest.TestCase):
    """O prompt próprio do Coder no lugar do da CLI (esteira.sistema_padrao, mecanismo sistema_coder)."""
    JOB = {"repo": "loja", "agent": "claude-code"}

    def padrao(self, step="code", agente="claude-code", extra=None, ligado=True):
        with mock.patch.object(esteira, "perfil", side_effect=AssertionError("sem banco: o perfil já veio do aplicar_perfil")):
            return esteira.sistema_padrao(self.JOB, step, agente, extra if extra is not None else {"prompt": "P"}, ligado)

    def test_code_e_fix_no_claude_code_substituem_pelo_prompt_proprio(self):
        for step in ("code", "fix"):
            extra = self.padrao(step)
            self.assertEqual(extra["prompt"], "P")
            self.assertEqual(extra["sistema"], {"modo": "substituir", "texto": esteira.sistema_coder()})
        self.assertIn("Resposta final", esteira.sistema_coder())

    def test_fica_o_da_cli_fora_do_code_e_do_fix_noutra_cli_desligado_ou_no_braco_puro(self):
        for kw in ({"step": "plan"}, {"step": "critique"}, {"agente": "codex"}, {"agente": "opencode"}, {"ligado": False},
                   {"extra": {"prompt": "P", "puro": True}}):
            self.assertNotIn("sistema", self.padrao(**kw), kw)

    def test_o_do_agente_da_esteira_vale_por_cima(self):
        proprio = {"modo": "anexar", "texto": "Da Acme."}
        self.assertEqual(self.padrao(extra={"prompt": "P", "sistema": proprio})["sistema"], proprio)

    def test_prompt_sistema_cli_fica_com_o_da_cli_e_o_mandato_no_pedido(self):
        p = esteira.validar_agentes({"dev": {"cli": "claude-code", "persona": "P.", "prompt_sistema": "cli"}})["dev"]
        self.assertEqual(p["prompt_sistema"], "cli")
        with mock.patch.object(esteira, "perfil", return_value=p):
            _, extra = esteira.aplicar_perfil(self.JOB, "code", {"prompt": "PEDIDO"})
        self.assertTrue(extra["prompt"].startswith("## Quem você é"))
        final = self.padrao(extra=extra)
        self.assertNotIn("sistema", final)
        self.assertNotIn(esteira.MARCA_SISTEMA_CLI, final)
        with self.assertRaises(esteira.Invalido):
            esteira.validar_agentes({"dev": {"cli": "claude-code", "prompt_sistema": "cli", "sistema": SISTEMA}})

    def test_mecanismo_ligado_por_padrao(self):
        from app import mecanismos
        self.assertTrue(mecanismos.padrao()["sistema_coder"])


if __name__ == "__main__":
    unittest.main()
