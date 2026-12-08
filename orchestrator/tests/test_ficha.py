"""A ficha do item que entrou (esteira nova documentar, seção 3.6 do artigo do DW3: 29 mensagens do dono sobre o paper e a
mídia, "alguma imagem nova?", a imagem quebrada no upload). Sem banco, a conferência da mídia e o texto; com
VVBUILDER_TEST_DB, a ficha gravada no item que entra e o aviso do vigia com ela:

    cd orchestrator && python3 -m unittest tests.test_ficha
"""

import base64
import os
import struct
import unittest
from unittest import mock

from app import ficha

DB = os.environ.get("VVBUILDER_TEST_DB")


def png(w, h):
    return "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + struct.pack(">II", w, h) + b"\x08\x02").decode()


def gif(w, h, quadros):
    return "data:image/gif;base64," + base64.b64encode(b"GIF89a" + struct.pack("<HH", w, h) + b"\x00" * 3 + b"\x21\xf9\x04" * quadros).decode()


class Midia(unittest.TestCase):
    def test_png_e_gif_abrem_com_tamanho(self):
        self.assertEqual({k: v for k, v in ficha.conferir_midia("q.png", "screenshot", png(320, 240)).items() if k != "bytes"},
                         {"nome": "q.png", "tipo": "image/png", "ok": True, "largura": 320, "altura": 240})
        g = ficha.conferir_midia("m7.gif", "midia", gif(256, 224, 12))
        self.assertTrue(g["ok"])
        self.assertEqual(g["quadros"], 12)

    def test_quebradas(self):
        self.assertIn("pequena", ficha.conferir_midia("q.png", "screenshot", png(1, 1))["motivo"])
        self.assertIn("base64", ficha.conferir_midia("q.png", "screenshot", "data:image/png;base64,@@@")["motivo"])
        self.assertIn("assinatura", ficha.conferir_midia("q.gif", "midia", "data:image/gif;base64," + base64.b64encode(b"nada").decode())["motivo"])
        self.assertIn("data URL", ficha.conferir_midia("q.png", "screenshot", "texto")["motivo"])

    def test_achado(self):
        self.assertEqual(ficha.achado({"critique": {"summary": "O m7 chega ao fim. Falta o som."}}), "O m7 chega ao fim.")
        self.assertEqual(ficha.achado({"plan": "Confirmação: o duelo roda no jogo\n\nx"}), "o duelo roda no jogo")
        self.assertEqual(ficha.achado({}), "")

    def test_texto(self):
        d = {"item": "62", "titulo": "m7", "minutos": 42.0, "custo_usd": 3.1, "tentativas": 2, "rodadas_fix": 1, "modelos": ["m"],
             "pr": "https://github.com/d/r/pull/9", "achado": "Chega ao fim.", "avisos": ["q.png: pequena"],
             "midia": [{"nome": "m7.gif", "ok": True, "url": "/api/jobs/1/artifacts/2", "largura": 256, "altura": 224, "quadros": 12},
                       {"nome": "q.png", "ok": False, "url": "/api/jobs/1/artifacts/3"}]}
        t = ficha.texto(d)
        self.assertIn("42.0 min, US$ 3.10, 2 tentativa(s), 1 rodada(s)", t)
        self.assertIn("![m7.gif](/api/jobs/1/artifacts/2) (256x224, 12 quadros)", t)
        self.assertNotIn("q.png](", t)
        self.assertIn("Conferir: q.png: pequena.", t)


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class NoBanco(unittest.TestCase):
    def setUp(self):
        from app import db, observability, projetos, status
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
        db.script(projetos.SCHEMA)
        db.script(observability.SCHEMA)
        db.script(status.SCHEMA)
        ficha.init()
        self.db, self.projetos, self.status = db, projetos, status
        self.job = db.one("""INSERT INTO jobs (title, issue, repo, agent, status, ticket, result) VALUES ('t', 'i', 'd/r', 'opencode',
                             'done', %s, %s) RETURNING id""", db.j({"kind": "projeto", "projeto": 1, "item": "62"}),
                          db.j({"critique": {"summary": "O m7 chega ao fim."}, "delivery": {"pr_url": "https://github.com/d/r/pull/9"}}))["id"]
        db.q("INSERT INTO agent_runs (job_id, step, agent, model, cost_usd) VALUES (%s, 'code', 'opencode', 'mx', 2.5)", self.job)
        db.q("INSERT INTO tasks (job_id, key, step, payload, status) VALUES (%s, 'fix-1', 'fix', '{}', 'done')", self.job)
        db.q("INSERT INTO artifacts (job_id, name, kind, content) VALUES (%s, 'm7.gif', 'midia', %s)", self.job, gif(256, 224, 3))
        self.item = {"id": "62", "titulo": "m7", "status": "feito", "marco": True, "job_id": self.job, "tentativas": []}
        self.pid = db.one("""INSERT INTO projetos (repo, objetivo, agent, teto_usd, itens, status, esteira_nova)
                             VALUES ('d/r', 'o', 'opencode', 10, %s, 'executando', %s) RETURNING id""",
                          db.j([self.item]), db.j(["vigia", "documentar"]))["id"]
        self.p = db.one("SELECT * FROM projetos WHERE id = %s", self.pid)

    def test_a_ficha_do_item_que_entra(self):
        self.projetos.documentar(self.p, self.item)
        f = ficha.da(self.pid, "62")
        d = f["dados"]
        self.assertEqual((d["custo_usd"], d["rodadas_fix"], d["modelos"], d["achado"]), (2.5, 1, ["mx"], "O m7 chega ao fim."))
        self.assertEqual(d["avisos"], [])
        self.assertIn(f"/api/jobs/{self.job}/artifacts/", f["texto"])
        self.assertEqual(len(ficha.fichas(self.pid)), 1)

    def test_marco_sem_midia_pede_conferencia(self):
        self.db.q("DELETE FROM artifacts")
        self.projetos.documentar(self.p, self.item)
        self.assertIn("sem quadro", ficha.da(self.pid, "62")["dados"]["avisos"][0])

    def test_desligado_nao_grava(self):
        self.db.q("UPDATE projetos SET esteira_nova = '[\"vigia\"]' WHERE id = %s", self.pid)
        self.projetos.documentar(self.p, self.item)
        self.assertIsNone(ficha.da(self.pid, "62"))

    def test_o_aviso_de_item_feito_leva_a_ficha(self):
        self.projetos.documentar(self.p, self.item)
        with mock.patch.object(self.status, "enviar"):
            self.status.vigiar()
        feito = next(a for a in self.status.get_avisos(self.pid) if a["tipo"] == "feito")
        self.assertIn("Achado: O m7 chega ao fim.", feito["texto"])


if __name__ == "__main__":
    unittest.main()
