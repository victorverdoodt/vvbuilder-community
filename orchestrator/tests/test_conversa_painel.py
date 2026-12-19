"""A conversa do painel (conversa_painel.py): abrir, mandar mensagens, o turno pelo despacho de sempre com a sessão da CLI
de um turno para o outro, a falha e o teto que devolvem a conversa à pessoa, e encerrar. O despacho ao worker é simulado.
Com VVBUILDER_TEST_DB:

    cd orchestrator && python3 -m unittest tests.test_conversa_painel
"""

import os
import unittest
from unittest import mock

from fastapi import HTTPException

from app import conversa_painel as cp

DB = os.environ.get("VVBUILDER_TEST_DB")


class Historico(unittest.TestCase):
    def test_modos_tem_texto(self):
        self.assertEqual({*cp.MODOS, *cp.MODOS_INTERNOS}, set(cp.MODO_TEXTO))

    def test_entrada_valida_o_modo(self):
        with self.assertRaises(Exception):
            cp.ConversaInput(repo="r", modo="tudo")
        self.assertEqual(cp.ConversaInput(repo="r").modo, "edicao")


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class Conversa(unittest.TestCase):
    def setUp(self):
        from app import db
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
        from app import esteira
        esteira.init()
        cp.init()
        from app import canal
        canal.init()
        from app import leases
        db.script(leases.SCHEMA)
        db.q("INSERT INTO repos (name) VALUES ('demo')")
        self.db = db
        # O turno roda na hora, nesta thread (sem réplicas).
        self.spawn = mock.patch.object(cp.replicas, "spawn", side_effect=lambda job_id, fn, *a, name="": fn(*a) or True)
        self.spawn.start()
        self.addCleanup(self.spawn.stop)
        self.pedidos = []

    def despacho(self, *respostas):
        """graph.dispatch simulado: guarda o pedido e devolve (ou levanta) a próxima resposta."""
        fila = list(respostas)

        def dispatch(job, key, step, extra, timeout_s=0):
            self.pedidos.append({"key": key, "step": step, **extra})
            r = fila.pop(0)
            if isinstance(r, BaseException):
                raise r
            return r
        return mock.patch("app.graph.dispatch", side_effect=dispatch)

    def mensagens(self, job_id):
        return [(m["turno"], m["autor"]) for m in cp.get_conversa(job_id)["mensagens"]]

    def test_previa_por_turno_e_interrupcao(self):
        with self.despacho({"resposta": "Editei", "diff_stat": "app.py", "previa_conversa": {"head": "a"*40}}, {"resposta": "Desfiz", "diff_stat": ""}):
            jid = cp.criar(cp.ConversaInput(repo="demo", agente="claude", mensagem="Edite o projeto"))["id"]
            self.assertEqual(cp.get_conversa(jid)["previa"]["head"], "a"*40)
            cp.enviar(jid, cp.MensagemInput(texto="Desfaça"))
            self.assertIsNone(cp.get_conversa(jid)["previa"])
        self.db.set_job(jid, status="running", current_step="turno-3")
        self.db.q("INSERT INTO tasks (job_id, key, step, payload) VALUES (%s, 'turno-3', 'conversa', '{}')", jid)
        with self.assertRaises(cp.HTTPException) as exc:
            cp.interromper(jid, 2)
        self.assertEqual(exc.exception.status_code, 409)
        cp.interromper(jid, 3)
        self.assertEqual(self.db.one("SELECT status FROM tasks WHERE job_id=%s", jid)["status"], "cancelled")

    def test_dois_turnos_continuam_a_sessao(self):
        with self.despacho({"resposta": "Olá, li o README.", "session": "s1", "diff_stat": ""},
                           {"resposta": "Mudei o app.js.", "session": "s2", "diff_stat": " src/app.js | 2 +-", "arquivos": ["src/app.js"]}):
            job_id = cp.criar(cp.ConversaInput(repo="demo", agente="claude", mensagem="O que este repo faz?"))["id"]
            c = cp.get_conversa(job_id)
            self.assertEqual((c["status"], c["titulo"], c["modo"]), ("conversa", "O que este repo faz?", "edicao"))
            cp.enviar(job_id, cp.MensagemInput(texto="Troque o 500 por 400."))
        self.assertEqual(self.mensagens(job_id), [(1, "pessoa"), (1, "agente"), (2, "pessoa"), (2, "agente")])
        primeiro, segundo = self.pedidos
        self.assertEqual((primeiro["key"], primeiro["step"], primeiro["resume"]), ("turno-1", "conversa", None))
        self.assertIn("O que este repo faz?", primeiro["prompt"])
        self.assertIn("Modo edição", primeiro["prompt"])
        # O segundo turno manda só a mensagem nova na sessão do primeiro; o completo (sessão nova) traz o histórico.
        self.assertEqual((segundo["prompt"], segundo["resume"], segundo["resume_agent"]), ("Troque o 500 por 400.", "s1", "claude"))
        self.assertIn("Olá, li o README.", segundo["completo"])
        c = cp.get_conversa(job_id)
        self.assertEqual((c["status"], c["diff_stat"]), ("conversa", " src/app.js | 2 +-"))
        self.assertEqual(c["mensagens"][-1]["info"]["arquivos"], ["src/app.js"])

    def test_turno_rodando_recusa_outra_mensagem(self):
        job_id = cp.criar(cp.ConversaInput(repo="demo"))["id"]
        self.db.set_job(job_id, status="running")
        with self.assertRaises(HTTPException) as e:
            cp.enviar(job_id, cp.MensagemInput(texto="oi"))
        self.assertEqual(e.exception.status_code, 409)

    def test_falha_volta_para_a_pessoa(self):
        from app.graph import StepFailed
        with self.despacho(StepFailed("turno-1: provedor recusou")):
            job_id = cp.criar(cp.ConversaInput(repo="demo", mensagem="oi"))["id"]
        c = cp.get_conversa(job_id)
        self.assertEqual((c["status"], c["mensagens"][-1]["autor"]), ("conversa", "erro"))
        self.assertIn("provedor recusou", c["mensagens"][-1]["texto"])

    def test_teto_segura_o_turno_e_a_conversa_continua(self):
        from app.graph import Cancelled

        def parado(job, key, step, extra, timeout_s=0):
            self.db.set_job(job["id"], status="budget_exceeded")
            self.db.event(job["id"], "warn", "turno-1: o job já gastou US$ 5.00", "turno-1")
            raise Cancelled(key)
        with mock.patch("app.graph.dispatch", side_effect=parado):
            job_id = cp.criar(cp.ConversaInput(repo="demo", mensagem="oi"))["id"]
        c = cp.get_conversa(job_id)
        self.assertEqual(c["status"], "conversa")
        self.assertIn("US$ 5.00", c["mensagens"][-1]["texto"])

    def test_encerrar(self):
        job_id = cp.criar(cp.ConversaInput(repo="demo"))["id"]
        self.assertEqual(cp.encerrar(job_id)["status"], "encerrada")
        with self.assertRaises(HTTPException):
            cp.enviar(job_id, cp.MensagemInput(texto="oi"))
        self.assertEqual([c["id"] for c in cp.list_conversas()], [job_id])

    def test_retomar_depois_do_reinicio_roda_o_turno_pendente(self):
        job_id = cp.criar(cp.ConversaInput(repo="demo"))["id"]
        self.db.q("INSERT INTO conversa_mensagens (job_id, turno, autor, texto) VALUES (%s, 1, 'pessoa', 'oi')", job_id)
        self.db.set_job(job_id, status="running", current_step="turno-1")
        with self.despacho({"resposta": "oi!", "session": "s"}):
            cp.retomar(job_id)
        self.assertEqual(self.mensagens(job_id), [(1, "pessoa"), (1, "agente")])
        self.assertEqual(self.pedidos[0]["key"], "turno-1")

    def test_virar_job_leva_o_pedido_e_o_checkpoint(self):
        with self.despacho({"resposta": "Troquei o 500 por 400 em src/app.js.", "session": "s1", "diff_stat": " src/app.js | 2 +-"}):
            job_id = cp.criar(cp.ConversaInput(repo="demo", agente="claude", mensagem="Troque o 500 por 400."))["id"]
        self.db.q("INSERT INTO job_checkpoints (job_id, base, patch, task_key) VALUES (%s, 'abc', 'diff --git a/x b/x', 'turno-1')", job_id)
        with mock.patch("app.conducao.start") as start:
            novo = cp.virar_job(job_id, cp.VirarJobInput())["id"]
        start.assert_called_once_with(novo, None)
        job = self.db.one("SELECT title, issue, agent, ticket FROM jobs WHERE id = %s", novo)
        self.assertEqual((job["title"], job["agent"], job["ticket"]["conversa"]), ("Troque o 500 por 400.", "claude", job_id))
        self.assertIn("- (turno 1) Troque o 500 por 400.", job["issue"])
        self.assertIn("Troquei o 500 por 400", job["issue"])
        self.assertIn("src/app.js | 2 +-", job["issue"])
        self.assertEqual(self.db.one("SELECT base, patch FROM job_checkpoints WHERE job_id = %s", novo), {"base": "abc", "patch": "diff --git a/x b/x"})
        c = cp.get_conversa(job_id)
        self.assertEqual((c["status"], c["virou_job"], c["mensagens"][-1]["autor"]), ("encerrada", novo, "sistema"))
        self.assertEqual(cp.diff(job_id), "diff --git a/x b/x")
        with self.assertRaises(HTTPException):
            cp.virar_job(job_id, cp.VirarJobInput())

    def test_virar_job_sem_pedido_recusa(self):
        job_id = cp.criar(cp.ConversaInput(repo="demo"))["id"]
        with self.assertRaises(HTTPException) as e:
            cp.virar_job(job_id, cp.VirarJobInput())
        self.assertEqual(e.exception.status_code, 400)

    def test_anexos_vao_com_a_mensagem_e_ficam_no_canal(self):
        import asyncio

        from app import canal, conversa_anexos

        class Corpo:
            def __init__(self, b):
                self.b = b

            async def body(self):
                return self.b
        with mock.patch.object(canal, "gravar"):
            png = asyncio.run(conversa_anexos.subir_anexo_conversa(Corpo(b"\x89PNG\r\n\x1a\nimg"), nome="tela.png"))
            log = asyncio.run(conversa_anexos.subir_anexo_conversa(Corpo(b"erro na linha 3"), nome="app.log"))
            # O plugin do VVPost só manda texto: o mesmo arquivo em base64 dá o mesmo sha256.
            import base64
            em_texto = asyncio.run(conversa_anexos.subir_anexo_conversa(Corpo(base64.b64encode(b"erro na linha 3")), nome="app.log", base64=True))
            self.assertEqual(em_texto["sha256"], log["sha256"])
            with self.assertRaises(HTTPException):
                asyncio.run(conversa_anexos.subir_anexo_conversa(Corpo(b"n%o"), nome="app.log", base64=True))
            with self.assertRaises(HTTPException):
                asyncio.run(conversa_anexos.subir_anexo_conversa(Corpo(b"\x00\x01rom"), nome="jogo.bin"))
        with self.despacho({"resposta": "Vi a tela.", "session": "s1"}, {"resposta": "Vi o log.", "session": "s1"}):
            job_id = cp.criar(cp.ConversaInput(repo="demo", agente="claude", mensagem="O que há nesta tela?", anexos=[png["sha256"]]))["id"]
            cp.enviar(job_id, cp.MensagemInput(texto="E este log?", anexos=[log["sha256"], png["sha256"]]))
        um, dois = self.pedidos
        self.assertIn(".vvbuilder-anexos/turno-1/tela.png (image/png", um["prompt"])
        self.assertEqual(um["anexos"], [{"sha256": png["sha256"], "caminho": ".vvbuilder-anexos/turno-1/tela.png"}])
        # O turno 2 leva os anexos de toda a conversa (a máquina nova baixa o que falta), e o histórico cita o do turno 1.
        self.assertEqual([a["caminho"] for a in dois["anexos"]], [".vvbuilder-anexos/turno-1/tela.png", ".vvbuilder-anexos/turno-2/app.log",
                                                                 ".vvbuilder-anexos/turno-2/tela.png"])
        self.assertIn(".vvbuilder-anexos/turno-2/app.log (text/plain", dois["prompt"])
        self.assertIn("(anexos: .vvbuilder-anexos/turno-1/tela.png)", dois["completo"])
        msg = cp.get_conversa(job_id)["mensagens"][0]
        self.assertEqual(msg["info"]["anexos"][0]["nome"], "tela.png")
        # A nota da pessoa no canal do job: o worker baixa por ela, e a retenção a conta.
        self.assertTrue(canal.citado_no_repo(log["sha256"], "demo"))
        with self.assertRaises(HTTPException) as e:
            cp.enviar(job_id, cp.MensagemInput(texto="e este?", anexos=["a" * 64]))
        self.assertEqual(e.exception.status_code, 400)
        with self.assertRaises(HTTPException):
            cp.criar(cp.ConversaInput(repo="demo", anexos=[png["sha256"]]))


if __name__ == "__main__":
    unittest.main()
