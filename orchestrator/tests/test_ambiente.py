"""A falha de gate do ambiente do worker (ambiente.py): o caso do job 429 do DW3, em que os testes de GPU falham só na VM.
A classificação é pura nas marcas; o histórico, a lacuna e o claim, contra Postgres (VVBUILDER_TEST_DB).

    cd orchestrator && python3 -m unittest tests.test_ambiente
"""

import os
import unittest
from unittest import mock

DB = os.environ.get("VVBUILDER_TEST_DB")
if DB:
    os.environ["DATABASE_URL"] = DB

from app import extensoes, agent_keys, ambiente, api_worker, clients, db, graph  # noqa: E402

GPU = ("== m2 (saiu com 0)\nok\n== resto-recomp-gpu (saiu com 1)\nFAIL test_gpu_modos\nevidência versionada (available) e a "
       "coleta (nao_alcancado) divergiram\n")


def gates(grupos: dict[str, bool], saida: str = GPU, outros: dict | None = None) -> dict:
    return {"ok": all(grupos.values()) and not outros, "gates": {
        "build": {"ok": True}, "tests": {"ok": all(grupos.values()), "output": saida, "grupos": {n: {"ok": ok} for n, ok in grupos.items()}},
        **(outros or {})}}


class Puro(unittest.TestCase):
    def test_grupos_que_falharam(self):
        self.assertEqual(list(ambiente.grupos_que_falharam(gates({"m2": True, "resto-recomp-gpu": False}))), ["resto-recomp-gpu"])
        self.assertIn("nao_alcancado", ambiente.grupos_que_falharam(gates({"m2": True, "resto-recomp-gpu": False}))["resto-recomp-gpu"])
        # Outro gate falhou (o lint): o Fixer decide.
        self.assertIsNone(ambiente.grupos_que_falharam(gates({"resto-recomp-gpu": False}, outros={"lint": {"ok": False}})))
        self.assertIsNone(ambiente.grupos_que_falharam({"ok": False, "gates": {"tests": {"ok": False, "output": "x"}}}))

    def test_saida_cortada_usa_o_indice_e_a_cauda_do_grupo(self):
        # job 469: a saída gravada é a cauda de ~4 KB e não tem a seção do grupo; o worker manda o índice e a cauda dele.
        cortada = "Ran 46 tests in 3.1s\n\nOK\n"
        g = gates({"m2": True, "resto-recomp-gpu": False}, saida=cortada)
        self.assertIsNone(ambiente.marca(ambiente.grupos_que_falharam(g)["resto-recomp-gpu"]))
        g["gates"]["tests"]["grupos"]["resto-recomp-gpu"].update(
            indice=["12: AssertionError: a evidência versionada (available) e a coleta (nao_alcancado) divergiram"], cauda="FAILED (failures=9)")
        self.assertIn("nao_alcancado", ambiente.marca(ambiente.grupos_que_falharam(g)["resto-recomp-gpu"]))

    def test_secao_e_marca(self):
        self.assertNotIn("m2", ambiente.secao(GPU, "resto-recomp-gpu"))
        self.assertEqual(ambiente.secao("sem marca", "g"), "sem marca")
        self.assertIn("nao_alcancado", ambiente.marca(GPU))
        self.assertIsNone(ambiente.marca("AssertionError: esperado 404, veio 500"))
        self.assertTrue(ambiente.marca("RuntimeError: CUDA is not available"))

    def test_claim_tem_os_parametros_certos(self):
        self.assertEqual(ambiente.sql_evita("j").count("%s"), 1)
        self.assertEqual(ambiente.sql_foge("j").count("%s"), 1)


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class ComBanco(unittest.TestCase):
    def setUp(self):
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
        db.q("INSERT INTO repos (name, kind) VALUES ('dono/dw3', 'github')")
        for w in ("vm", "pc"):
            db.q("INSERT INTO workers (name, last_seen, info) VALUES (%s, now(), '{}')", w)
        self.patches = [mock.patch.object(api_worker, "repo_for_worker", return_value={"name": "dono/dw3", "kind": "github"}),
                        mock.patch.object(clients, "for_worker", return_value=None),
                        mock.patch.object(agent_keys, "for_worker", return_value={}),
                        mock.patch.object(agent_keys, "a_repassar", return_value=[]),
                        mock.patch.object(extensoes, "entregas_pendentes", return_value=[])]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def job(self, worker=None):
        return db.one("INSERT INTO jobs (title, issue, repo, agent, worker) VALUES ('t', 'i', 'dono/dw3', 'auto', %s) RETURNING id, repo",
                      worker)

    def gate(self, job_id, key, worker, resultado):
        db.q("""INSERT INTO tasks (job_id, key, step, payload, status, result, worker, finished_at)
                VALUES (%s, %s, 'gates', '{}', 'done', %s, %s, now())""", job_id, key, db.j(resultado), worker)

    def test_historico_sem_marca(self):
        ok_pc, falha_vm = self.job("pc"), self.job("vm")
        self.gate(ok_pc["id"], "gates-0", "pc", gates({"resto-recomp-gpu": True}))
        atual = self.job("vm")
        sem_marca = gates({"resto-recomp-gpu": False}, saida="FAIL test_gpu_modos")
        self.assertIsNone(ambiente.classificar(atual, sem_marca, "vm"))  # passou fora, mas nunca falhou aqui antes
        self.gate(falha_vm["id"], "gates-0", "vm", sem_marca)
        c = ambiente.classificar(atual, sem_marca, "vm")
        self.assertEqual(list(c["grupos"]), ["resto-recomp-gpu"])
        self.assertIsNone(ambiente.classificar(atual, sem_marca, "pc"))

    def test_refaz_em_outra_maquina_e_o_claim_foge_da_lacuna(self):
        j = self.job("vm")
        self.gate(j["id"], "gates-0", "vm", gates({"resto-recomp-gpu": False}))
        pedidos = []

        def despachar(key):
            pedidos.append(key)
            db.q("INSERT INTO tasks (job_id, key, step, payload) VALUES (%s, %s, 'gates', %s)", j["id"], key,
                 db.j({"step": "gates", "job": {"id": j["id"], "repo": "dono/dw3"}}))
            self.assertIsNone(self.claim("vm"))  # a VM tem a lacuna e o PC está vivo: ela não pega
            t = self.claim("pc")
            self.assertEqual(t["key"], key)  # o PC pega o passo do job preso à VM
            db.q("UPDATE tasks SET status = 'done', result = %s WHERE id = %s", db.j(gates({"resto-recomp-gpu": True})), t["id"])
            return gates({"resto-recomp-gpu": True})

        r = ambiente.refazer(j, 0, gates({"resto-recomp-gpu": False}), despachar)
        self.assertTrue(r["ok"])
        self.assertEqual(pedidos, ["gates-0-amb"])
        self.assertEqual(db.one("SELECT worker FROM jobs WHERE id = %s", j["id"])["worker"], "pc")
        self.assertEqual([x["worker"] for x in ambiente.api_lacunas()], ["vm"])

    def test_falha_tambem_na_outra_e_codigo(self):
        j = self.job("vm")
        self.gate(j["id"], "gates-0", "vm", gates({"resto-recomp-gpu": False}))
        r = ambiente.refazer(j, 0, gates({"resto-recomp-gpu": False}), lambda key: gates({"resto-recomp-gpu": False}))
        self.assertFalse(r["ok"])
        self.assertEqual(ambiente.api_lacunas(), [])  # a lacuna saiu: era do código

    def test_sem_outra_maquina_vai_ao_fixer_sem_gravar_a_lacuna(self):
        db.q("UPDATE workers SET last_seen = now() - interval '1 day' WHERE name = 'pc'")
        j = self.job("vm")
        self.gate(j["id"], "gates-0", "vm", gates({"resto-recomp-gpu": False}))
        ambiente.gravar(j, {"worker": "pc", "grupos": {"resto-recomp-gpu": "capacidade ausente: velha"}})  # a lacuna velha do PC
        r = ambiente.refazer(j, 0, gates({"resto-recomp-gpu": False}), lambda key: self.fail("não refaz"))
        self.assertFalse(r["ok"])  # segue para o Fixer: parar não entrega nada
        self.assertEqual(ambiente.api_lacunas(), [])  # nenhuma gravada, e a do PC saiu: duas máquinas falhando é o código
        self.assertEqual(r["ambiente"]["worker"], "vm")
        aviso = ambiente.aviso_ao_fixer(r)
        self.assertIn("resto-recomp-gpu", aviso)
        self.assertIn("caminho fixo", aviso)
        self.assertEqual(ambiente.aviso_ao_fixer(gates({"x": False})), "")
        ev = db.one("SELECT kind, text FROM job_events WHERE job_id = %s ORDER BY id DESC LIMIT 1", j["id"])
        self.assertEqual(ev["kind"], "warn")
        self.assertIn("segue para o Fixer", ev["text"])
        self.assertIn("As lacunas de pc", ev["text"])
        # Sem lacuna, a VM continua pegando os gates do repositório.
        k = self.job("vm")
        db.q("INSERT INTO tasks (job_id, key, step, payload) VALUES (%s, 'gates-0', 'gates', %s)", k["id"],
             db.j({"step": "gates", "job": {"id": k["id"], "repo": "dono/dw3"}}))
        self.assertIsNotNone(self.claim("vm"))

    def test_o_grupo_que_passa_tira_a_lacuna(self):
        j = self.job("pc")
        ambiente.gravar(j, {"worker": "pc", "grupos": {"resto-recomp-gpu": "capacidade ausente: x", "outro": "y"}})
        ambiente.limpar(j, gates({"resto-recomp-gpu": True, "outro": False}), "pc")
        self.assertEqual([x["grupo"] for x in ambiente.api_lacunas()], ["outro"])
        self.assertEqual(ambiente.apagar_lacunas("pc", "dono/dw3"), {"apagadas": ["outro"]})
        self.assertEqual(ambiente.api_lacunas(), [])

    def claim(self, nome):
        r = api_worker.claim(api_worker.Claim(name=nome, requeue=False), None)
        return r if isinstance(r, dict) else None


if __name__ == "__main__":
    unittest.main()
