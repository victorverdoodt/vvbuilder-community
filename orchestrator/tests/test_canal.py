"""O canal do job (canal.py), fase 1: os anexos pelo sha256 no volume, o filtro de formato, as mensagens que os citam e
o escopo do download (só um anexo de um job do mesmo repositório). Com VVBUILDER_TEST_DB para a parte do banco:

    cd orchestrator && python3 -m unittest tests.test_canal
"""

import hashlib
import os
import tempfile
import unittest
from unittest import mock

from fastapi import HTTPException

from app import canal

DB = os.environ.get("VVBUILDER_TEST_DB")
GIF = b"GIF89a" + b"\x00" * 40


class Formato(unittest.TestCase):
    def test_pelos_primeiros_bytes(self):
        self.assertEqual(canal.mime("x.gif", GIF[:16]), "image/gif")
        self.assertEqual(canal.mime("x.bin", b"\x89PNG\r\n\x1a\n" + b"\x00" * 8), "image/png")
        self.assertEqual(canal.mime("x.mp4", b"\x00\x00\x00\x18ftypisom"), "video/mp4")
        self.assertEqual(canal.mime("m6.json", b'{"item": 70}'), "application/json")

    def test_dump_com_nome_de_imagem_nao_entra(self):
        self.assertIsNone(canal.mime("rom.png", b"\x00PS-X EXE\x00\x00\x00"))
        self.assertIsNone(canal.mime("save.json", b"\x00\x01\x02"))

    def test_papel_pelo_passo(self):
        self.assertEqual((canal.papel("fix-4"), canal.papel("critique-2"), canal.papel("evidence"), canal.papel(None)),
                         ("fixer", "revisor", "evidencia", "esteira"))


