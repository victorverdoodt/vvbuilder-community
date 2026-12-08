"""A visão (visao.py, visao_mcp.py e a rota /visao do portão): só PNG da pasta do job, limite por passo, o uso vira uma
execução do passo e o MCP só entra quando ligado:

    cd worker && python3 -m unittest discover tests
"""

import base64
import json
import os
import pathlib
import struct
import tempfile
import unittest
import urllib.request
import zlib
from unittest import mock

from vvbuilder_worker import gateway, mcps, visao, visao_mcp


def png(w=4, h=3) -> bytes:
    def chunk(tipo, dado):
        return struct.pack(">I", len(dado)) + tipo + dado + struct.pack(">I", zlib.crc32(tipo + dado))
    linhas = b"".join(b"\x00" + b"\x00\x00\x00" * w for _ in range(h))
    return visao.PNG + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(linhas)) + chunk(b"IEND", b"")


def corpo(imagem: bytes, pergunta="que tela é?") -> bytes:
    return json.dumps({"imagem": base64.b64encode(imagem).decode(), "pergunta": pergunta}).encode()


class Atender(unittest.TestCase):
    def setUp(self):
        visao.configurar(7, None)
        self.pedidos = []

    def chamar(self, provedor, caminho, cabecalhos, payload):
        self.pedidos.append((provedor, caminho, payload))
        return 200, {"content": [{"type": "text", "text": "Menu principal, cursor em New Game"}],
                     "usage": {"input_tokens": 900, "output_tokens": 40}}

    def test_descreve_e_conta_o_uso(self):
        status, out = visao.atender(7, corpo(png()), self.chamar)
        self.assertEqual((status, out["texto"]), (200, "Menu principal, cursor em New Game"))
        provedor, caminho, payload = self.pedidos[0]
        self.assertEqual((provedor, caminho, payload["model"]), ("anthropic", "/v1/messages", "claude-haiku-5-5"))
        self.assertEqual(payload["messages"][0]["content"][0]["source"]["media_type"], "image/png")
        runs = []
        uso = visao.relatar(7, runs.append)
        self.assertEqual(uso["claude-haiku-5-5"]["calls"], 1)
        self.assertEqual((runs[0]["agent"], runs[0]["model"], runs[0]["usage"]["input"]), ("visao", "claude-haiku-5-5", 900))
        self.assertNotIn("cost_usd", runs[0])
        self.assertEqual(visao.relatar(7, runs.append), {})  # o job saiu da lista

    def test_so_png_pequeno(self):
        self.assertEqual(visao.atender(7, corpo(b"PS-X EXE" + b"\x00" * 100), self.chamar)[0], 400)
        status, out = visao.atender(7, corpo(png(1280, 960)), self.chamar)
        self.assertEqual(status, 400)
        self.assertIn("640x480", out["erro"])
        self.assertEqual(self.pedidos, [])

    def test_limite_por_passo(self):
        with mock.patch.object(visao, "MAX_CHAMADAS", 2):
            visao.configurar(7, None)
            self.assertEqual([visao.atender(7, corpo(png()), self.chamar)[0] for _ in range(3)], [200, 200, 429])
            visao.configurar(7, None)  # passo novo
            self.assertEqual(visao.atender(7, corpo(png()), self.chamar)[0], 200)

    def test_modelo_do_projeto_e_openrouter(self):
        visao.configurar(7, "openrouter/qwen/qwen-vl")
        self.chamar = lambda p, c, h, b: (self.pedidos.append((p, c, b)) or (200, {"choices": [{"message": {"content": "mapa"}}], "usage": {"prompt_tokens": 10, "completion_tokens": 2}}))
        self.assertEqual(visao.atender(7, corpo(png()), self.chamar)[1]["texto"], "mapa")
        self.assertEqual(self.pedidos[0][:2], ("openrouter", "/api/v1/chat/completions"))
        self.assertEqual(self.pedidos[0][2]["model"], "qwen/qwen-vl")

    def test_deepseek_pela_api_da_deepseek(self):
        # DW3, 04/11: sem crédito na Anthropic, a visão do Revisor ficou cega; a DeepSeek já tem chave no painel.
        visao.configurar(7, "deepseek/deepseek-v4.1-flash")
        self.chamar = lambda p, c, h, b: (self.pedidos.append((p, c, b)) or (200, {"choices": [{"message": {"content": "o Tamer"}}], "usage": {"prompt_tokens": 10, "completion_tokens": 2}}))
        self.assertEqual(visao.atender(7, corpo(png()), self.chamar)[1]["texto"], "o Tamer")
        provedor, caminho, b = self.pedidos[0]
        self.assertEqual((provedor, caminho, b["model"]), ("deepseek", "/v1/chat/completions", "deepseek-v4.1-flash"))
        self.assertTrue(b["messages"][0]["content"][0]["image_url"]["url"].startswith("data:image/png;base64,"))
        self.assertEqual(gateway.PROVIDERS["deepseek"][1], ("DEEPSEEK_API_KEY",))
        # DW3, 06/11: o raciocínio do deepseek-flash gasta ~900 tokens; com 1024 de saída, a descrição saía vazia.
        self.assertEqual(b["max_tokens"], visao.SAIDA_RACIOCINIO)
        self.assertGreaterEqual(visao.SAIDA_RACIOCINIO, 4096)


    def test_nvidia_pelos_modelos_gratis(self):
        # 09/11: com a DeepSeek sem saldo, o Llama 3.2 90B Vision da NVIDIA leu a cor e o texto do quadro de teste.
        visao.configurar(7, "nvidia/meta/llama-3.2-90b-vision-instruct")
        self.chamar = lambda p, c, h, b: (self.pedidos.append((p, c, b)) or (200, {"choices": [{"message": {"content": "azul"}}], "usage": {}}))
        self.assertEqual(visao.atender(7, corpo(png()), self.chamar)[1]["texto"], "azul")
        provedor, caminho, b = self.pedidos[0]
        self.assertEqual((provedor, caminho, b["model"]), ("nvidia", "/v1/chat/completions", "meta/llama-3.2-90b-vision-instruct"))
        self.assertIn("nvidia", gateway.RITMO)

    def test_visao_na_nvidia_entra_no_ritmo_e_repete_o_429(self):
        respostas = [(429, b"{}"), (200, b'{"ok": 1}')]

        class Res:
            def __init__(self, st, raw):
                self.status, self._raw = st, raw
            def read(self):
                return self._raw
            def getheader(self, _):
                return None

        class Conn:
            def request(self, *a, **k):
                pass
            def getresponse(self):
                return Res(*respostas.pop(0))
            def close(self):
                pass

        vezes = []
        with mock.patch.object(gateway, "real_key", return_value="k"), \
                mock.patch.object(gateway, "_upstream_connection", return_value=Conn()), \
                mock.patch.object(gateway, "esperar_vez", side_effect=lambda p: vezes.append(p) or 0.0), \
                mock.patch.object(gateway, "pausar") as pausar:
            self.assertEqual(gateway._chamar_provedor("nvidia", "/v1/chat/completions", {}, {}), (200, {"ok": 1}))
        self.assertEqual(vezes, ["nvidia", "nvidia"])
        pausar.assert_called_once()

    def test_resposta_vazia_e_erro(self):
        # DW3, 05/11: na crítica-9 do 421, as 4 chamadas voltaram 200 sem texto e viraram "(o modelo não descreveu nada)";
        # o Revisor tomou isso como resposta e aprovou sem ver os quadros.
        visao.configurar(7, "deepseek/deepseek-v4.1-flash")
        self.chamar = lambda p, c, h, b: (200, {"choices": [{"message": {"content": "", "reasoning_content": "pensando"},
                                                             "finish_reason": "length"}],
                                                "usage": {"prompt_tokens": 10, "completion_tokens": 1024}})
        status, out = visao.atender(7, corpo(png()), self.chamar)
        self.assertEqual(status, 502)
        self.assertIn("respondeu sem texto (fim: length, só raciocínio, 1024 tokens de saída)", out["erro"])
        runs = []
        uso = visao.relatar(7, runs.append)["deepseek/deepseek-v4.1-flash"]
        self.assertEqual((uso["calls"], uso["vazias"]), (1, 1))  # o gasto conta
        self.assertEqual((runs[0]["model"], runs[0]["outcome"]),
                         ("deepseek/deepseek-v4.1-flash", "0 frame(s) descritos, 1 sem texto (1024 tokens de saída)"))
        visao.configurar(7, None)
        self.chamar = lambda p, c, h, b: (200, {"content": [], "stop_reason": "end_turn", "usage": {"output_tokens": 0}})
        self.assertIn("fim: end_turn, 0 tokens", visao.atender(7, corpo(png()), self.chamar)[1]["erro"])


