"""Contas e cotas da pessoa (contas.py) e o roteador respeitando as cotas. Sem banco (o db é trocado por dublês):

    cd orchestrator && python3 -m unittest tests.test_contas
"""

import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from fastapi.testclient import TestClient

from app import contas, esteira, regras, roteador

DEPOIS = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()


def caps(*ids):
    return {i: {"id": i, "installed": True, "configured": True} for i in ids}


class Validar(unittest.TestCase):
    def test_cotas_normalizadas(self):
        self.assertEqual(contas.validar_cotas([{"conta": "claude-code", "janela": "7d", "ate": "60%"},
                                               {"conta": "*", "janela": "mes", "ate": "30 USD", "ao_bater": "parar"}]),
                         [{"conta": "claude-code", "janela": "7d", "ate": 60.0, "medida": "%", "ao_bater": "pular"},
                          {"conta": "*", "janela": "mes", "ate": 30.0, "medida": "usd", "ao_bater": "parar"}])

    def test_cotas_recusadas(self):
        for c, trecho in (({"conta": "x", "ate": "muito"}, "ate"), ({"conta": "x", "ate": "150%"}, "0 a 100"),
                          ({"conta": "x", "ate": "3 usd"}, "janela"), ({"conta": "x", "janela": "ano", "ate": "1%"}, "janela"),
                          ({"conta": "x", "ate": "1%", "ao_bater": "chorar"}, "ao_bater"), ({"conta": "X Y", "ate": "1%"}, "conta")):
            with self.subTest(c=c), self.assertRaises(ValueError) as e:
                contas.validar_cotas([c])
            self.assertIn(trecho, str(e.exception))

    def test_contas_nunca_guardam_o_valor_da_chave(self):
        self.assertEqual(contas.validar_contas([{"id": "empresa", "tipo": "chave", "provedor": "anthropic", "chave": "ANTHROPIC_API_KEY@empresa"}])[0]["chave"],
                         "ANTHROPIC_API_KEY@empresa")
        with self.assertRaises(ValueError):
            contas.validar_contas([{"id": "empresa", "tipo": "chave", "chave": "sk-ant-123"}])
        with self.assertRaises(ValueError):
            contas.validar_contas([{"id": "a"}, {"id": "a"}])
        with self.assertRaises(ValueError):
            contas.validar_contas([{"id": "eu", "tipo": "login"}])


class Geradas(unittest.TestCase):
    def test_login_e_chaves_dos_workers(self):
        workers = [{"name": "pc", "info": {"capabilities": [
            {"id": "claude-code", "installed": True, "configured": True, "login": True},
            {"id": "opencode", "installed": True, "configured": True, "keys": ["DEEPSEEK_API_KEY", "OPENCODE_API_KEY"]},
            {"id": "simulado", "installed": True, "configured": True, "login": True}]}}]
        ids = sorted(c["id"] for c in contas.geradas(workers))
        self.assertIn("claude-code", ids)
        self.assertIn("deepseek", ids)
        self.assertNotIn("simulado", ids)


class Estado(unittest.TestCase):
    def setUp(self):
        contas._cache.clear()

    def test_porcentagem_pela_janela_do_provedor(self):
        lista = contas.validar_cotas([{"conta": "claude-code", "janela": "7d", "ate": "60%"}])
        leituras = [{"provedor": "anthropic", "janela": "7d", "usado": 61, "reset": DEPOIS},
                    {"provedor": "anthropic", "janela": "5h", "usado": 90, "reset": DEPOIS}]
        e = contas.estado("claude-code", lista, leituras)
        self.assertEqual(e[0], "pular")
        self.assertIn("61% de 60%", e[1])
        leituras[0]["usado"] = 40
        self.assertIsNone(contas.estado("claude-code", lista, leituras))
        self.assertIsNone(contas.estado("codex", lista, leituras))

    def test_usd_tokens_e_passos_de_agent_runs_por_conta(self):
        lista = contas.validar_cotas([{"conta": "deepseek", "janela": "mes", "ate": "5 usd", "ao_bater": "parar"},
                                      {"conta": "*", "janela": "dia", "ate": "3 passos"}])
        rows = [{"agent": "opencode", "model": "deepseek/deepseek-flash", "passos": 2, "usd": 6.5, "tokens": 100},
                {"agent": "claude-code", "model": "claude-opus-5-5", "passos": 3, "usd": 1, "tokens": 9}]
        with mock.patch.object(contas.db, "q", return_value=rows):
            self.assertEqual(contas.estado("deepseek", lista, [], time.time())[0], "parar")
            self.assertEqual(contas.estado("claude-code", lista, [], time.time())[0], "pular")
            self.assertIsNone(contas.estado("codex", lista, [], time.time()))