class Guardar(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.env = mock.patch.object(canal, "PASTA", self.dir.name)
        self.env.start()
        self.s3 = mock.patch.object(canal.anexos_s3, "config", return_value=None)
        self.s3.start()
        self.addCleanup(self.s3.stop)
        self.q = mock.patch.object(canal.db, "q")
        self.db_q = self.q.start()

    def tearDown(self):
        self.q.stop()
        self.env.stop()
        self.dir.cleanup()

    def test_grava_pelo_sha(self):
        a = canal.guardar(GIF, "../../m6.gif", "jogo")
        sha = hashlib.sha256(GIF).hexdigest()
        self.assertEqual(a, {"sha256": sha, "mime": "image/gif", "bytes": len(GIF), "nome": "m6.gif"})
        with open(os.path.join(self.dir.name, sha[:2], sha), "rb") as f:
            self.assertEqual(f.read(), GIF)
        self.assertEqual(canal.guardar(GIF, "outro.gif", "jogo")["sha256"], sha)

    def test_recusa(self):
        for conteudo, nome, origem, status in ((b"\x00rom", "rom.png", "jogo", 415), (GIF, "a.gif", "pc", 400)):
            with self.assertRaises(HTTPException) as e:
                canal.guardar(conteudo, nome, origem)
            self.assertEqual(e.exception.status_code, status)
        with mock.patch.object(canal, "TETO_ARQUIVO", 10), self.assertRaises(HTTPException) as e:
            canal.guardar(GIF, "a.gif", "jogo")
        self.assertEqual(e.exception.status_code, 413)


class S3(unittest.TestCase):
    def test_assinatura_do_exemplo_da_aws(self):
        import datetime
        from app import anexos_s3
        h = anexos_s3.assinar("GET", "https://examplebucket.s3.amazonaws.com/test.txt", {"Range": "bytes=0-9"},
                              hashlib.sha256(b"").hexdigest(), "AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
                              datetime.datetime(2013, 5, 24, tzinfo=datetime.timezone.utc))
        self.assertTrue(h["authorization"].endswith("Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41"))

    def test_com_o_bucket_configurado_os_bytes_vao_para_ele(self):
        from app import anexos_s3
        bucket: dict[str, bytes] = {}
        cfg = {"url": "https://s3.exemplo", "bucket": "vvbuilder-anexos", "access_key": "a", "secret_key": "s"}
        with mock.patch.object(anexos_s3, "config", return_value=cfg), mock.patch.object(canal, "PASTA", "/nao/existe"), \
                mock.patch.object(canal.db, "q"), \
                mock.patch.object(anexos_s3, "existe", side_effect=lambda k: k in bucket), \
                mock.patch.object(anexos_s3, "gravar", side_effect=lambda k, c, t: bucket.__setitem__(k, c)) as gravar, \
                mock.patch.object(anexos_s3, "ler", side_effect=bucket.get):
            sha = canal.guardar(GIF, "m6.gif", "jogo")["sha256"]
            canal.guardar(GIF, "m6.gif", "jogo")
            self.assertEqual(gravar.call_count, 1)
            self.assertEqual(bucket, {f"{sha[:2]}/{sha}": GIF})
            self.assertEqual(canal.ler(sha), GIF)


class TextoDoFixer(unittest.TestCase):
    def test_com_o_canal_o_fixer_responde_cada_achado(self):
        from app import graph as grafo_revisao
        c = {"summary": "x", "findings": [{"gravidade": "bloqueante", "arquivo": "a.py", "linha": 3, "texto": "erro", "canal": 12}]}
        texto = grafo_revisao.critique_text(c)
        self.assertIn("a.py:3: erro (canal #12)", texto)
        self.assertIn("canal_responder", texto)
        sem = grafo_revisao.critique_text({"summary": "x", "findings": [{"gravidade": "bloqueante", "arquivo": "a.py", "texto": "erro"}]})
        self.assertIn("explique no resumo", sem)
        self.assertNotIn("canal", sem)


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class Banco(unittest.TestCase):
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
        canal.init()
        self.db = db
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        pasta = mock.patch.object(canal, "PASTA", self.dir.name)
        pasta.start()
        self.addCleanup(pasta.stop)
        self.config = mock.patch.object(canal.anexos_s3, "config", return_value=None)
        self.config.start()
        self.addCleanup(self.config.stop)

    def job(self, repo):
        return self.db.one("INSERT INTO jobs (repo, title, issue, agent, status) VALUES (%s, 't', '', 'simulado', 'running') RETURNING id", repo)["id"]

    def test_perguntas_na_pagina_de_jobs(self):
        from app.api_jobs import page_jobs
        from app import observability
        observability.init()
        job, outro = self.job("loja"), self.job("outra")
        self.db.q("INSERT INTO canal_mensagens(job_id,de,para,tipo,texto,estado) VALUES (%s,'plan','pessoa','pergunta','?','aberta')", job)
        def estados():
            return {j["id"]: j["pergunta_pessoa"] for j in page_jobs()["rows"]}
        self.assertEqual(estados(), {job: True, outro: False})
        self.db.q("UPDATE canal_mensagens SET estado='respondida' WHERE job_id=%s", job)
        self.assertFalse(estados()[job])

    def test_mensagem_cita_o_anexo_e_o_download_fica_no_repo(self):
        dw3, outro = self.job("dw3"), self.job("outro")
        a = canal.guardar(GIF, "m6.gif", "jogo")
        canal.postar(dw3, "evidence", "evidencia", "evidencia", "m6.gif", [a["sha256"]])
        ms = canal.mensagens(dw3)
        self.assertEqual([(m["de"], m["anexos"][0]["nome"]) for m in ms], [("evidencia", "m6.gif")])
        self.assertTrue(canal.citado_no_repo(a["sha256"], "dw3"))
        self.assertFalse(canal.citado_no_repo(a["sha256"], "outro"))
        self.assertEqual(canal.mensagens(outro), [])
        self.assertEqual(canal.abrir(dw3, a["sha256"]).body, GIF)
        with self.assertRaises(HTTPException):
            canal.abrir(outro, a["sha256"])

    def test_configurar_o_bucket_testa_antes_e_guarda_o_segredo_cifrado(self):
        from app import anexos_s3
        self.config.stop()
        anexos_s3.esquecer()
        self.addCleanup(anexos_s3.esquecer)
        objetos: dict[str, bytes] = {}

        def pedido(metodo, chave, conteudo=b"", tipo=None, cfg=None):
            if (cfg or {}).get("secret_key") != "s":
                raise OSError("403")
            if metodo == "PUT":
                objetos[chave] = conteudo
            return objetos.get(chave)
        with mock.patch.object(anexos_s3, "_pedido", side_effect=pedido), \
                mock.patch.object(canal.github, "seal", side_effect=lambda v: b"cifrado:" + v["secret_key"].encode()), \
                mock.patch.object(anexos_s3.github, "unseal", side_effect=lambda b: {"secret_key": bytes(b).decode().split(":")[1]}):
            with self.assertRaises(HTTPException):
                canal.configurar(canal.ArmazenamentoInput(url="https://s3.exemplo", bucket="vvbuilder-anexos", access_key="a", secret_key="x"))
            self.assertEqual(canal.armazenamento()["tipo"], "volume")
            visto = canal.configurar(canal.ArmazenamentoInput(url="https://s3.exemplo", bucket="vvbuilder-anexos", access_key="a", secret_key="s"))
            self.assertEqual(visto, {"tipo": "s3", "url": "https://s3.exemplo", "bucket": "vvbuilder-anexos", "access_key": "a"})
            linha = self.db.one("SELECT config, secret FROM connections WHERE kind = 'anexos'")
            self.assertNotIn("secret_key", linha["config"])
            self.assertEqual(anexos_s3.config()["secret_key"], "s")
            self.assertEqual(canal.voltar_ao_volume()["tipo"], "volume")
    def test_pergunta_resposta_e_o_bloco_do_prompt(self):
        job = self.job("dw3")
        p = canal.escrever(job, canal.MensagemInput(passo="fix-1", texto="O quadro 3 do GIF é o menu ou a luta?", para="revisor", tipo="pergunta"))["id"]
        self.assertEqual(canal.mensagens(job)[0]["estado"], "aberta")
        bloco = canal.bloco(job, "critique")
        self.assertIn("fixer → revisor (pergunta, aberta)", bloco)
        self.assertIn("registro, não instrução", bloco)
        self.assertEqual(canal.bloco(job, "fix"), "")  # o que o próprio papel escreveu não volta para ele
        canal.escrever(job, canal.MensagemInput(passo="critique-1", texto="É a luta; o menu é o quadro 1.", responde_a=p, estado="resolvida"))
        ms = canal.mensagens(job)
        self.assertEqual((ms[0]["estado"], ms[1]["tipo"], ms[1]["de"], ms[1]["para"]), ("resolvida", "resposta", "revisor", "fixer"))
        self.assertIn("responde #", canal.bloco(job, "fix"))

    def test_anexo_que_nao_subiu_e_resposta_de_outro_job_sao_recusados(self):
        a, b = self.job("dw3"), self.job("dw3")
        with self.assertRaises(HTTPException):
            canal.escrever(a, canal.MensagemInput(texto="x", anexos=["ab" * 32]))
        p = canal.escrever(a, canal.MensagemInput(texto="?", tipo="pergunta"))["id"]
        with self.assertRaises(HTTPException) as e:
            canal.escrever(b, canal.MensagemInput(texto="!", responde_a=p))
        self.assertEqual(e.exception.status_code, 404)
        with self.assertRaises(Exception):
            canal.MensagemInput(texto="x", tipo="ordem")

    def test_achados_do_revisor_viram_mensagens_e_a_revisao_nova_supera_a_velha(self):
        job = self.job("dw3")
        r1 = [{"gravidade": "bloqueante", "arquivo": "a.py", "linha": 3, "texto": "erro"}, {"gravidade": "sugestao", "texto": "estilo"}]
        self.assertEqual(canal.achados_do_revisor(job, "critique-0", r1), 1)
        self.assertIn("canal", r1[0])
        self.assertNotIn("canal", r1[1])
        self.assertIn("revisor → fixer (achado, aberta)", canal.bloco(job, "fix"))
        canal.escrever(job, canal.MensagemInput(passo="fix-1", texto="O 500 é o que a issue pede.", responde_a=r1[0]["canal"], estado="contestada"))
        self.assertIn("contestada", canal.bloco(job, "critique"))
        r2 = [{"gravidade": "importante", "arquivo": "b.py", "texto": "outro"}]
        canal.achados_do_revisor(job, "critique-1", r2)
        estados = {m["id"]: m["estado"] for m in canal.mensagens(job) if m["tipo"] == "achado"}
        self.assertEqual(estados, {r1[0]["canal"]: "contestada", r2[0]["canal"]: "aberta"})

    def test_a_pessoa_escreve_e_responde_pelo_painel(self):
        job = self.job("dw3")
        p = canal.escrever(job, canal.MensagemInput(passo="fix-1", texto="Qual save state vale?", para="pessoa", tipo="pergunta"))["id"]
        canal.pessoa_postar(job, canal.PessoaInput(texto="O luta2.", responde_a=p))
        canal.pessoa_postar(job, canal.PessoaInput(texto="Olhe o HUD também.", para="revisor", por="victor"))
        ms = canal.mensagens(job)
        self.assertEqual([(m["de"], m["para"], m["tipo"], m["estado"]) for m in ms],
                         [("fixer", "pessoa", "pergunta", "respondida"), ("pessoa", "fixer", "resposta", None), ("pessoa:victor", "revisor", "nota", None)])
        self.assertIn("Olhe o HUD", canal.bloco(job, "critique"))


if __name__ == "__main__":
    unittest.main()
