"""Chave de IA por conta e por cliente no cofre (agent_keys.py): os nomes "VAR@conta" e "VAR@cliente:nome", o roteador
que só manda o passo à CLI que tem a chave do escopo, e a conta de chave gerada a partir dos workers. Sem banco:

    cd orchestrator && python3 -m unittest tests.test_cofre_escopo
"""

import unittest
from unittest import mock

from fastapi import HTTPException

from app import agent_keys, contas, roteador

ENV_OK = {"v": 1, "epk": "QUJD", "iv": "QUJD", "data": "QUJD", "tag": "QUJD"}


class Nomes(unittest.TestCase):
    def put(self, nome):
        writes = []
        with mock.patch.object(agent_keys, "recipients", return_value=[{"name": "w1"}]), \
             mock.patch.object(agent_keys.db, "q", side_effect=lambda *a: writes.append(a) or []), \
             mock.patch.object(agent_keys.db, "log"):
            agent_keys.set_key(nome, agent_keys.Sealed(sealed={"w1": ENV_OK}))
        return writes

    def test_grava_a_chave_da_conta_e_a_do_cliente(self):
        self.assertEqual(self.put("ANTHROPIC_API_KEY@empresa")[0][2], "ANTHROPIC_API_KEY@empresa")
        self.assertEqual(self.put("OPENAI_API_KEY@cliente:acme")[0][2], "OPENAI_API_KEY@cliente:acme")

    def test_recusa_escopo_ruim(self):
        for ruim in ("ANTHROPIC_API_KEY@", "ANTHROPIC_API_KEY@Empresa", "PATH@empresa", "OPENCODE_MODEL@empresa",
                     "ANTHROPIC_API_KEY@cliente:Acme", "ANTHROPIC_API_KEY@a/b"):
            with self.assertRaises(HTTPException, msg=ruim):
                self.put(ruim)

    def test_separar(self):
        self.assertEqual(agent_keys.separar("ANTHROPIC_API_KEY@cliente:acme"), ("ANTHROPIC_API_KEY", "cliente:acme"))
        self.assertEqual(agent_keys.separar("ANTHROPIC_API_KEY"), ("ANTHROPIC_API_KEY", None))


def caps(**extra):
    return {"claude-code": {"id": "claude-code", "installed": True, "configured": True, "keys": [], **extra},
            "opencode": {"id": "opencode", "installed": True, "configured": True, "keys": ["DEEPSEEK_API_KEY"],
                         "escopos": {"cliente:acme": ["ANTHROPIC_API_KEY"]}, "sem_escopo": True}}


class Pronto(unittest.TestCase):
    def test_cli_so_com_chave_de_escopo(self):
        c = caps(escopos={"empresa": ["ANTHROPIC_API_KEY"], "cliente:acme": ["ANTHROPIC_API_KEY"]}, sem_escopo=False, contas=["empresa"])
        self.assertTrue(roteador._pronto("claude-code", "m", c, "empresa"))
        self.assertTrue(roteador._pronto("claude-code", "m", c, None, {"nome": "acme", "so_propria": False}))
        self.assertFalse(roteador._pronto("claude-code", "m", c, None, {"nome": "beta", "so_propria": False}))
        self.assertFalse(roteador._pronto("claude-code", "m", c))

    def test_cliente_que_so_usa_a_chave_dele(self):
        acme = {"nome": "acme", "so_propria": True}
        self.assertFalse(roteador._pronto("claude-code", "m", caps(), None, acme))  # só a do operador
        self.assertFalse(roteador._pronto("opencode", "deepseek/deepseek-flash", caps(), None, acme))
        self.assertTrue(roteador._pronto("opencode", "anthropic/claude-haiku-5-5", caps(), None, acme))
        self.assertTrue(roteador._pronto("opencode", "deepseek/deepseek-flash", caps(), None, {"nome": "acme", "so_propria": False}))

    def test_claude_pelo_opencode_com_a_chave_do_cliente(self):
        self.assertFalse(roteador._pronto("opencode", "anthropic/claude-haiku-5-5", caps()))
        self.assertTrue(roteador._pronto("opencode", "anthropic/claude-haiku-5-5", caps(), None, {"nome": "acme", "so_propria": False}))

    def test_escolher_le_o_cliente_so_quando_precisa(self):
        with mock.patch.object(roteador.db, "settings", return_value={"roteador": {"niveis": {"simples": ["claude-code:m"]}}}), \
             mock.patch.object(roteador, "cliente_do_job") as cliente, \
             mock.patch("app.esteira.perfil", return_value=None):
            rota = roteador.escolher({"id": 1, "repo": "loja"}, "simples", "t", caps={"claude-code": caps()["claude-code"]},
                                     sem=set(), leituras=[])
        self.assertEqual(rota["agent"], "claude-code")
        cliente.assert_not_called()


class Geradas(unittest.TestCase):
    def test_conta_de_chave_do_cofre(self):
        workers = [{"name": "w1", "info": {"capabilities": [
            {"id": "claude-code", "installed": True, "configured": True, "contas": ["empresa"],
             "escopos": {"empresa": ["ANTHROPIC_API_KEY"], "cliente:acme": ["ANTHROPIC_API_KEY"]}}]}}]
        g = {c["id"]: c for c in contas.geradas(workers)}
        self.assertEqual(g["empresa"]["tipo"], "chave")
        self.assertEqual(g["empresa"]["chave"], "ANTHROPIC_API_KEY@empresa")
        self.assertEqual(g["empresa"]["clis"], ["claude-code"])
        self.assertNotIn("cliente:acme", g)


if __name__ == "__main__":
    unittest.main()
