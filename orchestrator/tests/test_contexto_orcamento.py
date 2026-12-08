"""O orçamento de contexto (contexto/orcamento.py) e o compositor em sombra (contexto/compositor.py): D13 da fase 1 do
orquestrador token-eficiente. Sem banco, salvo a classe do fim (VVBUILDER_TEST_DB).

    cd orchestrator && python3 -m unittest tests.test_contexto_orcamento
"""

from __future__ import annotations

import os
import unittest

from app.contexto import blocos, compositor, orcamento
from tests.test_contexto_blocos import ler, prompt_code, prompt_fix

DB = os.environ.get("VVBUILDER_TEST_DB")


def item(nome, tokens, estab="job", classe="variavel", citados=0, usados=0):
    return {"nome": nome, "estabilidade": estab, "classe": classe, "tokens": tokens, "citados": citados, "usados": usados}


class Orcamento(unittest.TestCase):
    def test_tabela_e_fix_que_cresce_ate_o_nivel_seguinte(self):
        self.assertEqual(orcamento.orcamento("code", "simples"), 20000)
        self.assertEqual(orcamento.orcamento("plan", "desconhecido"), 10000)  # sem nível, o médio
        self.assertEqual(orcamento.orcamento("fix", "simples", 2), 15000)
        self.assertEqual(orcamento.orcamento("fix", "simples", 9), 20000)  # o fix do nível médio é o teto
        self.assertEqual(orcamento.orcamento("fix", "maxima", 9), 50000)

    def test_obrigatorios_ficam_mesmo_estourando(self):
        itens = [item("regras_papel", 9000, "papel", "prefixo"), item("issue", 30000), item("falhas", 20000, "rodada"),
                 item("mapa", 5000, "repo", "prefixo")]
        r = orcamento.escolher(itens, "fix", "simples", 1)
        self.assertEqual(r["escolha"]["issue"], 1.0)
        self.assertEqual(r["escolha"]["falhas"], 1.0)
        self.assertEqual(r["escolha"]["mapa"], 0.0)  # não cabe mais nada
        self.assertGreater(r["custo_obrigatorio"], r["orcamento"])

    def test_cabe_tudo_e_tudo_inteiro(self):
        itens = [item("regras_papel", 2000, "papel", "prefixo"), item("mapa", 2000, "repo", "prefixo"), item("issue", 500),
                 item("memoria", 800), item("plano", 600)]
        r = orcamento.escolher(itens, "code", "media")
        self.assertTrue(all(v == 1.0 for v in r["escolha"].values()))
        self.assertEqual(compositor.rotulo(r["escolha"]), "tudo")

    def test_degraus_por_utilidade_e_preco(self):
        itens = [item("issue", 1000), item("memoria", 8000), item("trechos", 8000)]
        r = orcamento.escolher(itens, "plan", "simples", orcamento_b=1000 + 4000 + 2000)
        # Os trechos valem mais (prior 0,7 contra 0,3): ganham o degrau maior.
        self.assertGreater(r["escolha"]["trechos"], r["escolha"]["memoria"])
        self.assertLessEqual(r["custo"], 7000)
        self.assertIn(r["escolha"]["memoria"], orcamento.DEGRAUS_VARIAVEL)

    def test_utilidade_do_registro_com_o_prior(self):
        self.assertAlmostEqual(orcamento.utilidade("mapa", "code"), 0.6)
        stats = {("code", "mapa"): (0.0, 45.0)}  # citou 45 arquivos e o agente não abriu nenhum
        self.assertAlmostEqual(orcamento.utilidade("mapa", "code", stats), 0.06)
        self.assertAlmostEqual(orcamento.utilidade("desconhecido", "code"), orcamento.PRIOR_PADRAO)

    def test_prefixo_custa_um_decimo(self):
        self.assertEqual(orcamento.preco(item("mapa", 1000, "repo", "prefixo")), 100)
        self.assertEqual(orcamento.preco(item("memoria", 1000)), 1000)

    def test_deterministico(self):
        m = blocos.medir(prompt_code(), [], "claude")
        a = orcamento.escolher(m["itens"], "code", "simples", 1, orcamento_b=100)
        b = orcamento.escolher(m["itens"], "code", "simples", 1, orcamento_b=100)
        self.assertEqual(a, b)