class Mcp(unittest.TestCase):
    def test_caminho_relativo_ao_repo_do_job(self):
        # DW3, 05/11: na auditoria-9 do 421, o agente (que roda em repo/) passou .vvbuilder/revisor-quadros/x.png e o MCP,
        # com a raiz na pasta do job, deu ENOENT.
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "repo", ".vvbuilder", "q"))
            pathlib.Path(os.path.join(d, "repo", ".vvbuilder", "q", "a.png")).write_bytes(png())
            self.assertTrue(visao_mcp.ler_png(".vvbuilder/q/a.png", d).startswith(visao.PNG))
            self.assertTrue(visao_mcp.ler_png(os.path.join(d, "repo", ".vvbuilder/q/a.png"), d).startswith(visao.PNG))
            with self.assertRaises(FileNotFoundError):
                visao_mcp.ler_png(".vvbuilder/q/b.png", d)
            with self.assertRaisesRegex(ValueError, "fora da pasta"):
                visao_mcp.ler_png("../../x.png", d)

    def test_so_le_png_da_pasta_do_job(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as fora:
            pathlib.Path(os.path.join(d, "f.png")).write_bytes(png())
            pathlib.Path(os.path.join(d, "rom.bin")).write_bytes(b"\x00" * 10)
            pathlib.Path(os.path.join(fora, "x.png")).write_bytes(png())
            self.assertTrue(visao_mcp.ler_png("f.png", d).startswith(visao.PNG))
            for caminho, erro in [("rom.bin", "só PNG"), (os.path.join(fora, "x.png"), "fora da pasta"), ("../x.png", "fora da pasta")]:
                with self.assertRaisesRegex(ValueError, erro):
                    visao_mcp.ler_png(caminho, d)

    def test_protocolo(self):
        r = visao_mcp.responder({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}, "/")
        self.assertEqual(r["result"]["serverInfo"]["name"], "visao")
        self.assertIsNone(visao_mcp.responder({"jsonrpc": "2.0", "method": "notifications/initialized"}, "/"))
        self.assertEqual(visao_mcp.responder({"id": 2, "method": "tools/list"}, "/")["result"]["tools"][0]["name"], "ver_frame")
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("VVBUILDER_VISAO_URL", None)
            r = visao_mcp.responder({"id": 3, "method": "tools/call", "params": {"name": "ver_frame", "arguments": {"caminho": "f.png"}}}, "/")
        self.assertTrue(r["result"]["isError"])


class Portao(unittest.TestCase):
    def test_rota_com_o_token_do_job(self):
        srv = gateway.ThreadingHTTPServer(("127.0.0.1", 0), gateway.Handler)
        import threading
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        token = gateway.issue(4242)
        visao.configurar(4242, None)
        abrir = urllib.request.build_opener(urllib.request.ProxyHandler({})).open
        try:
            with mock.patch.object(gateway, "_chamar_provedor", return_value=(200, {"content": [{"type": "text", "text": "ok"}], "usage": {}})):
                with abrir(urllib.request.Request(f"{base}/visao/{token}", corpo(png()), method="POST"), timeout=10) as r:
                    self.assertEqual(json.loads(r.read())["texto"], "ok")
                with self.assertRaises(urllib.error.HTTPError) as e:
                    abrir(urllib.request.Request(f"{base}/visao/errado", corpo(png()), method="POST"), timeout=10)
                self.assertEqual(e.exception.code, 401)
        finally:
            srv.shutdown()
            gateway.revoke(4242)
            visao.relatar(4242, lambda r: None)

    def test_sem_chave_de_api(self):
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_OAUTH_TOKEN": "x"}, clear=False):
            os.environ.pop("ANTHROPIC_API_KEY", None)
            self.assertEqual(gateway._chamar_provedor("anthropic", "/v1/messages", {}, {})[0], 502)


class Ligacao(unittest.TestCase):
    def test_desligada_por_padrao(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("VVBUILDER_MCPS", None)
            self.assertNotIn("visao", mcps.configurados())
            self.assertIn("visao", mcps.do_passo({"projeto": {"id": 3, "modelo_visao": "claude-haiku-5-5"}}))
            self.assertNotIn("visao", mcps.do_passo({"projeto": {"id": 3}}))
        self.assertIn("visao", mcps.configurados("visao"))
        # Para qualquer modelo do passo (vídeo, job 530: o Revisor Nemotron ficava sem ela).
        self.assertEqual(list(mcps.para("deepseek/deepseek-flash", {"visao": mcps.CATALOGO["visao"]})), ["visao"])
        self.assertEqual(list(mcps.para("claude-sonnet-5-5", {"visao": mcps.CATALOGO["visao"]})), ["visao"])

    def test_portao_manda_o_endereco(self):
        self.assertTrue(gateway.sandbox_env(99, "http://gw:8399")["VVBUILDER_VISAO_URL"].startswith("http://gw:8399/visao/vvb-"))
        gateway.revoke(99)


if __name__ == "__main__":
    unittest.main()
