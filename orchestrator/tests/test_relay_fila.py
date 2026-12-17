"""A fila do relay no orquestrador (relay_fila.py): o kit publica e atende pelo portão, o chat pega, pede ações e entrega.

As regras sem banco (o db.q e o db.one de mentira) rodam sempre; o caminho inteiro no Postgres, com VVBUILDER_TEST_DB:

    cd orchestrator && python3 -m unittest tests.test_relay_fila
"""

import asyncio
import os
import unittest
from unittest import mock

from app import relay_fila as fila

DB = os.environ.get("VVBUILDER_TEST_DB")


class Regras(unittest.TestCase):
    def test_espera_fica_no_teto(self):
        self.assertEqual(fila._espera(None), fila.ESPERA_PADRAO_S)
        self.assertEqual(fila._espera(90), fila.ESPERA_MAX_S)
        self.assertEqual(fila._espera(-3), 0)
        self.assertEqual(fila._espera("x"), fila.ESPERA_PADRAO_S)
        self.assertEqual(fila._espera("2.5"), 2.5)

    def test_publicar_nova(self):
        with mock.patch.object(fila.db, "q") as q, mock.patch.object(fila.db, "one", return_value={"id": "s1"}) as one:
            self.assertEqual(fila.publicar(7, "s1", "Faça X.", "api", ["vvpost"], "code"), {"id": "s1"})
        args = one.call_args.args
        self.assertIn("INSERT INTO relay_tarefas", args[0])
        self.assertEqual(args[1:5], ("s1", 7, "code", "Faça X."))
        self.assertIn("DELETE FROM relay_tarefas", q.call_args.args[0])  # a faxina das fechadas antigas

    def test_id_de_outro_job_nao_e_continuado(self):
        with mock.patch.object(fila.db, "q"), mock.patch.object(fila.db, "one", side_effect=[None, {"id": "s1", "job_id": 8, "estado": "entregue", "passo": "code"}]):
            with self.assertRaises(fila.Erro) as e:
                fila.publicar(7, "s1", "x", "api", [], "code")
        self.assertEqual(e.exception.status, 409)

    def test_id_invalido(self):
        with self.assertRaises(fila.Erro) as e:
            fila.publicar(7, "../x", "x", "api", [], None)
        self.assertEqual(e.exception.status, 400)

    def test_republicar_aberta_no_mesmo_passo_nao_muda(self):
        existente = {"id": "s1", "job_id": 7, "estado": "em_andamento", "passo": "code"}
        with mock.patch.object(fila.db, "q") as q, mock.patch.object(fila.db, "one", side_effect=[None, existente]):
            fila.publicar(7, "s1", "x", "api", [], "code")
        self.assertEqual(len(q.call_args_list), 1)  # só a faxina

    def test_entregue_volta_como_continuacao(self):
        for estado, passo in (("entregue", "fix-1"), ("desistiu", "fix-1"), ("encerrada", "code"), ("em_andamento", "fix-1")):
            existente = {"id": "s1", "job_id": 7, "estado": estado, "passo": "code"}
            with mock.patch.object(fila.db, "q") as q, mock.patch.object(fila.db, "one", side_effect=[None, existente]):
                fila.publicar(7, "s1", "Agora o fix.", "api", [], passo)
            sql, *args = q.call_args.args
            self.assertIn("estado = 'esperando'", sql, estado)
            self.assertEqual(args[:2], ["\n\n--- continuação ---\nAgora o fix.", passo])
            self.assertIn("o passo recomeçou", q.call_args_list[1].args[0])  # as ações sem resposta do turno antigo

    def test_kit_de_outro_job_recebe_404(self):
        with mock.patch.object(fila.db, "one", return_value={"id": "s1", "job_id": 8, "estado": "esperando"}):
            with self.assertRaises(fila.Erro) as e:
                asyncio.run(fila.proxima_acao(7, "s1", 0))
        self.assertEqual(e.exception.status, 404)

    def test_sem_acao_volta_none_no_prazo(self):
        respostas = [{"id": "s1", "job_id": 7, "estado": "esperando"}]
        with mock.patch.object(fila.db, "one", side_effect=lambda *a: respostas.pop(0) if respostas else None), mock.patch.object(fila, "INTERVALO_S", 0.01):
            self.assertIsNone(asyncio.run(fila.proxima_acao(7, "s1", 0.02)))

    def test_acao_entregue_ao_kit(self):
        acao = {"id": "a1", "tipo": "ler", "args": {"caminho": "x"}}
        with mock.patch.object(fila.db, "one", side_effect=[{"id": "s1", "job_id": 7, "estado": "em_andamento"}, acao]) as one:
            self.assertEqual(asyncio.run(fila.proxima_acao(7, "s1", 5)), acao)
        self.assertIn("FOR UPDATE SKIP LOCKED", one.call_args.args[0])

    def test_tipo_desconhecido(self):
        with self.assertRaises(fila.Erro) as e:
            asyncio.run(fila.acao(None, "apagar_tudo", {}))
        self.assertEqual(e.exception.status, 400)

    def test_acao_sem_tarefa_em_andamento(self):
        with mock.patch.object(fila.db, "one", return_value={"id": "s1", "estado": "entregue"}):
            with self.assertRaises(fila.Erro) as e:
                asyncio.run(fila.acao("s1", "ler", {"caminho": "x"}))
        self.assertEqual(e.exception.status, 409)
        with mock.patch.object(fila.db, "one", return_value=None):
            with self.assertRaises(fila.Erro) as e:
                asyncio.run(fila.acao(None, "ler", {"caminho": "x"}))
        self.assertEqual(e.exception.status, 404)

    def test_estado_conta_e_marca_o_largado(self):
        abertas = [{"id": "a", "estado": "esperando", "parado_s": 10.0, "rodando": False},
                   {"id": "b", "estado": "em_andamento", "parado_s": 16 * 60.0, "rodando": False},
                   {"id": "c", "estado": "em_andamento", "parado_s": 20 * 60.0, "rodando": True},
                   {"id": "d", "estado": "em_andamento", "parado_s": 60.0, "rodando": False}]
        with mock.patch.object(fila.db, "q", side_effect=[[], abertas]), mock.patch.object(fila.db, "one", return_value={"s": 90.0}):
            e = fila.estado()
        self.assertEqual(e["esperando"], 1)
        self.assertEqual(e["ultima_atividade_ha_min"], 1.5)
        self.assertEqual([(t["tarefa_id"], t["largado"], t["acao_rodando"]) for t in e["em_andamento"]],
                         [("b", True, False), ("c", False, True), ("d", False, False)])
        self.assertEqual(e["em_andamento"][0]["parado_ha_min"], 16.0)

    def test_estado_sem_nada(self):
        with mock.patch.object(fila.db, "q", side_effect=[[], []]), mock.patch.object(fila.db, "one", return_value={"s": None}):
            self.assertEqual(fila.estado(), {"esperando": 0, "em_andamento": [], "ultima_atividade_ha_min": None})

    def test_passo_morto_sai_da_fila(self):
        with mock.patch.object(fila.db, "q") as q:
            fila.encerrar_mortas()
        sql = q.call_args.args[0]
        self.assertIn("k.status IN ('queued', 'running')", sql)
        self.assertIn("r.passo IS NOT NULL", sql)

    def test_proxima_vazia_diz_se_terminou(self):
        with mock.patch.object(fila.db, "q"), mock.patch.object(fila.db, "one", side_effect=[None, {"abertas": False, "parada": True}]):
            self.assertEqual(asyncio.run(fila.proxima(0)), {"vazia": True, "terminou": True})
        with mock.patch.object(fila.db, "q"), mock.patch.object(fila.db, "one", side_effect=[None, {"abertas": True, "parada": True}]):
            self.assertEqual(asyncio.run(fila.proxima(0)), {"vazia": True, "terminou": False})
        with mock.patch.object(fila.db, "q"), mock.patch.object(fila.db, "one", return_value={"id": "s2", "repo": "api"}) as one:
            self.assertEqual(asyncio.run(fila.proxima(0, exceto="s1")), {"tarefa_id": "s2", "repo": "api"})
        self.assertEqual(one.call_args.args[1], "s1")


