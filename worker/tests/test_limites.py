"""Os limites de uso dos planos lidos das respostas do provedor (limites.py): as janelas da assinatura do Claude e do
ChatGPT, o limite diário do OpenRouter, o reset de um 429 de qualquer provedor e o saldo do teste da chave. Sem rede.

    cd worker && python3 -m unittest discover tests
"""

import io
import unittest
import urllib.error

from vvbuilder_worker import agent_keys, limites

AGORA = 1_764_000_000.0  # 2025-11-24T16:00:00Z


def iso(epoch):
    return limites._iso(epoch)


class Cabecalhos(unittest.TestCase):
    def test_assinatura_do_claude_tem_as_duas_janelas(self):
        h = {"anthropic-ratelimit-unified-status": "allowed_warning",
             "anthropic-ratelimit-unified-5h-utilization": "0.92", "anthropic-ratelimit-unified-5h-reset": str(int(AGORA + 3600)),
             "anthropic-ratelimit-unified-5h-status": "allowed_warning",
             "anthropic-ratelimit-unified-7d-utilization": "0.4", "anthropic-ratelimit-unified-7d-reset": str(int(AGORA + 86400 * 3)),
             "anthropic-ratelimit-unified-overage-status": "rejected", "content-type": "text/event-stream"}
        ls = {l["janela"]: l for l in limites.dos_cabecalhos("anthropic", 200, h, agora=AGORA)}
        self.assertEqual(set(ls), {"5h", "7d"})  # o "overage" e o status geral não são janela
        self.assertEqual(ls["5h"]["usado"], 92.0)
        self.assertEqual(ls["5h"]["reset"], iso(AGORA + 3600))
        self.assertFalse(ls["5h"]["bloqueado"])
        self.assertEqual(ls["7d"]["fonte"], "cabecalho")

    def test_claude_recusando(self):
        h = [("anthropic-ratelimit-unified-5h-utilization", "1.0"), ("anthropic-ratelimit-unified-5h-status", "rejected"),
             ("anthropic-ratelimit-unified-5h-reset", str(int(AGORA + 600)))]
        (l,) = limites.dos_cabecalhos("anthropic", 429, h, agora=AGORA)
        self.assertTrue(l["bloqueado"])  # o 429 genérico não entra por cima da janela que já diz que recusa

    def test_chatgpt_no_codex(self):
        h = {"x-codex-primary-used-percent": "35", "x-codex-primary-window-minutes": "300", "x-codex-primary-reset-after-seconds": "1200",
             "x-codex-secondary-used-percent": "100", "x-codex-secondary-window-minutes": "10080", "x-codex-secondary-reset-at": str(int(AGORA + 86400))}
        ls = {l["janela"]: l for l in limites.dos_cabecalhos("openai", 200, h, agora=AGORA)}
        self.assertEqual(ls["primary-300min"]["reset"], iso(AGORA + 1200))
        self.assertTrue(ls["secondary-10080min"]["bloqueado"])

    def test_limite_diario_do_openrouter_em_milissegundos(self):
        h = {"X-RateLimit-Limit": "50", "X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(int((AGORA + 7200) * 1000))}
        (l,) = limites.dos_cabecalhos("openrouter", 429, h, agora=AGORA)
        self.assertEqual((l["janela"], l["usado"], l["bloqueado"]), ("pedidos", 100.0, True))
        self.assertEqual(l["reset"], iso(AGORA + 7200))

    def test_resposta_comum_nao_vira_leitura(self):
        self.assertEqual(limites.dos_cabecalhos("deepseek", 200, {"content-type": "application/json"}, agora=AGORA), [])


class Recusa429(unittest.TestCase):
    def test_retry_after_em_segundos_e_em_data(self):
        (l,) = limites.dos_cabecalhos("opencode", 429, {"Retry-After": "3600"}, agora=AGORA)
        self.assertEqual((l["janela"], l["fonte"], l["reset"]), ("429", "429", iso(AGORA + 3600)))
        (l,) = limites.dos_cabecalhos("opencode", 429, {"Retry-After": "Wed, 26 Nov 2025 10:00:00 GMT"}, agora=AGORA)
        self.assertEqual(l["reset"], "2025-11-26T10:00:00Z")

    def test_corpo_do_gemini_e_texto_de_espera(self):
        corpo = '{"error": {"code": 429, "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "52s"}]}}'
        (l,) = limites.dos_cabecalhos("gemini", 429, {}, corpo, agora=AGORA)
        self.assertEqual(l["reset"], iso(AGORA + 52))
        (l,) = limites.dos_cabecalhos("opencode", 429, {}, "Go usage limit exceeded, reset after 2h3m", agora=AGORA)
        self.assertEqual(l["reset"], iso(AGORA + 2 * 3600 + 180))
        self.assertEqual(limites.reset_do_texto("quota resets at 2025-11-25T08:00:00Z", AGORA), 1_764_057_600.0)

    def test_sem_hora_de_volta(self):
        (l,) = limites.dos_cabecalhos("nvidia", 429, {}, "Too Many Requests", agora=AGORA)
        self.assertIsNone(l["reset"])
        self.assertTrue(l["bloqueado"])


class Saldo(unittest.TestCase):
    def test_deepseek(self):
        (l,) = limites.do_saldo("deepseek", b'{"is_available": true, "balance_infos": [{"currency": "USD", "total_balance": "4.20"}]}', AGORA)
        self.assertEqual((l["saldo"], l["moeda"], l["bloqueado"]), (4.2, "USD", False))
        (l,) = limites.do_saldo("deepseek", b'{"is_available": false, "balance_infos": []}', AGORA)
        self.assertTrue(l["bloqueado"])

    def test_openrouter(self):
        (l,) = limites.do_saldo("openrouter", b'{"data": {"limit": 10, "usage": 7.5, "limit_remaining": 2.5}}', AGORA)
        self.assertEqual((l["janela"], l["usado"], l["saldo"]), ("credito", 75.0, 2.5))
        self.assertEqual(limites.do_saldo("openrouter", b'{"data": {"limit": null, "usage": null}}', AGORA), [])
        self.assertEqual(limites.do_saldo("openrouter", b"nao e json", AGORA), [])


class Guarda(unittest.TestCase):
    def setUp(self):
        limites._atual.clear()

    def test_a_mais_nova_fica_e_a_velha_sai(self):
        limites.registrar(limites.dos_cabecalhos("anthropic", 200, {"anthropic-ratelimit-unified-5h-utilization": "0.1"}, agora=AGORA))
        limites.registrar(limites.dos_cabecalhos("anthropic", 200, {"anthropic-ratelimit-unified-5h-utilization": "0.2"}, agora=AGORA + 60))
        self.assertEqual([l["usado"] for l in limites.para_heartbeat(AGORA + 120)], [20.0])
        self.assertEqual(limites.para_heartbeat(AGORA + limites.GUARDA_S + 3600), [])

    def test_leitura_ruim_nao_derruba_o_portao(self):
        limites.da_resposta("anthropic", 200, object())  # não é dict nem lista de pares
        self.assertEqual(limites._atual, {})


class TesteDaChave(unittest.TestCase):
    def setUp(self):
        limites._atual.clear()

    def test_saldo_da_deepseek_vira_leitura(self):
        class R:
            status = 200
            headers = {}

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b'{"is_available": true, "balance_infos": [{"currency": "CNY", "total_balance": "12.5"}]}'
        t = agent_keys.testar("DEEPSEEK_API_KEY", "sk-x", lambda p, timeout: R())
        self.assertIs(t["ok"], True)
        (l,) = limites.para_heartbeat()
        self.assertEqual((l["provedor"], l["saldo"], l["moeda"]), ("deepseek", 12.5, "CNY"))

    def test_429_do_teste_traz_a_hora_de_volta(self):
        def abrir(pedido, timeout):
            raise urllib.error.HTTPError(pedido.full_url, 429, "x", {"Retry-After": "7200"}, io.BytesIO(b'{"error": "rate limited"}'))
        agent_keys.testar("OPENROUTER_API_KEY", "sk-x", abrir)
        (l,) = limites.para_heartbeat()
        self.assertEqual((l["provedor"], l["janela"], l["bloqueado"]), ("openrouter", "429", True))
        self.assertIsNotNone(l["reset"])


if __name__ == "__main__":
    unittest.main()
