"""O agente de um trabalho novo sem agente escolhido (esteira.agente_padrao). No PC do Victor (09/12), "Agente padrão"
abriu a execução no simulado com o Claude Code pronto: o default_agent de fábrica é "simulado". Agora o padrão de fábrica
dá lugar à primeira CLI pronta nos workers online; o que alguém gravou (painel ou esteira do repositório) vale. Sem banco:

    cd orchestrator && python3 -m unittest tests.test_agente_padrao
"""

import unittest
from unittest import mock

from app import db, esteira

PRONTO = {"info": {"capabilities": [
    {"id": "simulado", "installed": True, "configured": True},
    {"id": "codex", "installed": True, "configured": False},
    {"id": "claude-code", "installed": True, "configured": True}]}}


def banco(painel=None, regra_repo=None, workers=(PRONTO,)):
    """settings do painel (o que foi gravado por cima do padrão), a esteira do repositório e os workers online."""
    return mock.patch.multiple(db, settings=mock.Mock(return_value={**db.DEFAULT_SETTINGS, **(painel or {})}),
                               one=mock.Mock(return_value={"esteira": {"regras": regra_repo or {}}}),
                               q=mock.Mock(return_value=list(workers)))


class AgentePadrao(unittest.TestCase):
    def test_padrao_de_fabrica_vira_a_cli_pronta(self):
        with banco():
            self.assertEqual(esteira.agente_padrao("demo-api"), "claude-code")

    def test_sem_cli_pronta_fica_o_simulado(self):
        with banco(workers=({"info": {"capabilities": [{"id": "simulado", "installed": True, "configured": True}]}},)):
            self.assertEqual(esteira.agente_padrao("demo-api"), "simulado")

    def test_outro_agente_gravado_no_painel_vale(self):
        with banco(painel={"default_agent": "codex"}):
            self.assertEqual(esteira.agente_padrao("demo-api"), "codex")

    def test_simulado_na_esteira_do_repositorio_vale(self):
        with banco(regra_repo={"default_agent": "simulado"}):
            self.assertEqual(esteira.agente_padrao("demo-api"), "simulado")

    def test_regras_sem_a_marca_de_fabrica_nao_mudam(self):
        # Quem passa as regras prontas (um teste que troca esteira.regras) fica com o agente delas.
        with banco():
            self.assertEqual(esteira.agente_padrao("demo-api", {"default_agent": "simulado"}), "simulado")


if __name__ == "__main__":
    unittest.main()