def escolher(cotas_, prontos, nivel="media", regras_=None, leituras=None, uso_rows=None):
    contas._cache.clear()
    cfg = roteador.validar({"regras": regras_}) if regras_ else {}
    with mock.patch.object(roteador.db, "settings", return_value={"roteador": cfg, "cotas": cotas_}), \
         mock.patch.object(esteira, "perfil", return_value=None), \
         mock.patch.object(contas.db, "q", return_value=uso_rows or []):
        return roteador.escolher({"id": 7, "repo": "loja"}, nivel, "m", caps=prontos, sem=set(), etapa="code",
                                 leituras=leituras or [])


class Roteador(unittest.TestCase):
    REGRAS = [{"nome": "dois", "usar": ["claude-code:claude-sonnet-5-5", "codex:gpt-5"]}]
    ROWS = [{"agent": "claude-code", "model": "claude-sonnet-5-5", "passos": 1, "usd": 50, "tokens": 1}]

    def test_pular_vai_para_o_fim_e_vale_sem_outro(self):
        cotas_ = [{"conta": "claude-code", "janela": "mes", "ate": "10 usd"}]
        r = escolher(cotas_, caps("claude-code", "codex"), regras_=self.REGRAS, uso_rows=self.ROWS)
        self.assertEqual(r["agent"], "codex")
        self.assertIn("cota de claude-code: 50 usd de 10 usd", r["motivo"])
        self.assertEqual(escolher(cotas_, caps("claude-code"), regras_=self.REGRAS, uso_rows=self.ROWS)["agent"], "claude-code")

    def test_parar_tira_a_conta(self):
        cotas_ = [{"conta": "claude-code", "janela": "mes", "ate": "10 usd", "ao_bater": "parar"}]
        with self.assertRaises(roteador.SemCandidato):
            escolher(cotas_, caps("claude-code"), regras_=[{"usar": ["claude-code:claude-sonnet-5-5"], "senao": "parar"}],
                     uso_rows=self.ROWS)

    def test_sem_cota_nada_muda(self):
        self.assertEqual(escolher([], caps("claude-code", "codex"), regras_=self.REGRAS)["agent"], "claude-code")


class Barato(unittest.TestCase):
    def test_pela_tabela_de_precos_sem_preco_no_fim(self):
        lista = [("claude-code:claude-opus-5-5", 1), ("x:sem-preco", 1), ("codex:gpt-5-mini", 1), ("claude-code:claude-haiku-5-5", 1)]
        self.assertEqual(regras.ordenar(lista, "barato", {})[0],
                         ["claude-code:claude-haiku-5-5", "codex:gpt-5-mini", "claude-code:claude-opus-5-5", "x:sem-preco"])


class Api(unittest.TestCase):
    def test_get_e_put(self):
        from app.main import app
        gravado = {}
        with mock.patch.object(contas.db, "settings", side_effect=lambda: dict(gravado)), \
             mock.patch.object(contas, "_gravar", side_effect=lambda k, v: gravado.__setitem__(k, v)), \
             mock.patch.object(contas, "geradas", return_value=[{"id": "claude-code", "tipo": "login", "cli": "claude-code", "maquinas": ["pc"]}]), \
             mock.patch.object(contas.limites, "atuais", return_value=[{"provedor": "anthropic", "janela": "7d", "usado": 70, "reset": DEPOIS}]), \
             mock.patch.object(contas.limites, "para_painel", return_value=[]):
            c = TestClient(app)
            r = c.put("/api/contas", json={"contas": [{"id": "empresa", "tipo": "chave", "provedor": "anthropic"}],
                                           "cotas": [{"conta": "claude-code", "janela": "7d", "ate": "60%"}]})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(gravado["cotas"], [{"conta": "claude-code", "janela": "7d", "ate": "60%", "ao_bater": "pular"}])
            corpo = r.json()
            claude = next(x for x in corpo["contas"] if x["id"] == "claude-code")
            self.assertEqual(claude["bateu"]["ao_bater"], "pular")
            self.assertEqual(claude["cotas"][0]["usado"], 70)
            self.assertIn("empresa", [x["id"] for x in corpo["contas"]])
            self.assertEqual(c.put("/api/contas", json={"cotas": [{"conta": "x", "ate": "muito"}]}).status_code, 422)
