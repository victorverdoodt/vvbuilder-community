"""O que o orquestrador faz em volta do Revisor (regua.py): a conferência visual, a régua fixa entre rodadas, o critério
provado que aprova e o contexto curto. Sem banco:

    cd orchestrator && python3 -m unittest discover tests
"""

import unittest
from unittest import mock

from app import regua


def achado(cat, grav="bloqueante", **extra):
    return {"gravidade": grav, "categoria": cat, "arquivo": "a.py", "linha": 1, "texto": "t", "confianca": 0.9, **extra}


class Aplicar(unittest.TestCase):
    def test_imagem_que_nao_bate_bloqueia(self):
        out, adiados, ev = regua.aplicar([], 0, {"visual": {"imagem_mostra": "só a sombra e o pé", "criterio_pede": "o boss inteiro", "bate": False}})
        self.assertEqual(out[0]["gravidade"], "bloqueante")
        self.assertIn("só a sombra", out[0]["texto"])
        self.assertTrue(ev)

    def test_primeira_revisao_nao_rebaixa(self):
        out, _, _ = regua.aplicar([achado("testes")], 0, {})
        self.assertEqual(out[0]["gravidade"], "bloqueante")

    def test_regua_fixa_rebaixa_o_novo_e_mantem_o_reaberto_e_o_critico(self):
        out, _, ev = regua.aplicar([achado("testes"), achado("testes", reaberto=True), achado("seguranca"), achado("issue"),
                                    achado("defeito", texto="sobrescreve o save e há perda de dados"), achado("defeito")], 1, {})
        self.assertEqual([f["gravidade"] for f in out], ["importante", "bloqueante", "bloqueante", "bloqueante", "bloqueante", "importante"])
        self.assertIn("régua fixa", out[0]["rebaixado"])
        self.assertTrue(ev)

    def test_criterio_provado_adia_teste_e_documentacao_da_rodada_2(self):
        achados = [achado("testes", reaberto=True), achado("manutencao", reaberto=True)]
        out, adiados, _ = regua.aplicar(achados, 1, {"criterio_provado": True})
        self.assertEqual([f["gravidade"] for f in out], ["importante", "importante"])
        self.assertEqual(len(adiados), 2)
        # Na primeira revisão, ou com um bloqueante de outra categoria, não.
        self.assertEqual(regua.aplicar(achados, 0, {"criterio_provado": True})[1], [])
        self.assertEqual(regua.aplicar([*achados, achado("issue")], 1, {"criterio_provado": True})[1], [])
        self.assertEqual(regua.aplicar(achados, 1, {"criterio_provado": False})[1], [])


class Contexto(unittest.TestCase):
    JOB = {"id": 7, "issue": "issue inteira, longa", "title": "t"}

    def test_projeto_vai_so_com_o_criterio_e_os_bloqueantes_anteriores(self):
        ticket = {"kind": "projeto", "projeto": 3, "item": "26"}
        itens = [{"id": "26", "criterio": "o clone não segue o jogador", "escopo": ["src/*"]}]
        anterior = {"findings": [achado("issue", texto="o clone segue o jogador"), achado("testes", grav="menor")]}
        with mock.patch.object(regua.db, "one", return_value={"itens": itens}):
            ctx = regua.contexto(self.JOB, ticket, "plano longo", anterior, 1)
        self.assertEqual(ctx["issue"], "Critério de pronto: o clone não segue o jogador")
        self.assertEqual((ctx["plano"], ctx["criterio"], ctx["escopo"]), ("", "o clone não segue o jogador", ["src/*"]))
        self.assertIn("o clone segue o jogador", ctx["anteriores"])
        self.assertNotIn("(testes)", ctx["anteriores"])

    def test_fora_de_projeto_fica_a_issue_e_o_plano(self):
        ctx = regua.contexto(self.JOB, {}, "o plano", None, 0)
        self.assertEqual((ctx["issue"], ctx["anteriores"]), ("issue inteira, longa", ""))
        self.assertIn("o plano", ctx["plano"])


if __name__ == "__main__":
    unittest.main()


import os  # noqa: E402

