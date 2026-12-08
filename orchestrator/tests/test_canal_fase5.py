"""O canal do job, fase 5 (canal.py, canal_retencao.py): a passagem e as notas ficam no canal e são lidas de lá, a mídia
da evidência vai para os anexos em vez de data URL no banco, e os anexos expiram 90 dias depois que o job fecha. Contra
Postgres (VVBUILDER_TEST_DB):

    cd orchestrator && python3 -m unittest tests.test_canal_fase5
"""

import base64
import hashlib
import os
import tempfile
import unittest
from unittest import mock

from fastapi import HTTPException

from app import canal

DB = os.environ.get("VVBUILDER_TEST_DB")
GIF = b"GIF89a" + b"\x01" * 40
DATA_URL = "data:image/gif;base64," + base64.b64encode(GIF).decode()


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class Fase5(unittest.TestCase):
    def setUp(self):
        from app import db, notas_gerente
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
        notas_gerente.init()
        canal.init()
        self.db = db
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for p in (mock.patch.object(canal, "PASTA", self.dir.name), mock.patch.object(canal.anexos_s3, "config", return_value=None)):
            p.start()
            self.addCleanup(p.stop)

    def job(self, status="running", dias=0):
        return self.db.one("""INSERT INTO jobs (repo, title, issue, agent, status, updated_at)
                              VALUES ('dw3', 't', '', 'simulado', %s, now() - make_interval(days => %s)) RETURNING id""", status, dias)["id"]

    def task(self, job_id, key="evidence"):
        return self.db.one("INSERT INTO tasks (job_id, key, step, payload, status) VALUES (%s, %s, %s, '{}', 'running') RETURNING id",
                           job_id, key, key.split("-")[0])["id"]

    # ------------------------------------------------------------ passagem

    def test_passagem_vai_ao_canal_uma_vez_e_o_pedido_le_de_la(self):
        from app import graph
        jid = self.job()
        canal.espelhar_passagem(jid, "code", "### Coder")
        canal.espelhar_passagem(jid, "fix-1", "### Fixer 1")
        canal.espelhar_passagem(jid, "fix-1", "### Fixer 1 de novo")  # o mesmo passo não repete
        self.assertIsNone(canal.espelhar_passagem(jid, "critique-1", "### Revisor"))
        self.assertEqual(canal.passagens(jid), ["### Coder", "### Fixer 1"])
        ms = canal.mensagens(jid)
        self.assertEqual([(m["de"], m["tipo"], m["espelho"]) for m in ms], [("coder", "passagem", "passagem"), ("fixer", "passagem", "passagem")])
        # O canal manda; o estado do grafo só vale no job de antes da fase 5.
        self.assertIn("### Fixer 1", graph.passagem_text({"job_id": jid, "passagens": ["### velha"]}))
        self.assertNotIn("velha", graph.passagem_text({"job_id": jid, "passagens": ["### velha"]}))
        self.assertEqual(graph.passagem_text({"job_id": self.job(), "passagens": ["### velha"]}), "### velha")

    def test_despacho_copia_a_passagem_do_resultado(self):
        from app import graph  # noqa: F401 - o grafo carrega o despacho
        from app import grafo_despacho
        jid = self.job()
        grafo_despacho.espelhar_passagem({"id": jid}, "fix-2", {"passagem": "### Fixer 2", "summary": "x"})
        grafo_despacho.espelhar_passagem({"id": jid}, "fix-3", {"summary": "sem passagem"})
        self.assertEqual(canal.passagens(jid), ["### Fixer 2"])

    def test_bloco_do_canal_nao_repete_passagem_nem_nota(self):
        from app import notas_gerente
        jid = self.job()
        canal.espelhar_passagem(jid, "code", "### Coder")
        notas_gerente.adicionar(jid, "não mexa no save", "victor")
        canal.postar(jid, "critique-1", "revisor", "texto", "olhe o quadro 3")
        bloco = canal.bloco(jid, "fix-1")
        self.assertIn("olhe o quadro 3", bloco)
        self.assertNotIn("### Coder", bloco)
        self.assertNotIn("não mexa no save", bloco)

    # ------------------------------------------------------------ notas

    def test_nota_do_gerente_aparece_no_canal(self):
        from app import notas_gerente
        jid = self.job()
        nota = notas_gerente.adicionar(jid, "use o state cena3", "victor")
        ms = canal.mensagens(jid)
        self.assertEqual([(m["de"], m["tipo"], m["texto"], m["espelho"]) for m in ms],
                         [("gerente:victor", "nota", "use o state cena3", f"nota:{nota['id']}")])

    def test_mensagem_da_pessoa_para_todos_vira_nota_do_gerente(self):
        from app import notas_gerente
        jid = self.job()
        canal.pessoa_postar(jid, canal.PessoaInput(texto="pare de reverter a main", por="victor"))
        canal.pessoa_postar(jid, canal.PessoaInput(texto="só para o Fixer", para="fixer", por="victor"))
        notas = notas_gerente.do_job(jid)
        self.assertEqual([(n["autor"], n["texto"]) for n in notas], [("victor", "pare de reverter a main")])
        ms = canal.mensagens(jid)
        # Uma mensagem só por nota: a do canal ganha a marca, não uma cópia.
        self.assertEqual([(m["de"], m["texto"], m["espelho"]) for m in ms],
                         [("pessoa:victor", "pare de reverter a main", f"nota:{notas[0]['id']}"), ("pessoa:victor", "só para o Fixer", None)])

    # ------------------------------------------------------------ mídia

    def test_midia_do_artefato_vai_para_os_anexos(self):
        from app import api_jobs, api_worker, ficha
        jid = self.job()
        tid = self.task(jid)
        api_worker.task_artifact(tid, api_worker.ArtifactInput(name="m6.gif", kind="midia", content=DATA_URL))
        api_worker.task_artifact(tid, api_worker.ArtifactInput(name="m6-copia.gif", kind="midia", content=DATA_URL))
        sha = hashlib.sha256(GIF).hexdigest()
        arts = self.db.q("SELECT id, content FROM artifacts WHERE job_id = %s ORDER BY id", jid)
        self.assertEqual([a["content"] for a in arts], [f"canal:{sha}"] * 2)
        self.assertTrue(os.path.isfile(os.path.join(self.dir.name, sha[:2], sha)))
        # A mensagem de evidência entra uma vez por job, e a aba Canal mostra a mídia.
        self.assertEqual([(m["tipo"], m["anexos"][0]["sha256"]) for m in canal.mensagens(jid)], [("evidencia", sha)])
        r = api_jobs.get_artifact(jid, arts[0]["id"])
        self.assertEqual((r.body, r.media_type), (GIF, "image/gif"))
        self.assertEqual(api_jobs.get_job(jid)["artifacts"][0]["size"], len(GIF))
        self.assertEqual(ficha.conferir_midia("m6.gif", "midia", arts[0]["content"])["bytes"], len(GIF))

    def test_data_url_que_o_canal_recusa_fica_como_veio(self):
        jid = self.job()
        estranho = "data:image/gif;base64," + base64.b64encode(b"\x00rom").decode()
        self.assertIsNone(canal.midia_do_artefato(jid, "evidence", "rom.gif", estranho))
        self.assertIsNone(canal.midia_do_artefato(jid, "evidence", "x.txt", "texto"))

    # ------------------------------------------------------------ retenção

    def envelhecer(self, sha, dias=120):
        self.db.q("UPDATE canal_anexos SET criado_em = now() - make_interval(days => %s) WHERE sha256 = %s", dias, sha)

    def test_retencao_solta_o_anexo_de_job_fechado_ha_90_dias(self):
        from app import api_jobs, canal_retencao
        velho, aberto, recente = self.job("delivered", 100), self.job("running", 100), self.job("failed", 10)
        so_velho = canal.guardar(GIF, "velho.gif", "jogo")["sha256"]
        canal.postar(velho, "evidence", "evidencia", "evidencia", "velho.gif", [so_velho])
        no_aberto = canal.guardar(GIF + b"a", "aberto.gif", "jogo")["sha256"]
        canal.postar(velho, "evidence", "evidencia", "evidencia", "a", [no_aberto])
        canal.postar(aberto, "evidence", "evidencia", "evidencia", "a", [no_aberto])
        no_recente = canal.guardar(GIF + b"r", "recente.gif", "jogo")["sha256"]
        canal.postar(recente, "evidence", "evidencia", "evidencia", "r", [no_recente])
        fixado = canal.guardar(GIF + b"f", "m6.gif", "jogo", fixado=True)["sha256"]
        canal.postar(velho, "evidence", "evidencia", "evidencia", "f", [fixado])
        tid = self.task(velho)
        from app import api_worker
        api_worker.task_artifact(tid, api_worker.ArtifactInput(name="art.gif", kind="midia",
                                                               content="data:image/gif;base64," + base64.b64encode(GIF + b"z").decode()))
        do_artefato = hashlib.sha256(GIF + b"z").hexdigest()
        for sha in (so_velho, no_aberto, no_recente, fixado, do_artefato):
            self.envelhecer(sha)

        conta = canal_retencao.reter(simular=True)
        self.assertEqual((conta["anexos"], conta["simulado"]), (2, True))
        self.assertIsNone(self.db.one("SELECT expirado_em FROM canal_anexos WHERE sha256 = %s", so_velho)["expirado_em"])

        feito = canal_retencao.reter()
        self.assertEqual(feito["expirados"], 2)
        expirados = {r["sha256"] for r in self.db.q("SELECT sha256 FROM canal_anexos WHERE expirado_em IS NOT NULL")}
        self.assertEqual(expirados, {so_velho, do_artefato})
        self.assertFalse(os.path.exists(canal.caminho(so_velho)))
        self.assertTrue(os.path.exists(canal.caminho(fixado)))
        with self.assertRaises(HTTPException) as e:
            canal.abrir(velho, so_velho)
        self.assertEqual(e.exception.status_code, 410)
        art = self.db.one("SELECT id FROM artifacts WHERE job_id = %s", velho)["id"]
        with self.assertRaises(HTTPException) as e:
            api_jobs.get_artifact(velho, art)
        self.assertEqual(e.exception.status_code, 410)
        # O canal ainda diz o que era o anexo expirado.
        anexo = [a for m in canal.mensagens(velho) for a in m["anexos"] if a["sha256"] == so_velho][0]
        self.assertEqual(anexo["nome"], "velho.gif")
        self.assertIn("expirado_em", anexo)

        # O mesmo arquivo subido de novo volta a valer.
        canal.guardar(GIF, "velho.gif", "jogo")
        self.assertEqual(canal.abrir(velho, so_velho).body, GIF)
        self.assertEqual(canal_retencao.reter()["anexos"], 0)

    def test_retencao_nao_solta_o_anexo_novo_que_ninguem_cita(self):
        from app import canal_retencao
        canal.guardar(GIF, "acabou-de-subir.gif", "outro")
        self.assertEqual(canal_retencao.reter(simular=True)["anexos"], 0)

    def test_subida_da_evidencia_fixa_o_anexo(self):
        import asyncio
        jid = self.job()
        tid = self.task(jid)

        class Pedido:
            async def body(self):
                return GIF

        asyncio.run(canal.subir(tid, Pedido(), nome="m6.gif", origem="jogo"))
        asyncio.run(canal.subir(tid, Pedido(), nome="m6.gif", origem="jogo"))
        self.assertTrue(self.db.one("SELECT fixado FROM canal_anexos")["fixado"])
        self.assertEqual(len(canal.mensagens(jid)), 1)


if __name__ == "__main__":
    unittest.main()