@unittest.skipUnless(DB, "VVBUILDER_TEST_DB não definido")
class NoBanco(unittest.TestCase):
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
        fila.init()
        self.db = db
        db.q("INSERT INTO repos (name) VALUES ('api')")
        self.job = db.one("INSERT INTO jobs (repo, title, issue, agent, status) VALUES ('api', 'T', 'faça', 'acp-relay', 'running') RETURNING id")["id"]
        db.q("INSERT INTO tasks (job_id, key, step, payload, status) VALUES (%s, 'code', 'code', '{}', 'running')", self.job)
        p = mock.patch.object(fila, "INTERVALO_S", 0.05)
        p.start()
        self.addCleanup(p.stop)

    def kit(self, tid, responder):
        """O kit: pega a próxima ação e devolve o resultado."""
        async def rodar():
            acao = await fila.proxima_acao(self.job, tid, 5)
            await asyncio.to_thread(fila.resultado, self.job, tid, acao["id"], True, responder(acao))
            return acao
        return rodar()

    def test_o_caminho_inteiro(self):
        self.assertEqual(fila.publicar(self.job, "s1", "Implemente soma.", "api", ["vvpost"], "code"), {"id": "s1"})
        self.assertEqual(fila.estado()["esperando"], 1)
        t = fila.tarefas()["tarefas"][0]
        self.assertEqual((t["id"], t["job_id"], t["passo"], t["estado"], t["inicio_do_pedido"]), ("s1", self.job, "code", "esperando", "Implemente soma."))
        pega = fila.pegar()
        self.assertEqual((pega["id"], pega["prompt"], pega["mcps"], pega["passo"]), ("s1", "Implemente soma.", ["vvpost"], "code"))
        with self.assertRaises(fila.Erro):
            fila.pegar()  # nenhuma esperando

        async def os_dois():
            return await asyncio.gather(fila.acao(None, "ler", {"caminho": "calc.py"}, 5), self.kit("s1", lambda a: "1\tdef soma"))
        r, acao = asyncio.run(os_dois())
        self.assertEqual((r["pronta"], r["ok"], r["saida"]), (True, True, "1\tdef soma"))
        self.assertEqual((acao["tipo"], acao["args"]), ("ler", {"caminho": "calc.py"}))
        with self.assertRaises(fila.Erro) as e:
            asyncio.run(fila.aguardar(r["acao_id"], 0))  # já entregue
        self.assertEqual(e.exception.status, 404)

        # Sem o kit responder no prazo: a ação fica pendente e o chat aguarda depois.
        r = asyncio.run(fila.acao("s1", "rodar", {"comando": "make"}, 0.1))
        self.assertFalse(r["pronta"])
        self.assertTrue(fila.estado()["em_andamento"][0]["acao_rodando"])

        async def depois():
            return await asyncio.gather(fila.aguardar(r["acao_id"], 5), self.kit("s1", lambda a: "ok"))
        self.assertEqual(asyncio.run(depois())[0]["saida"], "ok")

        async def entrega():
            return await asyncio.gather(fila.entregar(None, "feito", 5), self.kit("s1", lambda a: "entregue"))
        r, acao = asyncio.run(entrega())
        self.assertTrue(r["pronta"])
        self.assertEqual(acao["args"], {"resumo": "feito"})
        self.assertEqual(fila.estado()["em_andamento"], [])
        self.assertEqual(asyncio.run(fila.proxima(0, exceto="s1")), {"vazia": True, "terminou": False})

        # O turno seguinte da esteira na mesma sessão: continuação.
        self.db.q("UPDATE tasks SET status = 'done' WHERE job_id = %s", self.job)
        self.db.q("INSERT INTO tasks (job_id, key, step, payload, status) VALUES (%s, 'fix-1', 'fix', '{}', 'running')", self.job)
        fila.publicar(self.job, "s1", "Corrija.", "api", [], "fix-1")
        self.assertEqual(asyncio.run(fila.proxima(0)), {"tarefa_id": "s1", "repo": "api"})
        self.assertEqual(fila.pegar("s1")["prompt"], "Implemente soma.\n\n--- continuação ---\nCorrija.")
        self.assertEqual(fila.desistir("s1", "impossível"), {"ok": True})
        self.assertEqual(asyncio.run(fila.proxima_acao(self.job, "s1", 1))["tipo"], "desistir")

    def test_passo_que_acabou_nao_aparece(self):
        fila.publicar(self.job, "s1", "x", "api", [], "code")
        self.db.q("UPDATE tasks SET status = 'cancelled' WHERE job_id = %s", self.job)
        self.assertEqual(fila.tarefas(), {"tarefas": []})
        self.assertEqual(fila.estado()["esperando"], 0)
        with self.assertRaises(fila.Erro) as e:
            fila.pegar("s1")
        self.assertEqual(e.exception.status, 409)

    def test_kit_encerra_e_quem_esperava_recebe_a_falha(self):
        fila.publicar(self.job, "s1", "x", "api", [], "code")
        fila.pegar("s1")
        r = asyncio.run(fila.acao("s1", "rodar", {"comando": "make"}, 0))
        fila.encerrar(self.job, "s1", "o chat ficou 2 h sem agir")
        r = asyncio.run(fila.aguardar(r["acao_id"], 1))
        self.assertEqual((r["ok"], r["saida"]), (False, "o passo foi encerrado: o chat ficou 2 h sem agir"))
        self.assertEqual(fila.estado()["em_andamento"], [])
        # O kit de outro job não vê a tarefa; o mesmo id publicado por outro job é recusado.
        with self.assertRaises(fila.Erro) as e:
            fila.resultado(self.job + 1, "s1", "x", True, "")
        self.assertEqual(e.exception.status, 404)
        with self.assertRaises(fila.Erro) as e:
            fila.publicar(self.job + 1, "s1", "x", "api", [], "code")
        self.assertEqual(e.exception.status, 409)

    def test_terminou_depois_de_15_min_sem_tarefa_nova(self):
        self.assertEqual(asyncio.run(fila.proxima(0)), {"vazia": True, "terminou": True})
        fila.publicar(self.job, "s1", "x", "api", [], "code")
        fila.pegar("s1")
        asyncio.run(fila.entregar("s1", "fim", 0))
        self.assertFalse(asyncio.run(fila.proxima(0))["terminou"])
        self.db.q("UPDATE relay_tarefas SET criada = now() - interval '16 minutes'")
        self.assertTrue(asyncio.run(fila.proxima(0))["terminou"])


if __name__ == "__main__":
    unittest.main()
