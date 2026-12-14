"""As formas de entrar das CLIs no orquestrador (autenticacao.py) e a conta cadastrada com uma delas (contas.py): o
catálogo que os workers mandam, a validação da conta, o que vai para cada worker e o que falta para a conta ficar pronta.
Sem banco (o db é trocado por dublês):

    cd orchestrator && python3 -m unittest tests.test_contas_formas
"""

import unittest
from unittest import mock

from app import agent_keys, autenticacao, contas

METODOS = [
    {"id": "assinatura", "rotulo": "Assinatura", "forma": "login", "entrar": "CLAUDE_CONFIG_DIR={pasta} claude auth login", "janelas": ["5h", "7d"]},
    {"id": "api", "rotulo": "Chave da API", "forma": "chave", "segredos": [{"var": "ANTHROPIC_API_KEY"}]},
    {"id": "bedrock", "rotulo": "Amazon Bedrock", "forma": "direto", "cobranca": "nuvem", "aviso": "o agente lê",
     "segredos": [{"var": "AWS_BEARER_TOKEN_BEDROCK", "rotulo": "Chave do Bedrock"}],
     "campos": [{"var": "AWS_REGION", "rotulo": "Região"}, {"var": "ANTHROPIC_MODEL", "rotulo": "Modelo", "opcional": True}]},
]
WORKERS = [
    {"name": "pc", "online": True, "info": {"autenticacao": {"claude-code": {"rotulo": "Claude Code", "varias_contas": True, "metodos": METODOS}},
                                             "capabilities": [{"id": "claude-code", "installed": True, "configured": True, "contas": ["trabalho"]}]}},
    {"name": "nuvem", "online": False, "info": {"autenticacao": {"claude-code": {"rotulo": "Velho", "metodos": []}},
                                                 "capabilities": [{"id": "claude-code", "installed": True, "configured": False}]}},
]
CAT = autenticacao.catalogo(WORKERS)


class Catalogo(unittest.TestCase):
    def test_o_mais_recente_vale_e_cada_maquina_aparece(self):
        self.assertEqual(CAT["claude-code"]["rotulo"], "Claude Code")
        self.assertEqual([(m["nome"], m["online"], m["pronta"]) for m in CAT["claude-code"]["maquinas"]], [("pc", True, True), ("nuvem", False, False)])
        self.assertEqual(autenticacao.segredos_declarados(CAT), {"ANTHROPIC_API_KEY", "AWS_BEARER_TOKEN_BEDROCK"})


class Validar(unittest.TestCase):
    def v(self, c):
        return contas.validar_contas([c], CAT)[0]

    def test_conta_de_login_pede_a_maquina_e_ganha_a_pasta(self):
        with self.assertRaises(ValueError) as e:
            self.v({"id": "trabalho", "cli": "claude-code", "metodo": "assinatura"})
        self.assertIn("maquina", str(e.exception))
        c = self.v({"id": "trabalho", "cli": "claude-code", "metodo": "assinatura", "maquina": "pc"})
        self.assertEqual((c["forma"], c["tipo"], c["pasta"]), ("login", "login", ".vvbuilder/contas/trabalho"))

        # A tela manda de volta a lista que leu (com a "forma" gravada): a forma é recalculada pelo catálogo.
        de_novo = self.v({**c, "forma": "direto"})
        self.assertEqual(de_novo["forma"], "login")

    def test_conta_direta_guarda_so_os_campos(self):
        c = self.v({"id": "aws", "cli": "claude-code", "metodo": "bedrock", "config": {"AWS_REGION": " us-east-1 ", "ANTHROPIC_MODEL": ""}})
        self.assertEqual((c["forma"], c["tipo"], c["config"]), ("direto", "chave", {"AWS_REGION": "us-east-1"}))
        for config, trecho in (({"AWS_BEARER_TOKEN_BEDROCK": "abc"}, "segredo"), ({"PATH": "/x"}, "não é campo"), ({"aws": "1"}, "config")):
            with self.subTest(config=config), self.assertRaises(ValueError) as e:
                self.v({"id": "aws", "cli": "claude-code", "metodo": "bedrock", "config": config})
            self.assertIn(trecho, str(e.exception))

    def test_forma_que_a_cli_nao_tem(self):
        with self.assertRaises(ValueError) as e:
            self.v({"id": "x", "cli": "claude-code", "metodo": "magica"})
        self.assertIn("assinatura, api, bedrock", str(e.exception))
        # CLI fora do catálogo (worker desligado há muito): a conta fica como veio.
        self.assertEqual(self.v({"id": "x", "cli": "qwen", "metodo": "oauth"})["metodo"], "oauth")