DB = os.environ.get("VVBUILDER_TEST_DB")


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class NoBanco(unittest.TestCase):
    def setUp(self):
        from app import db, projetos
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
        itens = [{"id": "26", "status": "rodando"}, {"id": "31", "status": "pendente", "modelo_revisor": "x/y"}]
        self.pid = db.one("INSERT INTO projetos (repo, objetivo, agent, teto_usd, itens) VALUES ('d/r', 'o', 'opencode', 10, %s) RETURNING id",
                          db.j(itens))["id"]
        self.db, self.projetos = db, projetos
        self.ver = mock.patch.object(projetos, "ver", return_value={})
        self.ver.start()
        self.addCleanup(self.ver.stop)

    def test_patch_do_modelo_do_item_vale_no_que_esta_rodando(self):
        p = self.projetos
        p.patch_projeto(self.pid, p.AjusteInput(modelo_revisor_itens={"26": "deepseek/deepseek-v4-pro", "31": ""}))
        self.assertEqual(p.modelo_revisor(self.pid, "26"), "deepseek/deepseek-v4-pro")
        self.assertIsNone(p.modelo_revisor(self.pid, "31"))
        from fastapi import HTTPException
        with self.assertRaises(HTTPException):
            p.patch_projeto(self.pid, p.AjusteInput(modelo_revisor_itens={"99": "a/b"}))
        with self.assertRaises(HTTPException):
            p.patch_projeto(self.pid, p.AjusteInput(modelo_revisor_itens={"26": "um modelo; rm"}))

    def test_patch_muda_o_teto_de_itens_da_proxima_releitura(self):
        p = self.projetos
        p.patch_projeto(self.pid, p.AjusteInput(max_itens=40))
        self.assertEqual(self.db.one("SELECT max_itens FROM projetos WHERE id = %s", self.pid)["max_itens"], 40)
        texto = '{"itens": [' + ",".join(f'{{"id": "{k}", "titulo": "t", "descricao": "d", "criterio": "c"}}' for k in range(35)) + "]}"
        self.assertEqual(len(p.ler_backlog(texto, 40)), 35)
        with self.assertRaises(Exception):
            p.AjusteInput(max_itens=0)

    def test_patch_muda_teto_e_modelo_e_recusa_campo_desconhecido(self):
        p = self.projetos
        job = self.db.one("""INSERT INTO jobs (title, issue, repo, agent, status, ticket) VALUES ('t', 'i', 'd/r', 'opencode', 'running', %s)
                             RETURNING id""", self.db.j({"kind": "projeto", "projeto": self.pid, "item": "26", "model": "a/b"}))["id"]
        p.patch_projeto(self.pid, p.AjusteInput(teto_usd=40, model="opencode-go/deepseek-v4.1-flash"))
        row = self.db.one("SELECT teto_usd, model FROM projetos WHERE id = %s", self.pid)
        self.assertEqual((row["teto_usd"], row["model"]), (40, "opencode-go/deepseek-v4.1-flash"))
        self.assertEqual(self.db.one("SELECT ticket FROM jobs WHERE id = %s", job)["ticket"]["model"], "opencode-go/deepseek-v4.1-flash")
        with self.assertRaises(Exception):
            p.AjusteInput(modelo="x")
        with self.assertRaises(Exception):
            p.AjusteInput(teto_usd=0)

    def test_custo_por_item_soma_as_tentativas(self):
        from app import observability
        self.db.script(observability.SCHEMA)
        p = self.projetos
        for item, custo in (("1", 1.5), ("1", 0.5), ("2", 3.0)):
            job = self.db.one("""INSERT INTO jobs (title, issue, repo, agent, status, ticket) VALUES ('t', 'i', 'd/r', 'opencode',
                                 'delivered', %s) RETURNING id""", self.db.j({"kind": "projeto", "projeto": self.pid, "item": item}))["id"]
            self.db.q("INSERT INTO agent_runs (job_id, step, agent, cost_usd) VALUES (%s, 'code', 'opencode', %s)", job, custo)
        self.assertEqual(p.custo_por_item(self.pid), {"1": 2.0, "2": 3.0})

    def test_patch_liga_e_desliga_a_esteira_nova(self):
        from fastapi import HTTPException
        from app import esteira_nova
        p = self.projetos
        p.patch_projeto(self.pid, p.AjusteInput(esteira_nova=["visual_fechada"]))
        self.assertEqual(self.db.one("SELECT esteira_nova FROM projetos WHERE id = %s", self.pid)["esteira_nova"], ["visual_fechada"])
        self.assertTrue(esteira_nova.ligada({"kind": "projeto", "projeto": self.pid}, "visual_fechada"))
        with self.assertRaises(HTTPException):
            p.patch_projeto(self.pid, p.AjusteInput(esteira_nova=["inventada"]))
        p.patch_projeto(self.pid, p.AjusteInput(esteira_nova=[]))
        self.assertFalse(esteira_nova.ligada({"kind": "projeto", "projeto": self.pid}, "visual_fechada"))

    def test_passo_na_fila_antes_do_patch_roda_com_o_modelo_novo(self):
        from app import api_worker
        p = self.projetos
        job = self.db.one("""INSERT INTO jobs (title, issue, repo, agent, status, ticket) VALUES ('t', 'i', 'd/r', 'opencode', 'running', %s)
                             RETURNING id""", self.db.j({"kind": "projeto", "projeto": self.pid, "item": "26", "model": "deepseek/deepseek-flash"}))["id"]
        task = self.db.one("""INSERT INTO tasks (job_id, key, step, payload) VALUES (%s, 'code', 'code', %s) RETURNING id, job_id, key, step, payload""",
                           job, self.db.j({"step": "code", "job": {"id": job, "agent": "opencode", "model": "deepseek/deepseek-flash"}}))
        p.patch_projeto(self.pid, p.AjusteInput(model="opencode-go/deepseek-v4.1-flash"))
        api_worker.modelo_atual(task)
        self.assertEqual(task["payload"]["job"]["model"], "opencode-go/deepseek-v4.1-flash")
        salvo = self.db.one("SELECT payload FROM tasks WHERE id = %s", task["id"])["payload"]
        self.assertEqual((salvo["job"]["model"], salvo["job"]["agent"]), ("opencode-go/deepseek-v4.1-flash", "opencode"))
        self.db.q("UPDATE jobs SET agent = 'auto' WHERE id = %s", job)
        task["payload"]["job"]["model"] = "x/rota"
        api_worker.modelo_atual(task)
        self.assertEqual(task["payload"]["job"]["model"], "x/rota")

    def test_passo_do_item_com_modelo_proprio(self):
        from app import api_worker
        self.db.q("UPDATE projetos SET model = 'deepseek/deepseek-flash', itens = %s WHERE id = %s",
                  self.db.j([{"id": "62", "status": "rodando", "modelo": "deepseek/deepseek-v4-pro"}]), self.pid)
        job = self.db.one("""INSERT INTO jobs (title, issue, repo, agent, status, ticket) VALUES ('t', 'i', 'd/r', 'opencode', 'running', %s)
                             RETURNING id""", self.db.j({"kind": "projeto", "projeto": self.pid, "item": "62", "model": "deepseek/deepseek-flash"}))["id"]
        for step, esperado in (("code", "deepseek/deepseek-v4-pro"), ("critique", "deepseek/deepseek-flash")):
            task = self.db.one("""INSERT INTO tasks (job_id, key, step, payload) VALUES (%s, %s, %s, %s) RETURNING id, job_id, key, step, payload""",
                               job, step, step, self.db.j({"step": step, "job": {"id": job, "agent": "opencode", "model": "outro/x"}}))
            api_worker.modelo_atual(task)
            self.assertEqual(task["payload"]["job"]["model"], esperado, step)

    def test_patch_do_teto_retoma_o_projeto_parado_pelo_teto(self):
        p = self.projetos
        self.db.q("UPDATE projetos SET status = 'parado', motivo = 'teto de US$ 20.00 atingido (gasto US$ 20.10); o item 31 não começou' WHERE id = %s", self.pid)
        with mock.patch.object(p, "retomar") as retomar:
            p.patch_projeto(self.pid, p.AjusteInput(teto_usd=60))
        self.assertEqual(retomar.call_args.args[1].teto_usd, 60)

    def test_adiados_vao_para_o_proximo_item_uma_vez(self):
        ticket = {"kind": "projeto", "projeto": self.pid, "item": "26"}
        regua.adiar(ticket, 318, [{"arquivo": "t.py", "categoria": "testes", "texto": "assert fraco"}])
        p = self.db.one("SELECT id, pendencias FROM projetos WHERE id = %s", self.pid)
        self.assertIn("assert fraco", regua.pendencias(p))
        self.assertEqual(regua.pendencias(self.db.one("SELECT id, pendencias FROM projetos WHERE id = %s", self.pid)), "")


class TextoDoFixer(unittest.TestCase):
    def test_fixer_recebe_so_os_bloqueantes(self):
        from app import graph
        t = graph.critique_text({"summary": "s", "findings": [achado("issue", texto="o clone segue"), achado("testes", grav="importante", texto="assert fraco")]})
        self.assertIn("o clone segue", t)
        self.assertNotIn("assert fraco", t)
        self.assertIn("Mais 1 achado", t)