class Compositor(unittest.TestCase):
    def test_tudo_inteiro_e_o_prompt_de_hoje(self):
        for p in (prompt_fix(), prompt_code()):
            self.assertEqual(compositor.montar(p, {}), p)
            self.assertEqual(compositor.montar(p, {b["nome"]: 1.0 for b in blocos.segmentar(p)}), p)

    def test_corta_e_tira_bloco(self):
        p = prompt_code()
        sem_mapa = compositor.montar(p, {"mapa": 0.0})
        self.assertNotIn("Mapa do repositório", sem_mapa)
        self.assertIn("## Este job", sem_mapa)
        metade = compositor.montar(p, {"mapa": 0.5})
        self.assertIn("Mapa do repositório", metade)
        self.assertIn("bloco mapa cortado pelo orçamento de contexto", metade)
        self.assertLess(len(sem_mapa), len(p))

    def test_fora_de_ordem(self):
        self.assertEqual(compositor.fora_de_ordem([item("a", 1, "papel"), item("b", 1, "repo"), item("c", 1, "job")]), 0)
        self.assertEqual(compositor.fora_de_ordem([item("a", 1, "job"), item("b", 1, "repo")]), 1)

    def test_avaliar_conta_poupado_e_falta(self):
        m = blocos.medir(prompt_code(), [ler("src/loja/estoque.ts")], "claude")
        a = compositor.avaliar(m, "code", "simples", 1, {})
        self.assertEqual(a["faltas"], 0)  # cabe tudo: nada corta
        apertado = compositor.avaliar(m, "code", "simples", 1, {("code", "mapa"): (0.0, 1000.0)})
        self.assertEqual(apertado["escolha"]["mapa"], 1.0)  # ainda cabe: utilidade baixa não tira o que cabe
        m["itens"] = [{**b, "tokens": b["tokens"] * 10000} if b["nome"] == "mapa" else b for b in m["itens"]]
        cortado = compositor.avaliar(m, "code", "simples", 1, {})
        self.assertLess(cortado["escolha"]["mapa"], 1.0)
        self.assertGreater(cortado["poupado"], 0)
        self.assertGreater(cortado["faltas"], 0)  # o mapa citava o arquivo que o agente abriu
        self.assertIn("mapa:", compositor.rotulo(cortado["escolha"]))


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class SombraGravada(unittest.TestCase):
    def setUp(self):
        from app import db, decisoes, metrics, observability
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
        db.script(observability.SCHEMA)
        db.script(metrics.SCHEMA)
        db.script(decisoes.SCHEMA)
        orcamento._cache.update(em=0.0, stats=None)
        self.db, self.observability = db, observability

    def test_record_run_grava_e_fecha_a_d13_e_mede_o_protocolo(self):
        from app import protocolo
        from app.contexto import api
        db = self.db
        job = db.one("INSERT INTO jobs (title, issue, repo, agent, result) VALUES ('t', 'i', 'dono/r', 'auto', %s) RETURNING id",
                     db.j({"rotas": {"fix-2": {"nivel": "simples"}}}))["id"]
        gates = {"ok": False, "gates": {"tests": {"ok": False, "output": "FAIL test/pedidos.test.ts:12\nesperado 404, veio 500"}}}
        payload = {"failures": "### tests\nFAIL test/pedidos.test.ts:12", "pacote_falhas": protocolo.pacote_falhas(gates)}
        task = db.one("INSERT INTO tasks (job_id, key, step, payload) VALUES (%s, 'fix-2', 'fix', %s) RETURNING id", job, db.j(payload))["id"]
        self.observability.record_run(task, {"agent": "claude", "prompt": prompt_fix(), "events": [ler("src/loja/pedidos.ts")],
                                             "usage": {"input": 100, "cache_read": 900, "cache_creation": 0, "output": 10}, "turns": 3})
        d = db.one("SELECT * FROM decisoes WHERE ponto = 'contexto'")
        self.assertEqual((d["status"], d["escolha"], d["escolha_regra"], d["task_key"], d["repo"]), ("fechada", "tudo", "tudo", "fix-2", "dono/r"))
        self.assertEqual(d["contexto"]["nivel"], "simples")
        self.assertEqual(d["contexto"]["rodada"], 2)
        self.assertIn("poupado", d["resultado"])
        prot = db.one("SELECT data->'protocolo' AS p FROM agent_runs")["p"]
        self.assertEqual(prot["aresta"], "gates→fixer")
        self.assertFalse(prot["fora_do_esquema"], prot)
        plan = db.one("INSERT INTO tasks (job_id, key, step, payload) VALUES (%s, 'plan', 'plan', '{}') RETURNING id", job)["id"]
        self.observability.record_run(plan, {"agent": "codex", "prompt": "Você é o Planner.\n\n## Este job\n\nIssue: x\n",
                                             "output": "Tratar o 404.\n\n1. Mudar `src/loja/pedidos.ts:10-20`\n2. Testar em test/pedidos.test.ts\n"})
        self.assertEqual(db.one("SELECT data->'protocolo'->>'aresta' AS a FROM agent_runs WHERE step = 'plan'")["a"], "planner→coder")
        db.q("UPDATE agent_runs SET started_at = now()")
        r = api.api_protocolo(dias=7)
        self.assertEqual({x["aresta"] for x in r["linhas"]}, {"gates→fixer", "planner→coder"})
        self.assertEqual(api.api_contexto(dias=7)["sombra"][0]["passo"], "fix")


if __name__ == "__main__":
    unittest.main()
