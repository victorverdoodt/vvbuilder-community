"""Recursos do item (recursos.py): a memória que o item do backlog declara vai no ticket do job e o despacho manda o
passo só para a máquina que comporta (comporta_mb do heartbeat), com volta a qualquer uma quando nenhuma viva comporta.
A parte do despacho roda contra Postgres (VVBUILDER_TEST_DB):

    cd orchestrator && python3 -m unittest discover tests
"""

import contextlib
import json
import os
import unittest
from unittest import mock

DB = os.environ.get("VVBUILDER_TEST_DB")
if DB:
    os.environ["DATABASE_URL"] = DB

from app import largada  # noqa: F401
from app import api_worker, clients, db, projetos, recursos  # noqa: E402


class Paralelo(unittest.TestCase):
    def test_teto_do_paralelo_vem_da_variavel(self):
        import importlib
        from pydantic import ValidationError
        from app import projetos, projetos_api

        def recarregar():
            # O AjusteInput mora no projetos_api e lê o teto do projetos ao nascer: os dois de novo, e o projetos
            # mais uma vez para pegar a classe nova.
            importlib.reload(projetos)
            importlib.reload(projetos_api)
            importlib.reload(projetos)
        try:
            self.assertEqual(projetos.PARALELO_MAX, 4)
            with self.assertRaises(ValidationError):
                projetos.AjusteInput(paralelo=5)
            with mock.patch.dict(os.environ, {"VVBUILDER_PROJETO_PARALELO_MAX": "8"}):
                recarregar()
                self.assertEqual(projetos.AjusteInput(paralelo=8).paralelo, 8)
                with self.assertRaises(ValidationError):
                    projetos.AjusteInput(paralelo=9)
        finally:
            recarregar()


