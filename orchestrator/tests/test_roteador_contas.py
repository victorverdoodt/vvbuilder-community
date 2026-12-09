"""Contas a mais da mesma CLI no roteador (cli:modelo@conta): o candidato só vale no worker que tem a pasta da conta, a
rota leva a conta ao worker e a cota recusada de uma conta não tira a conta padrão. Sem banco:

    cd orchestrator && python3 -m unittest tests.test_roteador_contas
"""

import unittest
from unittest import mock

from app import esteira, roteador


def caps(contas=None):
    c = {"id": "claude-code", "installed": True, "configured": True}
    if contas is not None:
        c["contas"] = contas
    return {"claude-code": c}


CFG = {"niveis": {"simples": ["claude-code:claude-haiku-5-5@trabalho", "claude-code:claude-haiku-5-5"]}}


class Separar(unittest.TestCase):
    def test_separa_a_conta_do_candidato(self):
        self.assertEqual(roteador.separar("claude-code:claude-haiku-5-5@trabalho"), ("claude-code:claude-haiku-5-5", "trabalho"))
        self.assertEqual(roteador.separar("codex@pessoal"), ("codex", "pessoal"))
        self.assertEqual(roteador.separar("codex:gpt-5"), ("codex:gpt-5", None))
        self.assertEqual(roteador.candidato("claude-code:claude-haiku-5-5@trabalho"), ("claude-code", "claude-haiku-5-5"))
        self.assertTrue(roteador.valido("codex:gpt-5@b"))
        self.assertFalse(roteador.valido("codex:gpt-5@B maiúsculo"))

    def test_a_cota_da_conta_a_mais_e_dela(self):
        self.assertEqual(roteador.conta("claude-code", "claude-haiku-5-5@trabalho"), "@trabalho")
        self.assertEqual(roteador.conta("claude-code", "claude-haiku-5-5"), "claude-code")


class Pronto(unittest.TestCase):
    def test_conta_so_no_worker_que_tem_a_pasta(self):
        self.assertTrue(roteador._pronto("claude-code", "m", caps(["trabalho"]), "trabalho"))
        self.assertFalse(roteador._pronto("claude-code", "m", caps(), "trabalho"))
        self.assertFalse(roteador._pronto("claude-code", "m", caps(["outra"]), "trabalho"))
        self.assertTrue(roteador._pronto("claude-code", "m", caps()))


class Escolher(unittest.TestCase):
    def escolher(self, prontos, **kw):
        with mock.patch.object(roteador.db, "settings", return_value={"roteador": CFG}), \
             mock.patch.object(esteira, "perfil", return_value=None):
            return roteador.escolher({"id": 7, "repo": "loja"}, "simples", "m", caps=prontos, **{"sem": set(), **kw})

    def test_a_rota_leva_a_conta(self):
        r = self.escolher(caps(["trabalho"]))
        self.assertEqual((r["agent"], r["model"], r.get("conta")), ("claude-code", "claude-haiku-5-5", "trabalho"))

    def test_sem_a_pasta_cai_na_conta_padrao(self):
        r = self.escolher(caps())
        self.assertEqual((r["model"], r.get("conta")), ("claude-haiku-5-5", None))

    def test_conta_recusada_nao_tira_a_padrao(self):
        r = self.escolher(caps(["trabalho"]), recusados={("claude-code", "claude-haiku-5-5@trabalho")})
        self.assertEqual((r["model"], r.get("conta")), ("claude-haiku-5-5", None))


if __name__ == "__main__":
    unittest.main()
