"""O passo do OpenCode vai só para o worker que tem acesso ao provedor do modelo (provedor_worker.py).

    VVBUILDER_TEST_DB=postgresql://... python3 -m unittest tests.test_provedor_worker
"""

import os
import unittest
from unittest import mock

from app import extensoes, agent_keys, api_worker, clients, db, provedor_worker

DB = os.environ.get("VVBUILDER_TEST_DB")
NV = "nvidia/minimaxai/minimax-m3.1-flash"


def cap(keys=(), models=None, login=False):
    c = {"id": "opencode", "installed": True, "configured": True, "keys": list(keys), "login": login}
    if models is not None:
        c["models"] = models
    return {"capabilities": [c]}


class SemBanco(unittest.TestCase):
    def test_parametros(self):
        self.assertEqual(provedor_worker.sql_pode("t").count("%s"), 2)  # o provedor e a conta
        self.assertEqual(provedor_worker.sql_solta("t", "j").count("%s"), 0)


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
        db.q("INSERT INTO repos (name, kind) VALUES ('dono/bench', 'github')")
        # A VM tem a chave da NVIDIA; o PC só a assinatura do OpenCode, e o `opencode models` dele não lista a NVIDIA.
        db.q("INSERT INTO workers (name, last_seen, info) VALUES ('vm', now(), %s)", db.j(cap(["NVIDIA_API_KEY"])))
        db.q("INSERT INTO workers (name, last_seen, info) VALUES ('pc', now(), %s)",
             db.j(cap(["OPENCODE_API_KEY"], ["opencode/deepseek-v4.1-flash-free"], login=True)))
        self.patches = [mock.patch.object(api_worker, "repo_for_worker", return_value={"name": "dono/bench", "kind": "github"}),
                        mock.patch.object(clients, "for_worker", return_value=None),
                        mock.patch.object(agent_keys, "for_worker", return_value={}),
                        mock.patch.object(agent_keys, "a_repassar", return_value=[]),
                        mock.patch.object(extensoes, "entregas_pendentes", return_value=[])]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def passo(self, model, step="code", worker=None, reviewer=None):
        j = db.one("INSERT INTO jobs (title, issue, repo, agent, worker) VALUES ('t', 'i', 'dono/bench', 'opencode', %s) RETURNING id", worker)
        payload = {"step": step, "job": {"id": j["id"], "repo": "dono/bench", "agent": "opencode", "model": model}}
        if reviewer:
            payload["reviewer"] = reviewer
        db.q("INSERT INTO tasks (job_id, key, step, payload) VALUES (%s, %s, %s, %s)", j["id"], step, step, db.j(payload))
        return j

    def claim(self, nome):
        r = api_worker.claim(api_worker.Claim(name=nome, requeue=False), None)
        return r if isinstance(r, dict) else None

    def test_regressao_rodada_7_pc_sem_chave_nao_pega_o_modelo_da_nvidia(self):
        self.passo(NV)
        self.assertIsNone(self.claim("pc"))
        self.assertIsNotNone(self.claim("vm"))

    def test_modelo_listado_ou_de_outro_provedor_vai_para_qualquer_um(self):
        self.passo("opencode/deepseek-v4.1-flash-free")
        self.assertIsNotNone(self.claim("pc"))
        self.passo("modelo-sem-provedor")
        self.assertIsNotNone(self.claim("pc"))

    def test_revisor_pelo_modelo_do_revisor(self):
        self.passo("opencode/deepseek-v4.1-flash-free", step="critique", reviewer={"agent": "opencode", "model": NV})
        self.assertIsNone(self.claim("pc"))
        self.assertIsNotNone(self.claim("vm"))

    def test_job_preso_ao_pc_muda_para_a_vm(self):
        self.passo(NV, worker="pc")
        t = self.claim("vm")
        self.assertIsNotNone(t)
        self.assertEqual(db.one("SELECT worker FROM jobs WHERE id = %s", t["job"]["id"])["worker"], "vm")

    def test_sem_ninguem_que_sirva_segue_como_antes(self):
        db.q("UPDATE workers SET last_seen = now() - interval '1 day' WHERE name = 'vm'")
        self.passo(NV)
        self.assertIsNotNone(self.claim("pc"))  # falha com a mensagem do provedor, que é o sinal certo


    def test_conta_do_passo_vai_so_para_quem_tem_a_pasta_dela(self):
        # O PC tem a conta claude-trabalho do Claude Code; a VM só a padrão.
        db.q("""UPDATE workers SET info = jsonb_set(info, '{capabilities}', info->'capabilities' || %s) WHERE name = 'pc'""",
             db.j([{"id": "claude-code", "installed": True, "configured": True, "login": True, "contas": ["claude-trabalho"]}]))
        j = db.one("INSERT INTO jobs (title, issue, repo, agent) VALUES ('t', 'i', 'dono/bench', 'claude-code') RETURNING id")
        payload = {"step": "code", "job": {"id": j["id"], "repo": "dono/bench", "agent": "claude-code", "model": "claude-opus-5-5",
                                           "conta": "claude-trabalho"}}
        db.q("INSERT INTO tasks (job_id, key, step, payload) VALUES (%s, 'code', 'code', %s)", j["id"], db.j(payload))
        self.assertIsNone(self.claim("vm"))
        self.assertIsNotNone(self.claim("pc"))


if __name__ == "__main__":
    unittest.main()
