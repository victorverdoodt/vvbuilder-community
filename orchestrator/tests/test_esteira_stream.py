"""O canal único da página Esteira (esteira_stream.py): as partes pedidas, o aviso que suja a parte certa e o histórico
do núcleo da linha do tempo. Sem banco, a escolha das partes e os avisos; com VVBUILDER_TEST_DB, o retrato de cada
parte lido do banco e o stream aberto de verdade:

    cd orchestrator && python3 -m unittest tests.test_esteira_stream
"""

import asyncio
import json
import os
import unittest

from app import esteira_stream

DB = os.environ.get("VVBUILDER_TEST_DB")


class Partes(unittest.TestCase):
    def test_vazio_ou_desconhecido_vira_todas(self):
        self.assertEqual(esteira_stream.escolher_partes(None), ["agora", "decisoes", "nucleo"])
        self.assertEqual(esteira_stream.escolher_partes("xyz"), ["agora", "decisoes", "nucleo"])

    def test_na_ordem_do_canal(self):
        self.assertEqual(esteira_stream.escolher_partes("nucleo, decisoes"), ["decisoes", "nucleo"])
        self.assertEqual(esteira_stream.escolher_partes("decisoes"), ["decisoes"])

    def test_cada_aviso_suja_a_sua_parte(self):
        self.assertEqual(esteira_stream.AVISOS, {"vvb_task": "agora", "vvb_job": "agora", "vvb_decisao": "decisoes"})

        async def caso():
            eu = esteira_stream.Ouvinte(asyncio.get_running_loop())
            esteira_stream._ouvintes.add(eu)
            try:
                esteira_stream._acordar("decisoes")
                await asyncio.wait_for(eu.acordou.wait(), 1)
                return set(eu.sujas)
            finally:
                esteira_stream._ouvintes.discard(eu)

        self.assertEqual(asyncio.run(caso()), {"decisoes"})

    def test_a_mudanca_e_o_ponto_caem_num_no_do_grafo(self):
        from app import esteira_nova, grafo
        self.assertLessEqual(set(esteira_stream.NO_DA_MUDANCA), set(esteira_nova.MUDANCAS))
        nos = set(grafo.NOMES) | {"dividir", "auditoria"}
        for mudanca, alvos in esteira_stream.NO_DA_MUDANCA.items():
            self.assertIn(alvos[-1], nos, mudanca)  # o último é sempre um passo que o grafo desenha
        self.assertEqual(esteira_stream.nos_do_alvo("esteira:dividir@3"), ["dividir"])
        self.assertEqual(esteira_stream.nos_do_alvo("esteira:smoke_antes@3"), ["smoke", "gates"])
        self.assertEqual(esteira_stream.nos_do_alvo("decisao:triagem"), ["gates"])
        self.assertEqual(esteira_stream.nos_do_alvo("mecanismo:web"), [])

    def test_a_rota_esta_no_app(self):
        from app import main
        self.assertIn("/api/esteira/stream", main.app.openapi()["paths"])


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class NoBanco(unittest.TestCase):
    def setUp(self):
        from app import db, decisoes, decisoes_ao_vivo, nucleo, replicas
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
        db.script(decisoes.SCHEMA)
        db.script(decisoes_ao_vivo.SCHEMA)
        db.script(nucleo.SCHEMA)
        db.script(replicas.SCHEMA)
        esteira_stream._cache.clear()
        self.db = db

    def historico(self, alvo, de, para, geracao=1):
        self.db.q("INSERT INTO nucleo_historico (alvo, de, para, motivo, evidencia) VALUES (%s, %s, %s, 'm', %s::jsonb)",
                  alvo, de, para, json.dumps({"_geracao": geracao}))

    def test_nucleo_com_desfecho_e_filtro_do_projeto(self):
        self.historico("esteira:dividir@3", "sombra", "guarda")
        self.historico("esteira:dividir@4", "guarda", "aplicado", 2)
        tudo = esteira_stream.nucleo()
        self.assertEqual([(r["alvo"], r["desfecho"], r["geracao"]) for r in tudo["linhas"]],
                         [("esteira:dividir@4", "consolidou", 2), ("esteira:dividir@3", "subiu", 1)])
        self.assertNotIn("evidencia", tudo["linhas"][0])
        self.assertEqual(tudo["linhas"][0]["nos"], ["dividir"])
        self.assertEqual(tudo["ultima_id"], tudo["linhas"][0]["id"])
        self.assertEqual([r["alvo"] for r in esteira_stream.nucleo(3)["linhas"]], ["esteira:dividir@3"])

    def test_cada_parte_tem_o_retrato_dela(self):
        from app import decisoes
        decisoes.registrar("triagem", "fix", modelo="medir", projeto=1, repo="dw3")
        d = esteira_stream.retrato("decisoes", None, 1, 7)
        self.assertEqual({p["id"]: p["total"] for p in d["pontos"] if p["total"]}, {"triagem": 1})
        a = esteira_stream.retrato("agora", None, None, 7)
        self.assertIsNone(a["fluxo"])  # sem job, nada a seguir
        self.assertEqual(esteira_stream.retrato("nucleo", None, None, 7)["linhas"], [])

    def test_parte_que_falha_vira_erro_e_o_stream_segue(self):
        from unittest import mock
        self.historico("esteira:dividir@3", "sombra", "guarda")

        class Pedido:
            n = 0

            async def is_disconnected(self):
                self.n += 1
                return self.n > 1

        async def ler():
            resp = await esteira_stream.stream(Pedido(), partes="decisoes,nucleo", dias=7)
            return "".join([x async for x in resp.body_iterator])

        esteira_stream._cache.clear()
        with mock.patch.object(esteira_stream.decisoes_ao_vivo, "retrato", side_effect=RuntimeError("sem tabela")):
            texto = asyncio.run(ler())
        eventos = [b.split("\n")[0][len("event: "):] for b in texto.split("\n\n") if b.startswith("event: ")]
        self.assertEqual(eventos, ["erro", "nucleo"])
        self.assertIn('"parte": "decisoes"', texto)

    def test_o_retrato_e_compartilhado_e_o_aviso_o_apaga(self):
        from unittest import mock
        esteira_stream._cache.clear()
        with mock.patch.object(esteira_stream, "_retrato", side_effect=lambda *a: object()) as r:
            a = esteira_stream.retrato("nucleo", None, None, 7)
            self.assertIs(esteira_stream.retrato("nucleo", None, None, 7), a)
            esteira_stream._acordar("nucleo")
            self.assertIsNot(esteira_stream.retrato("nucleo", None, None, 7), a)
        self.assertEqual(r.call_count, 2)

    def test_o_stream_manda_o_retrato_de_cada_parte(self):
        esteira_stream._cache.clear()
        from app import decisoes
        decisoes.registrar("triagem", "fix", modelo="medir")
        self.historico("esteira:dividir@3", "sombra", "guarda")

        class Pedido:
            def __init__(self):
                self.n = 0

            async def is_disconnected(self):
                self.n += 1
                return self.n > 1

        async def ler():
            resp = await esteira_stream.stream(Pedido(), partes="decisoes,nucleo", dias=7)
            return "".join([x async for x in resp.body_iterator])

        texto = asyncio.run(ler())
        eventos = {b.split("\n")[0][len("event: "):]: json.loads(b.split("\n")[1][len("data: "):])
                   for b in texto.split("\n\n") if b.startswith("event: ")}
        self.assertEqual(set(eventos), {"decisoes", "nucleo"})
        self.assertEqual(eventos["nucleo"]["linhas"][0]["desfecho"], "subiu")
        self.assertEqual({p["id"] for p in eventos["decisoes"]["pontos"] if p["total"]}, {"triagem"})


if __name__ == "__main__":
    unittest.main()
