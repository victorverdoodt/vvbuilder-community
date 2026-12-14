"""O webhook de "espera você" (webhook_espera.py, item 3 dos aprendizados do Orca): um disparo genérico quando a execução
espera a pessoa. Sem banco, o corpo pelo modelo, a validação e o envio; com VVBUILDER_TEST_DB, a configuração cifrada,
uma vez por espera, de novo quando a execução volta a esperar, nada do que já esperava antes e o chamado do job parado:

    cd orchestrator && python3 -m unittest tests.test_webhook_espera
"""

import json
import os
import unittest
from unittest import mock

from fastapi import HTTPException

from app import webhook_espera as we

DB = os.environ.get("VVBUILDER_TEST_DB")
VALORES = {"titulo": "Execução #3 espera você", "texto": "Rota \"nova\"\nRevisão", "link": "http://pc/#job-3", "job": 3,
           "tipo": "revisao"}


class SemBanco(unittest.TestCase):
    def test_corpo_padrao_serve_discord_e_slack(self):
        corpo, cab = we.montar({"url": "https://x"}, VALORES)
        c = json.loads(corpo)
        self.assertEqual((c["evento"], c["job"], c["tipo"], c["link"]), ("espera_voce", 3, "revisao", "http://pc/#job-3"))
        self.assertIn("http://pc/#job-3", c["content"])
        self.assertEqual(c["content"], c["text"])
        self.assertEqual(cab["Content-Type"], "application/json")

    def test_modelo_escapa_para_json_valido(self):
        modelo = '{"chat_id": 42, "text": "{{titulo}}: {{ texto }} {{link}}"}'
        corpo, _ = we.montar({"url": "https://x", "corpo": modelo}, VALORES)
        self.assertEqual(json.loads(corpo)["text"], 'Execução #3 espera você: Rota "nova"\nRevisão http://pc/#job-3')

    def test_cabecalhos_da_pessoa_mandam(self):
        _, cab = we.montar({"url": "https://x", "cabecalhos": {"content-type": "text/plain", "Title": "VVB"}}, VALORES)
        self.assertEqual(cab["content-type"], "text/plain")
        self.assertNotIn("Content-Type", cab)
        self.assertEqual(cab["Title"], "VVB")

    def test_validacao(self):
        self.assertEqual(we.validar_url(" https://ntfy.sh/t "), "https://ntfy.sh/t")
        for ruim in ("ntfy.sh/t", "ftp://x/y", "https://"):
            with self.assertRaises(ValueError):
                we.validar_url(ruim)
        self.assertIsNone(we.validar_corpo("  "))
        with self.assertRaises(ValueError):
            we.validar_corpo('{"x": "{{pergunta}}"}')
        self.assertEqual(we.mascarar("https://api.telegram.org/bot123:abc/sendMessage"), "https://api.telegram.org/…")

    def test_chave_e_texto_da_espera(self):
        j = {"id": 9, "title": "Rota de tarefas", "status": "awaiting_answer", "perguntas": 2}
        self.assertEqual(we.base_espera(j), "espera:9:pergunta:2")
        self.assertEqual(we.base_espera({**j, "status": "awaiting_approval"}), "espera:9:revisao")
        self.assertEqual(we.base_espera({**j, "status": "awaiting_production"}), "espera:9:producao")
        self.assertIsNone(we.base_espera({**j, "status": "running"}))
        titulo, texto = we.texto_espera(j)
        self.assertEqual(titulo, "Execução #9 espera você")
        self.assertIn("Rota de tarefas", texto)
        self.assertIn("pergunta", texto)

    def test_link_pelo_endereco_configurado(self):
        self.assertEqual(we.link(4, "http://192.168.0.5:8090/"), "http://192.168.0.5:8090/#job-4")

    def test_enviar_com_metodo_e_erro_do_destino(self):
        pedidos = []

        class Resp:
            def read(self):
                return b"ok"

        def urlopen(req, timeout):
            pedidos.append(req)
            return Resp()

        with mock.patch("urllib.request.urlopen", urlopen):
            we.enviar({"url": "https://h/x", "metodo": "PUT", "cabecalhos": {"Authorization": "Bearer t"}}, VALORES)
        self.assertEqual((pedidos[0].full_url, pedidos[0].get_method()), ("https://h/x", "PUT"))
        self.assertEqual(pedidos[0].get_header("Authorization"), "Bearer t")

        import io
        import urllib.error

        def recusa(req, timeout):
            raise urllib.error.HTTPError(req.full_url, 400, "Bad", {}, io.BytesIO(b"chat not found"))

        with mock.patch("urllib.request.urlopen", recusa), self.assertRaisesRegex(RuntimeError, "HTTP 400: chat not found"):
            we.enviar({"url": "https://h/x"}, VALORES)


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class NoBanco(unittest.TestCase):
    def setUp(self):
        from app import db, github
        if db.DATABASE_URL != DB or db.pool.closed:
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool
            db.DATABASE_URL = DB
            db.pool = ConnectionPool(DB, min_size=1, max_size=5, open=False,
                                     kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row})
        if db.pool.closed:
            db.pool.open(wait=True)
        with db.pool.connection() as c:
            c.execute("DROP SCHEMA public CASCADE")
            c.execute("CREATE SCHEMA public")
        db.init()
        db.script(we.SCHEMA)
        if github._fernet is None:
            import base64
            import hashlib
            from cryptography.fernet import Fernet
            f = mock.patch.object(github, "_fernet", Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"teste").digest())))
            f.start()
            self.addCleanup(f.stop)
        self.db = db
        e = mock.patch.object(we, "enviar")
        self.enviar = e.start()
        self.addCleanup(e.stop)

    def configurar(self, **campos):
        r = we.gravar_webhook_espera(we.WebhookInput(**{"url": "https://api.telegram.org/bot1:segredo/sendMessage",
                                         "cabecalhos": {"X-Token": "abc"}, "link": "http://192.168.0.5:8090", **campos}))
        self.db.q("UPDATE webhook_espera SET desde = now() - interval '1 hour'")
        return r

    def job(self, status, result=None, title="Rota de tarefas"):
        return self.db.one("INSERT INTO jobs (title, issue, repo, agent, status, ticket, result) "
                           "VALUES (%s, 0, 'r', 'simulado', %s, '{}', %s) RETURNING id",
                           title, status, self.db.j(result or {}))["id"]

    def status(self, jid, status, result=None):
        self.db.q("UPDATE jobs SET status = %s, result = result || %s, updated_at = now() WHERE id = %s",
                  status, self.db.j(result or {}), jid)

    def test_configuracao_cifrada_e_leitura_sem_segredo(self):
        r = self.configurar()
        self.assertEqual(r["destino"], "https://api.telegram.org/…")
        self.assertEqual(r["cabecalhos"], ["X-Token"])
        cru = json.dumps(r, default=str) + str(bytes(self.db.one("SELECT segredo FROM webhook_espera")["segredo"]))
        self.assertNotIn("segredo", cru.replace('"segredo"', ""))
        self.assertNotIn("abc", cru)
        # Sem url nem cabeçalhos, a gravação mantém os de antes.
        we.gravar_webhook_espera(we.WebhookInput(corpo='{"text": "{{texto}}"}'))
        cfg = we.config()
        self.assertEqual((cfg["url"], cfg["cabecalhos"]), ("https://api.telegram.org/bot1:segredo/sendMessage", {"X-Token": "abc"}))
        with self.assertRaises(HTTPException):
            we.gravar_webhook_espera(we.WebhookInput(url="nada"))

    def test_sem_configuracao_nao_dispara(self):
        self.job("awaiting_approval")
        we.vigiar()
        self.assertFalse(we.disparar("k", "pergunta", 1, "t", "x"))
        self.enviar.assert_not_called()

    def test_uma_vez_por_espera_e_de_novo_quando_volta(self):
        self.configurar()
        jid = self.job("awaiting_approval")
        we.vigiar()
        we.vigiar()
        self.assertEqual(self.enviar.call_count, 1)
        valores = self.enviar.call_args.args[1]
        self.assertEqual((valores["link"], valores["tipo"], valores["job"]), (f"http://192.168.0.5:8090/#job-{jid}", "revisao", jid))
        self.status(jid, "running")  # pedido de mudança: o Fixer roda
        we.vigiar()
        self.status(jid, "awaiting_approval")  # a revisão de novo
        we.vigiar()
        self.assertEqual(self.enviar.call_count, 2)

    def test_segunda_pergunta_e_outro_disparo(self):
        self.configurar()
        jid = self.job("awaiting_answer", {"question": {"asked": 1}})
        we.vigiar()
        self.status(jid, "awaiting_answer", {"question": {"asked": 2}})
        we.vigiar()
        self.assertEqual(self.enviar.call_count, 2)

    def test_o_que_nao_dispara(self):
        self.configurar()
        self.job("running")
        self.job("awaiting_approval", {"assumido": {"por": "victor"}})  # uma pessoa no terminal
        velho = self.job("awaiting_answer")
        self.db.q("UPDATE jobs SET updated_at = now() - interval '2 hours' WHERE id = %s", velho)  # já esperava antes
        we.vigiar()
        self.enviar.assert_not_called()
        self.assertEqual(len(we.ler_webhook_espera()["disparos"]), 1)  # o velho fica gravado
        we.gravar_webhook_espera(we.WebhookInput(ligado=False))
        self.job("awaiting_production")
        we.vigiar()
        self.enviar.assert_not_called()

    def test_falha_de_entrega_fica_gravada(self):
        self.configurar()
        self.enviar.side_effect = RuntimeError("HTTP 400: chat not found")
        self.job("awaiting_production")
        we.vigiar()
        d = we.ler_webhook_espera()["disparos"][0]
        self.assertFalse(d["enviado"])
        self.assertIn("chat not found", d["erro"])
        self.assertEqual(d["tipo"], "producao")

    def test_chamado_do_job_parado(self):
        self.configurar()
        jid = self.job("budget_exceeded")
        for _ in range(2):
            we.chamado({"id": jid}, "alerta:5", "Parou no teto. Preciso de você: subir o teto.")
        self.assertEqual(self.enviar.call_count, 1)
        self.assertEqual(self.enviar.call_args.args[1]["titulo"], f"Execução #{jid} precisa de você")

    def test_teste_e_apagar(self):
        with self.assertRaises(HTTPException):
            we.testar_webhook_espera()
        self.configurar()
        self.assertEqual(we.testar_webhook_espera(), {"ok": True})
        self.assertEqual(self.enviar.call_args.args[1]["tipo"], "teste")
        we.apagar_webhook_espera()
        self.assertFalse(we.ler_webhook_espera()["configurado"])
