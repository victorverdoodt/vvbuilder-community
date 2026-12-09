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


def banco(gravado=False, regra_repo=None, workers=(PRONTO,)):
    def one(sql, *a):
        if "FROM settings" in sql:
            return {"?column?": 1} if gravado else None
        if "FROM repos" in sql:
            return {"esteira": {"regras": regra_repo or {}}}
        return None
    return mock.patch.multiple(db, one=mock.Mock(side_effect=one), q=mock.Mock(return_value=list(workers)))


class AgentePadrao(unittest.TestCase):
    def test_padrao_de_fabrica_vira_a_cli_pronta(self):
        with banco():
            self.assertEqual(esteira.agente_padrao("demo-api", {"default_agent": "simulado"}), "claude-code")

    def test_sem_cli_pronta_fica_o_simulado(self):
        with banco(workers=({"info": {"capabilities": [{"id": "simulado", "installed": True, "configured": True}]}},)):
            self.assertEqual(esteira.agente_padrao("demo-api", {"default_agent": "simulado"}), "simulado")

    def test_simulado_gravado_no_painel_vale(self):
        with banco(gravado=True):
            self.assertEqual(esteira.agente_padrao("demo-api", {"default_agent": "simulado"}), "simulado")

    def test_simulado_na_esteira_do_repositorio_vale(self):
        with banco(regra_repo={"default_agent": "simulado"}):
            self.assertEqual(esteira.agente_padrao("demo-api", {"default_agent": "simulado"}), "simulado")

    def test_outro_padrao_nao_muda(self):
        with banco():
            self.assertEqual(esteira.agente_padrao("demo-api", {"default_agent": "codex"}), "codex")


if __name__ == "__main__":
    unittest.main()
