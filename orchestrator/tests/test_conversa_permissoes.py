"""Aprovar cada ferramenta na conversa (conversa_permissoes.py): o pedido do worker espera a pessoa, que aprova, nega ou
aprova sempre; o fim do turno recusa o que ficou aberto; a conversa sem a opção não pergunta. Com VVBUILDER_TEST_DB:

    cd orchestrator && python3 -m unittest tests.test_conversa_permissoes
"""

import os
import threading
import time
import unittest
from unittest import mock

from fastapi import HTTPException

from app import conversa_painel as cp
from app import conversa_permissoes as perm

DB = os.environ.get("VVBUILDER_TEST_DB")


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class Permissoes(unittest.TestCase):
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
        from app import canal, esteira, leases, webhook_espera
        esteira.init()
        cp.init()
        canal.init()
        perm.init()
        webhook_espera.init()
        db.script(leases.SCHEMA)
        db.q("INSERT INTO repos (name) VALUES ('demo')")
        self.db = db
        self.spawn = mock.patch.object(cp.replicas, "spawn", side_effect=lambda job_id, fn, *a, name="": fn(*a) or True)
        self.spawn.start()
        self.addCleanup(self.spawn.stop)
        self.pedidos = []

    def conversa(self, aprovar=True):
        def dispatch(job, key, step, extra, timeout_s=0):
            self.pedidos.append(extra)
            return {"resposta": "ok", "session": "s"}
        with mock.patch("app.graph.dispatch", side_effect=dispatch):
            return cp.criar(cp.ConversaInput(repo="demo", agente="claude", mensagem="rode os testes", aprovar_ferramentas=aprovar))["id"]

    def test_o_turno_leva_a_opcao_e_o_prompt_avisa(self):
        job_id = self.conversa()
        self.assertTrue(self.pedidos[0]["aprovar_ferramentas"])
        self.assertIn("esperam a pessoa aprovar", self.pedidos[0]["prompt"])
        self.assertTrue(cp.get_conversa(job_id)["aprovar_ferramentas"])
        sem = self.conversa(aprovar=False)
        self.assertNotIn("aprovar_ferramentas", self.pedidos[1])
        # Sem a opção, o pedido que chegar passa direto.
        self.assertEqual(perm.pedir(sem, perm.PermissaoInput(ferramenta="Bash", entrada="ls"))["estado"], "aprovada")

    def test_a_pessoa_aprova_e_o_worker_que_espera_recebe(self):
        job_id = self.conversa()
        p = perm.pedir(job_id, perm.PermissaoInput(ferramenta="Bash", entrada="npm test", passo="turno-2"))
        self.assertEqual(p["estado"], "aberta")
        aberta = cp.get_conversa(job_id)["permissoes"]
        self.assertEqual([(a["ferramenta"], a["entrada"]) for a in aberta], [("Bash", "npm test")])
        threading.Timer(0.3, lambda: perm.decidir(job_id, p["id"], perm.DecisaoInput(aprovar=True))).start()
        t0 = time.monotonic()
        self.assertEqual(perm.esperar(job_id, p["id"], 5)["estado"], "aprovada")
        self.assertLess(time.monotonic() - t0, 4)
        self.assertEqual(cp.get_conversa(job_id)["permissoes"], [])
        with self.assertRaises(HTTPException) as e:
            perm.decidir(job_id, p["id"], perm.DecisaoInput(aprovar=False))
        self.assertEqual(e.exception.status_code, 409)

    def test_negar_traz_o_motivo_e_sempre_vale_para_a_conversa(self):
        job_id = self.conversa()
        p = perm.pedir(job_id, perm.PermissaoInput(ferramenta="Bash", entrada="rm -rf /"))
        perm.decidir(job_id, p["id"], perm.DecisaoInput(aprovar=False, motivo="não apague nada"))
        self.assertEqual(perm.esperar(job_id, p["id"], 0), {"id": p["id"], "estado": "negada", "motivo": "não apague nada"})
        p = perm.pedir(job_id, perm.PermissaoInput(ferramenta="Edit", entrada="a.py"))
        perm.decidir(job_id, p["id"], perm.DecisaoInput(aprovar=True, sempre=True))
        self.assertEqual(perm.pedir(job_id, perm.PermissaoInput(ferramenta="Edit", entrada="b.py"))["estado"], "aprovada")
        self.assertEqual(perm.pedir(job_id, perm.PermissaoInput(ferramenta="Bash", entrada="ls"))["estado"], "aberta")

    def test_o_fim_do_turno_recusa_o_que_ficou_aberto(self):
        job_id = self.conversa()
        p = perm.pedir(job_id, perm.PermissaoInput(ferramenta="Write", entrada="x"))
        with mock.patch("app.graph.dispatch", return_value={"resposta": "pronto", "session": "s"}):
            cp.enviar(job_id, cp.MensagemInput(texto="e agora?"))
        self.assertEqual(perm.esperar(job_id, p["id"], 0)["estado"], "expirada")

    def test_prazo_vencido_expira(self):
        job_id = self.conversa()
        p = perm.pedir(job_id, perm.PermissaoInput(ferramenta="Bash", entrada="x"))
        self.db.q("UPDATE conversa_permissoes SET criada = now() - interval '2 hours' WHERE id = %s", p["id"])
        self.assertEqual(perm.esperar(job_id, p["id"], 1)["estado"], "expirada")

    def test_liberar_tudo_aprova_o_aberto_e_a_conversa_para_de_perguntar(self):
        job_id = self.conversa()
        p = perm.pedir(job_id, perm.PermissaoInput(ferramenta="Write", entrada="NOTAS.md"))
        self.assertEqual(perm.liberar(job_id, perm.LiberarInput(por="vvpost")), {"liberada": True, "aprovadas": 1})
        self.assertEqual(perm.esperar(job_id, p["id"], 0), {"id": p["id"], "estado": "aprovada", "motivo": "liberado tudo"})
        # O turno em curso segue com o gancho, mas cada pedido novo volta aprovado na hora.
        self.assertEqual(perm.pedir(job_id, perm.PermissaoInput(ferramenta="Bash", entrada="rm x")), {"id": None, "estado": "aprovada"})
        conversa = cp.get_conversa(job_id)
        self.assertFalse(conversa["aprovar_ferramentas"])
        self.assertEqual(conversa["permissoes"], [])
        # O turno seguinte nem liga a pergunta, e liberar de novo não faz nada.
        with mock.patch("app.graph.dispatch", side_effect=lambda job, key, step, extra, timeout_s=0: self.pedidos.append(extra) or {"resposta": "ok", "session": "s"}):
            cp.enviar(job_id, cp.MensagemInput(texto="e agora?"))
        self.assertNotIn("aprovar_ferramentas", self.pedidos[-1])
        self.assertNotIn("esperam a pessoa aprovar", self.pedidos[-1]["prompt"])
        self.assertEqual(perm.liberar(job_id, perm.LiberarInput()), {"liberada": True, "aprovadas": 0})
        with self.assertRaises(HTTPException) as e:
            perm.liberar(999, perm.LiberarInput())
        self.assertEqual(e.exception.status_code, 404)

    def test_conversa_que_nao_existe(self):
        with self.assertRaises(HTTPException) as e:
            perm.pedir(999, perm.PermissaoInput(ferramenta="Bash"))
        self.assertEqual(e.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()
