"""O teste das chaves coladas no painel (agent_keys.testar): 401/403 é inválida, a chave nunca aparece no erro, rede
fora fica sem veredito. Sem rede (o urlopen é trocado por dublê).

    cd worker && python3 -m unittest discover tests
"""

import io
import json
import os
import unittest
import urllib.error

from vvbuilder_worker import agent_keys

CHAVE = "sk-teste-1234567890abcdef"


def recusa(codigo, corpo):
    def abrir(pedido, timeout):
        raise urllib.error.HTTPError(pedido.full_url, codigo, "x", {}, io.BytesIO(corpo))
    return abrir


class Testar(unittest.TestCase):
    def test_deepseek_401_e_invalida_sem_mostrar_a_chave(self):
        corpo = ('{"error": {"message": "Authentication Fails, Your api key: ' + CHAVE + ' is invalid"}}').encode()
        t = agent_keys.testar("DEEPSEEK_API_KEY", CHAVE, recusa(401, corpo))
        self.assertIs(t["ok"], False)
        self.assertIn("Authentication Fails", t["erro"])
        self.assertNotIn(CHAVE, t["erro"])

    def test_cabecalho_e_sucesso(self):
        vistos = []

        class R:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def abrir(pedido, timeout):
            vistos.append(pedido)
            return R()

        self.assertIs(agent_keys.testar("ANTHROPIC_API_KEY", CHAVE, abrir)["ok"], True)
        self.assertEqual(vistos[0].get_header("X-api-key"), CHAVE)
        self.assertNotIn(CHAVE, vistos[0].full_url)

    def test_429_rede_e_sem_regra(self):
        self.assertIsNone(agent_keys.testar("OPENAI_API_KEY", CHAVE, recusa(429, b"{}"))["ok"])

        def fora(pedido, timeout):
            raise OSError("sem rede")

        self.assertIn("não testada", agent_keys.testar("OPENAI_API_KEY", CHAVE, fora)["erro"])
        self.assertIsNone(agent_keys.testar("CLAUDE_CODE_OAUTH_TOKEN", CHAVE))
        self.assertIsNone(agent_keys.testar("OPENCODE_MODEL", "deepseek/x"))


    def test_anthropic_sem_credito_e_cota(self):
        # DW3, 04/11: a lista de modelos respondia com o crédito zerado, e o teste limpava a cota que o passo registrou.
        vistos = []

        def abrir(pedido, timeout):
            vistos.append(pedido)
            raise urllib.error.HTTPError(pedido.full_url, 400, "x", {}, io.BytesIO(
                b'{"type": "error", "error": {"type": "invalid_request_error", "message": "Your credit balance is too low to access the Anthropic API."}}'))
        t = agent_keys.testar("ANTHROPIC_API_KEY", CHAVE, abrir)
        self.assertIs(t["ok"], False)
        self.assertTrue(t["cota"])
        self.assertIn("credit balance is too low", t["erro"])
        self.assertEqual(vistos[0].full_url, "https://api.anthropic.com/v1/messages")
        self.assertEqual(vistos[0].get_method(), "POST")
        self.assertEqual(json.loads(vistos[0].data)["max_tokens"], 1)

    def test_deepseek_sem_saldo_e_cota(self):
        class R:
            status = 200

            def __init__(self, corpo):
                self.corpo = corpo

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return self.corpo
        sem = agent_keys.testar("DEEPSEEK_API_KEY", CHAVE, lambda p, timeout: R(b'{"is_available": false, "balance_infos": []}'))
        self.assertTrue(sem["cota"])
        self.assertIs(sem["ok"], False)
        com = agent_keys.testar("DEEPSEEK_API_KEY", CHAVE, lambda p, timeout: R(b'{"is_available": true}'))
        self.assertIs(com["ok"], True)