class Memoria(unittest.TestCase):
    def test_formatos(self):
        self.assertEqual(recursos.mb_de("8g"), 8192)
        self.assertEqual(recursos.mb_de("1.5G"), 1536)
        self.assertEqual(recursos.mb_de("512m"), 512)
        self.assertEqual(recursos.mb_de(2048), 2048)
        for ruim in ("muito", "", "0g", True, "-1g", "9999g"):
            self.assertIsNone(recursos.mb_de(ruim), ruim)

    def test_item(self):
        self.assertEqual(recursos.do_item({"recursos": {"memoria": "8g"}}), 8192)
        self.assertEqual(recursos.do_item({"pesado": True}), recursos.mb_de(recursos.PESADO))
        self.assertIsNone(recursos.do_item({"pesado": "sim"}))
        self.assertIsNone(recursos.do_item({}))
        with self.assertRaisesRegex(ValueError, "memoria inválida"):
            recursos.do_item({"recursos": {"memoria": "muito"}})

    def test_backlog_leva_a_arquitetura(self):
        texto = json.dumps({"itens": [{"id": "1", "titulo": "t", "descricao": "d", "criterio": "c", "arquitetura": "fixa"},
                                      {"id": "2", "titulo": "t", "descricao": "d", "criterio": "c"}]})
        itens = projetos.ler_backlog(texto, 30)
        self.assertEqual((itens[0]["arquitetura"], "arquitetura" in itens[1]), ("fixa", False))
        ruim = json.dumps({"itens": [{"id": "1", "titulo": "t", "descricao": "d", "criterio": "c", "arquitetura": "x86"}]})
        with self.assertRaisesRegex(projetos.BacklogInvalido, "fixa"):
            projetos.ler_backlog(ruim, 30)

    def test_backlog_leva_a_memoria(self):
        texto = json.dumps({"itens": [{"id": "1", "titulo": "t", "descricao": "d", "criterio": "c", "recursos": {"memoria": "8g"}},
                                      {"id": "2", "titulo": "t", "descricao": "d", "criterio": "c"}]})
        itens = projetos.ler_backlog(texto, 30)
        self.assertEqual(itens[0]["memoria_mb"], 8192)
        self.assertNotIn("memoria_mb", itens[1])
        ruim = json.dumps({"itens": [{"id": "1", "titulo": "t", "descricao": "d", "criterio": "c", "recursos": {"memoria": "x"}}]})
        with self.assertRaisesRegex(projetos.BacklogInvalido, "item 1"):
            projetos.ler_backlog(ruim, 30)


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class Despacho(unittest.TestCase):
    def setUp(self):
        # A largada escalonada (largada.py) segura passos iguais de propósito; aqui a fila é a de antes.
        p = mock.patch.object(largada, "LARGADA_S", 0)
        p.start()
        self.addCleanup(p.stop)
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
        esteira.init()  # repos.esteira: a regra de worker do repositório (recursos.sql_worker_do_repo)
        from app import leases
        db.script(leases.SCHEMA)
        db.q("INSERT INTO repos (name, kind) VALUES ('d/r', 'github')")
        self.patches = [mock.patch.object(api_worker, "repo_for_worker", return_value={"name": "d/r", "kind": "github"}),
                        mock.patch.object(clients, "for_worker", return_value=None)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def worker(self, nome, comporta, vivo=True, arch=None):
        db.q("INSERT INTO workers (name, last_seen, info) VALUES (%s, now() - make_interval(secs => %s), %s)",
             nome, 0 if vivo else 3600, db.j({"comporta_mb": comporta, **({"arch": arch} if arch else {})}))

    def job(self, memoria=None, item=None, step="code", arq=None):
        ticket = {"kind": "projeto", **({"projeto": 9, "item": item} if item else {}), **({"memoria_mb": memoria} if memoria else {}),
                  **({"arquitetura_item": arq} if arq else {})}
        j = db.one("INSERT INTO jobs (title, issue, repo, agent, ticket) VALUES ('t', 'i', 'd/r', 'simulado', %s) RETURNING id", db.j(ticket))
        db.q("INSERT INTO tasks (job_id, key, step, payload) VALUES (%s, %s, %s, %s)", j["id"], step, step,
             db.j({"step": step, "job": {"id": j["id"], "repo": "d/r"}}))
        return j["id"]

    def claim(self, nome):
        r = api_worker.claim(api_worker.Claim(name=nome, requeue=False), None)
        return r if isinstance(r, dict) else None

    def test_item_leve_prefere_o_operador(self):
        self.worker("operador", 6900)
        self.worker("pc-casa-2", 13500)
        with mock.patch.object(recursos, "LEVES_PREFEREM", ["operador"]):
            leve = self.job(item="40")
            pesado = self.job(8192, item="41")
            # O PC pega o pesado e deixa o leve para o operador.
            self.assertEqual(self.claim("pc-casa-2")["job"]["id"], pesado)
            self.assertIsNone(self.claim("pc-casa-2"))
            self.assertEqual(self.claim("operador")["job"]["id"], leve)
            # O leve que esperou LEVES_ESPERA_S na fila vai para quem tem vaga.
            velho = self.job(item="42")
            db.q("UPDATE tasks SET created_at = now() - interval '5 minutes' WHERE job_id = %s", velho)
            self.assertEqual(self.claim("pc-casa-2")["job"]["id"], velho)
            # Com o operador fora, o PC pega logo.
            db.q("UPDATE workers SET last_seen = now() - interval '1 hour' WHERE name = 'operador'")
            outro = self.job(item="43")
            self.assertEqual(self.claim("pc-casa-2")["job"]["id"], outro)
        # Sem a variável, como antes.
        self.assertEqual(recursos.sql_preferencia("j", "t", preferem=[]), "TRUE")

    def test_item_pesado_so_na_maquina_que_comporta(self):
        self.worker("operador", 6900)
        self.worker("pc-casa-2", 13500)
        jid = self.job(8192)
        self.assertIsNone(self.claim("operador"))
        t = self.claim("pc-casa-2")
        self.assertEqual((t["job"]["id"], t["memoria_mb"]), (jid, 8192))

    def test_critique_do_item_pesado_nao_pede_a_memoria(self):
        # Regressão do DW3 (job 308): a critique esperou ~25 min pela reserva de 8 GB de outro item pesado.
        self.worker("operador", 6900)
        self.worker("pc-casa-2", 13500)
        jid = self.job(8192, step="critique")
        db.q("UPDATE jobs SET worker = 'pc-casa-2' WHERE id = %s", jid)  # a critique vem depois do code, no PC
        t = self.claim("pc-casa-2")
        self.assertEqual(t["job"]["id"], jid)
        self.assertNotIn("memoria_mb", t)
        # Num job que caiu no operador (nenhuma máquina comportava), a critique fica nele, sem pedir migração.
        jid2 = self.job(8192, step="critique")
        db.q("UPDATE jobs SET worker = 'operador' WHERE id = %s", jid2)
        self.assertIsNone(self.claim("pc-casa-2"))
        self.assertEqual(self.claim("operador")["job"]["id"], jid2)

    def test_plan_do_item_pesado_ainda_escolhe_a_maquina_que_comporta(self):
        # Regressão do DW3 (job 311): o plan no operador prendia o job (e a arquitetura) numa máquina que não comporta o code.
        self.worker("operador", 7007, arch="arm64")
        self.worker("pc-casa-2", 12476, arch="x86_64")
        jid = self.job(8192, item="24", step="plan")
        self.assertIsNone(self.claim("operador"))
        t = self.claim("pc-casa-2")
        self.assertEqual(t["job"]["id"], jid)
        self.assertNotIn("memoria_mb", t)  # o plan fica com a memória comum
        # O plan não fixa a arquitetura: só um passo que roda o código do item.
        self.assertIsNone(db.one("SELECT ticket->>'arquitetura' AS a FROM jobs WHERE id = %s", jid)["a"])

    def test_job_preso_no_operador_destrava(self):
        # O estado do 311: plan feito no operador, item fixado em arm64, code na fila.
        self.worker("operador", 7007, arch="arm64")
        self.worker("pc-casa-2", 12476, arch="x86_64")
        jid = self.job(8192, item="24")
        db.q("UPDATE jobs SET worker = 'operador', ticket = ticket || '{\"arquitetura\": \"arm64\"}' WHERE id = %s", jid)
        self.assertIsNone(self.claim("operador"))  # não comporta, e o PC comporta
        t = self.claim("pc-casa-2")  # nenhum arm64 vivo comporta 8192: o pin não segura; o job migra
        self.assertEqual((t["job"]["id"], t["memoria_mb"]), (jid, 8192))
        self.assertEqual(db.one("SELECT worker FROM jobs WHERE id = %s", jid)["worker"], "pc-casa-2")
        self.assertTrue(any("sem memória para o item" in e for e in self.eventos(jid)))

    def test_envio_a_play_so_em_worker_x86(self):
        # O aapt2 do AAB só existe para x86_64: o app_play não pode cair no operador arm64 (job 662).
        self.worker("operador", 6900, arch="arm64")
        self.worker("pc-casa-2", 13500, arch="x86_64")
        self.worker("sem-arch", 13500)
        jid = self.job(step="app_play")
        db.q("UPDATE tasks SET payload = payload || %s WHERE job_id = %s", db.j({"app_play": {"cliente": "c"}}), jid)
        from extensao import VVCLOUD
        with mock.patch("app.app_play.login_do_cofre", return_value={}) if VVCLOUD else contextlib.nullcontext():
            self.assertIsNone(self.claim("operador"))
            self.assertIsNone(self.claim("sem-arch"))
            t = self.claim("pc-casa-2")
        self.assertEqual(t["job"]["id"], jid)

    def test_regra_de_worker_do_repositorio(self):
        # DW3, 25/11: a ROM fica só no PC; com regras.workers, o operador não pega passo do repositório, nem com o PC fora.
        self.worker("operador", 6900, arch="arm64")
        self.worker("pc-casa-2", 13500, arch="x86_64", vivo=False)
        db.q("UPDATE repos SET esteira = %s WHERE name = 'd/r'", db.j({"regras": {"workers": ["pc-casa-2"]}}))
        jid = self.job(step="plan")
        self.assertIsNone(self.claim("operador"))
        self.assertEqual(self.claim("pc-casa-2")["job"]["id"], jid)

    def test_sem_regra_de_worker_qualquer_um_pega(self):
        self.worker("operador", 6900, arch="arm64")
        db.q("UPDATE repos SET esteira = %s WHERE name = 'd/r'", db.j({"regras": {"mecanismos": {"canal": True}}}))
        jid = self.job(step="plan")
        self.assertEqual(self.claim("operador")["job"]["id"], jid)

    def test_outros_passos_seguem_em_qualquer_arquitetura(self):
        self.worker("operador", 6900, arch="arm64")
        jid = self.job(step="code")
        self.assertEqual(self.claim("operador")["job"]["id"], jid)

    def test_item_comum_vai_para_qualquer_uma(self):
        self.worker("operador", 6900)
        self.job()
        t = self.claim("operador")
        self.assertNotIn("memoria_mb", t)

    def test_sem_maquina_viva_que_comporta_qualquer_uma_pega_com_aviso(self):
        self.worker("operador", 6900)
        self.worker("pc-casa-2", 13500, vivo=False)
        jid = self.job(8192)
        t = self.claim("operador")
        self.assertEqual(t["memoria_mb"], 8192)
        ev = db.q("SELECT text FROM job_events WHERE job_id = %s AND kind = 'info'", jid)
        self.assertTrue(any("nenhuma máquina viva comporta" in e["text"] for e in ev), ev)


    def eventos(self, jid):
        return [e["text"] for e in db.q("SELECT text FROM job_events WHERE job_id = %s ORDER BY id", jid)]

    def test_jobs_do_item_ficam_na_arquitetura_em_que_ele_comecou(self):
        # Regressão do DW3 (job 306): a evidência do item 6 foi gravada no operador ARM e a resolução de conflito caiu no
        # PC x86, onde o teste do sha do binário do emulador falhou.
        self.worker("operador", 6900, arch="arm64")
        self.worker("pc-casa-2", 13500, arch="x86_64")
        primeiro = self.job(item="6", arq="fixa")
        self.assertEqual(self.claim("operador")["job"]["id"], primeiro)
        self.assertEqual(db.one("SELECT ticket->>'arquitetura' AS a FROM jobs WHERE id = %s", primeiro)["a"], "arm64")
        self.assertTrue(any("o item fica em arm64" in t for t in self.eventos(primeiro)))
        conflito = self.job(item="6", arq="fixa")
        self.assertIsNone(self.claim("pc-casa-2"))
        self.assertEqual(self.claim("operador")["job"]["id"], conflito)
        outro_item = self.job(item="7")
        self.assertEqual(self.claim("pc-casa-2")["job"]["id"], outro_item)

    def test_item_espera_a_maquina_da_arquitetura(self):
        # Regressão do DW3 (job 313): com o PC fora, o fix-1 do item x86 migrou para o operador arm64 e gastou os 80
        # turnos refazendo a recomp que estava no cache do PC.
        self.worker("operador", 6900, arch="arm64")
        self.worker("pc-casa-2", 13500, arch="x86_64")
        jid = self.job(item="6", arq="fixa", step="fix")
        db.q("UPDATE jobs SET worker = 'pc-casa-2', ticket = ticket || '{\"arquitetura\": \"x86_64\"}' WHERE id = %s", jid)
        db.q("UPDATE workers SET last_seen = now() - interval '2 hours' WHERE name = 'pc-casa-2'")  # o PC caiu
        self.assertIsNone(self.claim("operador"))
        db.q("UPDATE workers SET last_seen = now() WHERE name = 'pc-casa-2'")
        self.assertEqual(self.claim("pc-casa-2")["job"]["id"], jid)

    def test_sem_sinal_da_arquitetura_no_prazo_outro_pega_com_aviso(self):
        self.worker("operador", 6900, arch="arm64")
        self.worker("pc-casa-2", 13500, arch="x86_64")
        db.q("UPDATE workers SET last_seen = now() - make_interval(hours => %s) WHERE name = 'operador'", int(recursos.ESPERA_H) + 1)
        db.q("INSERT INTO jobs (title, issue, repo, agent, ticket) VALUES ('t', 'i', 'd/r', 'simulado', %s)",
             db.j({"kind": "projeto", "projeto": 9, "item": "6", "arquitetura": "arm64", "arquitetura_item": "fixa"}))
        jid = self.job(item="6", arq="fixa")
        self.assertEqual(self.claim("pc-casa-2")["job"]["id"], jid)
        self.assertTrue(any("nenhum worker dessa arquitetura" in t for t in self.eventos(jid)))

    def test_job_que_caiu_em_outra_arquitetura_volta_para_a_dele(self):
        # O 313 depois da volta: o job ficou no operador (arm64) com o item em x86; o PC voltou e o pega de volta.
        self.worker("operador", 6900, arch="arm64")
        self.worker("pc-casa-2", 13500, arch="x86_64")
        jid = self.job(item="6", arq="fixa", step="fix")
        db.q("UPDATE jobs SET worker = 'operador', ticket = ticket || '{\"arquitetura\": \"x86_64\"}' WHERE id = %s", jid)
        self.assertIsNone(self.claim("operador"))
        self.assertEqual(self.claim("pc-casa-2")["job"]["id"], jid)
        self.assertEqual(db.one("SELECT worker FROM jobs WHERE id = %s", jid)["worker"], "pc-casa-2")


    def test_item_leve_nao_fica_preso(self):
        # Regressão do DW3: os itens 19, 31 e 16 (só servidor) ficaram fixados no operador arm64, de uma vaga, com o PC
        # x86 ocioso. Item leve vai para qualquer worker; "fixa" prende, "qualquer" solta mesmo o pesado.
        self.worker("operador", 6900, arch="arm64")
        self.worker("pc-casa-2", 13500, arch="x86_64")
        leve = self.job(item="19")
        self.assertEqual(self.claim("operador")["job"]["id"], leve)
        self.assertIsNone(db.one("SELECT ticket->>'arquitetura' AS a FROM jobs WHERE id = %s", leve)["a"])
        outro = self.job(item="19")
        self.assertEqual(self.claim("pc-casa-2")["job"]["id"], outro)
        # O job leve já marcado antes desta regra também se solta.
        db.q("UPDATE jobs SET ticket = ticket || '{\"arquitetura\": \"arm64\"}' WHERE id = %s", leve)
        terceiro = self.job(item="19")
        self.assertEqual(self.claim("pc-casa-2")["job"]["id"], terceiro)
        pesado_livre = self.job(4096, item="20", arq="qualquer")
        self.assertEqual(self.claim("pc-casa-2")["job"]["id"], pesado_livre)
        self.assertIsNone(db.one("SELECT ticket->>'arquitetura' AS a FROM jobs WHERE id = %s", pesado_livre)["a"])


if __name__ == "__main__":
    unittest.main()
