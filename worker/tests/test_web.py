"""A leitura da web pelo portão (web.py, web_mcp.py): só endereço público, sem segredo na URL, texto limpo e no registro.

    cd worker && python3 -m unittest tests.test_web
"""

from __future__ import annotations

import socket
import unittest

from vvbuilder_worker import mcps, web, web_mcp


def resolve_para(ip: str):
    return lambda host, porta, type=None: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, porta))]


def pedir_que_devolve(status: int, corpo: bytes, cab: dict | None = None):
    vistos = []

    def pedir(u, resolve):
        web.resolver(u.hostname, 443, resolve)
        vistos.append(u.geturl())
        return status, {"content-type": "text/html; charset=utf-8", **(cab or {})}, corpo
    pedir.vistos = vistos
    return pedir


class Regras(unittest.TestCase):
    def setUp(self):
        web.esquecer(1)

    def test_endereco_interno_e_recusado(self):
        for ip in ("127.0.0.1", "10.0.0.5", "169.254.169.254", "192.168.1.1", "::1"):
            r = web.ler(1, "https://x.exemplo/", [], resolve_para(ip), pedir_que_devolve(200, b"ok"))
            self.assertIn("público", r["erro"], ip)

    def test_segredo_na_url_e_recusado(self):
        r = web.ler(1, "https://x.exemplo/?k=nvapi-segredo-123", ["nvapi-segredo-123"], resolve_para("93.184.216.34"))
        self.assertIn("chave", r["erro"])
        r = web.ler(1, "https://x.exemplo/?k=nvapi%2Dsegredo%2D123", ["nvapi-segredo-123"], resolve_para("93.184.216.34"))
        self.assertIn("chave", r["erro"])

    def test_so_http_e_sem_usuario(self):
        self.assertIn("http", web.ler(1, "file:///etc/passwd", [])["erro"])
        self.assertIn("usuário", web.ler(1, "https://a:b@x.exemplo/", [])["erro"])

    def test_html_vira_texto_cortado_e_registrado(self):
        corpo = b"<html><head><title>Doc</title><script>alert(1)</script></head><body><p>Ola</p>" + b"x" * 30000 + b"</body></html>"
        r = web.ler(1, "https://x.exemplo/doc", [], resolve_para("93.184.216.34"), pedir_que_devolve(200, corpo))
        self.assertEqual(r["titulo"], "Doc")
        self.assertNotIn("alert", r["texto"])
        self.assertTrue(r["cortado"])
        self.assertTrue(r["texto"].startswith("Ola"))
        self.assertEqual(web.lidas_desde(1, 0)[0]["url"], "https://x.exemplo/doc")

    def test_redirecionamento_para_interno_e_conferido_de_novo(self):
        def pedir(u, resolve):
            if u.hostname == "x.exemplo":
                return 302, {"location": "http://interno.exemplo/"}, b""
            web.resolver(u.hostname, 80, resolve_para("10.0.0.1"))
            return 200, {}, b"segredo"
        r = web.ler(1, "https://x.exemplo/", [], resolve_para("93.184.216.34"), pedir)
        self.assertIn("público", r["erro"])

    def test_resultados_da_busca(self):
        html = ('<a rel="nofollow" class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fdocs.exemplo%2Fa&rut=x">A <b>doc</b></a>'
                '<a class="result__snippet" href="x">o trecho</a>'
                '<a rel="nofollow" class="result__a" href="https://b.exemplo/">B</a>')
        r = web.resultados_da_busca(html)
        self.assertEqual(r[0], {"titulo": "A doc", "url": "https://docs.exemplo/a", "trecho": "o trecho"})
        self.assertEqual(r[1]["url"], "https://b.exemplo/")


class Mcp(unittest.TestCase):
    def test_lista_e_erro_vira_isError(self):
        self.assertEqual([f["name"] for f in web_mcp.responder({"id": 1, "method": "tools/list"})["result"]["tools"]],
                         ["buscar_web", "ler_pagina"])
        self.assertEqual(web_mcp.texto("ler_pagina", {"erro": "x"}), ("ler_pagina: x", True))

    def test_so_com_o_mecanismo(self):
        self.assertNotIn("web", mcps.do_passo({"step": "code", "job": {"id": 1}}, ""))
        self.assertIn("web", mcps.do_passo({"step": "code", "job": {"id": 1}, "mecanismos": {"web": True}}, ""))


if __name__ == "__main__":
    unittest.main()
