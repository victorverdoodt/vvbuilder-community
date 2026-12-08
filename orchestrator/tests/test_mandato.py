"""O mandato do agente no esteira.yaml (comunicacao, escopo, entrega): validação, o arquivo exportado e a abertura do
prompt. Sem banco:

    cd orchestrator && python3 -m unittest discover tests
"""

import unittest
from unittest import mock

import yaml

from app import esteira

AGENTE = {"cli": "opencode", "modelo": "deepseek/deepseek-chat", "persona": "Engenheira sênior .NET.",
          "comunicacao": "Frases curtas, sem jargão; o detalhe fica no PR.",
          "escopo": "Só o backend; migration nova pede aprovação.",
          "entrega": "Um PR por issue, com teste da regra nova."}


class Mandato(unittest.TestCase):
    def test_valida_e_guarda_os_tres_textos(self):
        p = esteira.validar_agentes({"dev": AGENTE})["dev"]
        for k in ("comunicacao", "escopo", "entrega"):
            self.assertEqual(p[k], AGENTE[k])

    def test_recusa_texto_vazio_longo_ou_que_nao_e_texto(self):
        for v in ("  ", "x" * (esteira.MANDATO_MAX + 1), ["lista"]):
            with self.assertRaises(esteira.Invalido):
                esteira.validar_agentes({"dev": {"cli": "opencode", "escopo": v}})

    def test_abertura_do_prompt_na_ordem_persona_comunicacao_escopo_entrega(self):
        p = esteira.validar_agentes({"dev": AGENTE})["dev"]
        job = {"repo": "loja", "agent": "opencode"}
        with mock.patch.object(esteira, "perfil", return_value=p):
            model, extra = esteira.aplicar_perfil(job, "plan", {"prompt": "PEDIDO"})
        texto = extra["prompt"]
        self.assertEqual(model, {"model": "deepseek/deepseek-chat"})
        pos = [texto.index(x) for x in ("Quem você é", "Como falar", "O que é e o que não é seu", "Como entregar", "PEDIDO")]
        self.assertEqual(pos, sorted(pos))
        self.assertTrue(texto.startswith("## Quem você é nesta esteira"))

    def test_so_mandato_sem_persona_tambem_abre_o_prompt(self):
        p = esteira.validar_agentes({"dev": {"cli": "opencode", "entrega": "PR pequeno."}})["dev"]
        with mock.patch.object(esteira, "perfil", return_value=p):
            _, extra = esteira.aplicar_perfil({"repo": "loja", "agent": "opencode"}, "fix", {"prompt": "P"})
        self.assertEqual(extra["prompt"], "## Como entregar\n\nPR pequeno.\n\n---\n\nP")

    def test_outra_cli_no_job_roda_pura(self):
        p = esteira.validar_agentes({"dev": AGENTE})["dev"]
        with mock.patch.object(esteira, "perfil", return_value=p):
            self.assertEqual(esteira.aplicar_perfil({"repo": "loja", "agent": "codex"}, "plan", {"prompt": "P"}), ({}, {"prompt": "P"}))

    def test_arquivo_exportado_le_de_volta_o_mandato(self):
        agentes = esteira.validar_agentes({"dev": AGENTE})
        with mock.patch.object(esteira, "explicar", return_value={"sequencia": "só o PR", "etapas": []}):
            texto = esteira.para_yaml({"cliente": None, "nome": None, "agentes": agentes, "telemetria": None, "repositorios": []})
        self.assertEqual(esteira.validar_agentes(yaml.safe_load(texto)["agentes"]), agentes)
        self.assertIn("mandato: comunicacao, escopo, entrega", esteira._nome_agente(agentes["dev"]))


if __name__ == "__main__":
    unittest.main()
