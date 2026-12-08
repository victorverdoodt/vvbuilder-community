"""O MCP visao vale para qualquer modelo do passo quando o projeto tem modelo_visao. Vídeo, job 530 (10/11): o Revisor
Nemotron recebeu só kit e midia, e a conferência visual "aprovou" sem ver nenhum quadro.

    WORKER_DATA=$(mktemp -d) python3 -m unittest discover tests
"""

import unittest

from vvbuilder_worker import steps  # noqa: F401 - carrega os módulos na ordem certa
from vvbuilder_worker import mcps


class VisaoQualquerModelo(unittest.TestCase):
    def test_liberado_para_outros_modelos(self):
        for modelo in ("nvidia/nvidia/nemotron-3-ultra-550b-a55b", "opencode-go/minimax-m2.5", "deepseek/deepseek-v4-pro"):
            self.assertTrue(mcps.liberado(mcps.CATALOGO["visao"], modelo), modelo)

    def test_entra_com_o_modelo_visao_do_projeto_e_fora_da_investigacao(self):
        task = {"step": "critique", "projeto": {"id": 9, "modelo_visao": "nvidia/meta/llama-3.2-90b-vision-instruct"}}
        self.assertIn("visao", mcps.do_passo(task, ""))
        self.assertIn("visao", steps.mcp_externos({**task, "_mcps": mcps.do_passo(task, "")}))
        self.assertNotIn("visao", mcps.do_passo({"step": "critique", "projeto": {"id": 9}}, ""))


if __name__ == "__main__":
    unittest.main()