class ParaOWorker(unittest.TestCase):
    def test_login_so_na_maquina_dele_e_direta_em_todas(self):
        cadastradas = contas.validar_contas([{"id": "trabalho", "cli": "claude-code", "metodo": "assinatura", "maquina": "pc"},
                                             {"id": "aws", "cli": "claude-code", "metodo": "bedrock", "config": {"AWS_REGION": "us-east-1"}},
                                             {"id": "velha", "tipo": "chave", "provedor": "anthropic"}], CAT)
        with mock.patch.object(contas.db, "settings", return_value={"contas": cadastradas}):
            self.assertEqual([c["id"] for c in contas.para_worker("pc")], ["trabalho", "aws"])
            self.assertEqual([c["id"] for c in contas.para_worker("nuvem")], ["aws"])
            self.assertEqual(contas.para_worker("nuvem")[0], {"id": "aws", "cli": "claude-code", "metodo": "bedrock", "forma": "direto",
                                                              "config": {"AWS_REGION": "us-east-1"}})


class Situacao(unittest.TestCase):
    def test_o_que_falta_para_cada_conta(self):
        login = {"id": "pessoal", "cli": "claude-code", "metodo": "assinatura", "maquina": "pc", "pasta": ".vvbuilder/contas/pessoal"}
        contas._situacao(login, CAT, set())
        self.assertFalse(login["pronta"])
        self.assertEqual(login["faltam"][0]["comando"], "CLAUDE_CONFIG_DIR=~/.vvbuilder/contas/pessoal claude auth login")
        self.assertEqual(login["janelas_do_plano"], ["5h", "7d"])
        pronta = {"id": "trabalho", "cli": "claude-code", "metodo": "assinatura", "maquina": "pc"}
        contas._situacao(pronta, CAT, set())
        self.assertEqual((pronta["pronta"], pronta["faltam"]), (True, []))
        aws = {"id": "aws", "cli": "claude-code", "metodo": "bedrock", "config": {}}
        contas._situacao(aws, CAT, set())
        self.assertEqual([(f["o_que"], f["var"]) for f in aws["faltam"]], [("segredo", "AWS_BEARER_TOKEN_BEDROCK"), ("campo", "AWS_REGION")])
        self.assertEqual(aws["aviso"], "o agente lê")
        aws["config"] = {"AWS_REGION": "us-east-1"}
        contas._situacao(aws, CAT, {"AWS_BEARER_TOKEN_BEDROCK@aws"})
        self.assertEqual(aws["faltam"], [])


class Cofre(unittest.TestCase):
    def test_segredo_das_formas_so_com_a_conta(self):
        with mock.patch.object(autenticacao, "catalogo", return_value=CAT):
            self.assertTrue(agent_keys.valido("AWS_BEARER_TOKEN_BEDROCK@aws"))
            self.assertFalse(agent_keys.valido("AWS_BEARER_TOKEN_BEDROCK"))
            self.assertFalse(agent_keys.valido("AWS_BEARER_TOKEN_BEDROCK@cliente:acme"))
            self.assertFalse(agent_keys.valido("PATH@aws"))
            self.assertTrue(agent_keys.valido("ANTHROPIC_API_KEY@cliente:acme"))


if __name__ == "__main__":
    unittest.main()