class OpenCodeGo(unittest.TestCase):
    def setUp(self):
        import os
        self.antes = os.environ.get("OPENCODE_MODEL")
        os.environ["OPENCODE_MODEL"] = "opencode-go/deepseek-v4"

    def tearDown(self):
        import os
        if self.antes is None:
            os.environ.pop("OPENCODE_MODEL", None)
        else:
            os.environ["OPENCODE_MODEL"] = self.antes

    def test_cota_esgotada_aparece_no_teste(self):
        vistos = []

        def abrir(pedido, timeout):
            vistos.append(pedido)
            raise urllib.error.HTTPError(pedido.full_url, 429, "x", {}, io.BytesIO(b'{"error": {"message": "Go usage limit exceeded"}}'))

        t = agent_keys.testar("OPENCODE_API_KEY", CHAVE, abrir)
        self.assertEqual((t["ok"], t["cota"]), (False, True))
        self.assertIn("usage limit", t["erro"])
        self.assertTrue(vistos[0].full_url.endswith("/chat/completions"))
        import json
        self.assertEqual(json.loads(vistos[0].data)["model"], "deepseek-v4")
        self.assertEqual(json.loads(vistos[0].data)["max_tokens"], 1)
        self.assertTrue(vistos[0].get_header("X-opencode-session"))  # sem ele o Go devolve 400

    def test_401_e_invalida_e_400_do_teste_nao_e_da_chave(self):
        self.assertIs(agent_keys.testar("OPENCODE_API_KEY", CHAVE, recusa(401, b'{"error": "bad key"}'))["ok"], False)
        t = agent_keys.testar("OPENCODE_API_KEY", CHAVE, recusa(400, b'{"error": "Request is missing x-opencode-session"}'))
        self.assertIsNone(t["ok"])

    def test_worker_em_outro_modelo_testa_com_o_primeiro_do_go(self):
        import json
        import os
        os.environ["OPENCODE_MODEL"] = "deepseek/deepseek-v4"
        vistos = []

        class Lista:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b'{"data": [{"id": "kimi-k2"}, {"id": "deepseek-v4"}]}'

            status = 200

        def abrir(pedido, timeout):
            vistos.append(pedido)
            return Lista()

        self.assertIs(agent_keys.testar("OPENCODE_API_KEY", CHAVE, abrir)["ok"], True)
        self.assertTrue(vistos[0].full_url.endswith("/models"))
        self.assertIsNone(vistos[0].get_header("Authorization"))
        self.assertEqual(json.loads(vistos[1].data)["model"], "kimi-k2")

    def test_reteste_de_tempos_em_tempos(self):
        from unittest import mock
        sem_chaves = {k: v for k, v in os.environ.items() if not k.endswith("_API_KEY")}
        with mock.patch.dict(agent_keys._applied, {"OPENCODE_API_KEY": {}}, clear=True), mock.patch.dict(os.environ, sem_chaves, clear=True), \
                mock.patch.object(agent_keys, "testar_mudadas") as testar, mock.patch.object(agent_keys, "_ultimo_teste", [100.0]):
            self.assertFalse(agent_keys.testar_de_novo(agora=100.0 + agent_keys.TESTE_S - 1))
            self.assertTrue(agent_keys.testar_de_novo(agora=100.0 + agent_keys.TESTE_S + 1))
        self.assertEqual(testar.call_args.args[0], ["OPENCODE_API_KEY"])

    def test_reteste_inclui_a_chave_do_ambiente(self):
        # DW3, 05/11: a DEEPSEEK_API_KEY do env do worker (não do painel) nunca era testada; a cota ficava marcada.
        from unittest import mock
        sem_chaves = {k: v for k, v in os.environ.items() if not k.endswith("_API_KEY")}
        with mock.patch.dict(agent_keys._applied, {}, clear=True), mock.patch.dict(os.environ, {**sem_chaves, "DEEPSEEK_API_KEY": "x"}, clear=True), \
                mock.patch.object(agent_keys, "testar_mudadas") as testar, mock.patch.object(agent_keys, "_ultimo_teste", [0.0]):
            self.assertTrue(agent_keys.testar_de_novo(agora=agent_keys.TESTE_S + 1))
        self.assertEqual(testar.call_args.args[0], ["DEEPSEEK_API_KEY"])

    def test_a_chave_do_ambiente_fica_nos_testes(self):
        from unittest import mock
        with mock.patch.dict(agent_keys._applied, {}, clear=True), mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "x"}), \
                mock.patch.dict(agent_keys.testes, {}, clear=True), mock.patch.object(agent_keys, "_ultimo_teste", [0.0]), \
                mock.patch.object(agent_keys, "testar", return_value={"ok": True, "status": 200, "erro": None, "em": "t"}), \
                mock.patch.object(agent_keys.threading, "Thread", side_effect=lambda target, daemon: mock.Mock(start=target)):
            agent_keys.testar_mudadas(["DEEPSEEK_API_KEY"])
            self.assertIs(agent_keys.testes["DEEPSEEK_API_KEY"]["ok"], True)

if __name__ == "__main__":
    unittest.main()
