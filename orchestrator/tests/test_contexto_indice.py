"""O índice próprio do projeto (contexto/indice.py): termos, BM25, PageRank nos vizinhos e o replay. Sem banco, salvo a
classe do fim (VVBUILDER_TEST_DB).

    cd orchestrator && python3 -m unittest tests.test_contexto_indice
"""

from __future__ import annotations

import os
import unittest

from app.contexto import blocos, indice

DB = os.environ.get("VVBUILDER_TEST_DB")


def historico():
    eps = []
    for i in range(6):
        eps.append({"job_id": i, "issue": f"Pedido retorna 500 quando o cliente {i} não existe", "prompt": "",
                    "tocados": {"src/loja/pedidos.ts", "src/loja/erros.ts", "test/pedidos.test.ts"}})
        eps.append({"job_id": 100 + i, "issue": f"Estoque negativo no produto {i}", "prompt": "",
                    "tocados": {"src/loja/estoque.ts", "test/estoque.test.ts"}})
    return eps


class Termos(unittest.TestCase):
    def test_quebra_identificadores_e_tira_parada(self):
        self.assertEqual(indice.termos("pedidoService.buscarPorId em src/loja"), ["pedido", "service", "buscar", "loja"])
        self.assertEqual(indice.normalizar("/data/work/job-12/repo/src/a.ts"), "src/a.ts")
        self.assertEqual(indice.normalizar("./src/a.ts"), "src/a.ts")


class Busca(unittest.TestCase):
    def setUp(self):
        self.idx = indice.Indice()
        for e in historico():
            self.idx.adicionar(e["issue"], e["tocados"])

    def test_bm25_e_vizinhos(self):
        lista = [d for d, _ in self.idx.buscar("GET /pedidos/9 devolve 500 quando o pedido não existe", 3)]
        # erros.ts não tem "pedido" no caminho, mas anda com pedidos.ts: o PageRank o traz; o estoque fica de fora.
        self.assertEqual(set(lista), {"src/loja/pedidos.ts", "src/loja/erros.ts", "test/pedidos.test.ts"})
        so_texto = indice.Indice()
        so_texto.adicionar("pedido 500", {"src/loja/pedidos.ts"})
        so_texto.adicionar("ajuste geral", {"src/loja/erros.ts"})
        self.assertEqual([d for d, _ in so_texto.buscar("pedido 500", 2)], ["src/loja/pedidos.ts"])  # sem vizinho, sem PageRank

    def test_caminho_citado_e_semente_forte(self):
        lista = [d for d, _ in self.idx.buscar("mexer em `src/loja/estoque.ts` por causa do pedido", 2)]
        self.assertEqual(lista[0], "src/loja/estoque.ts")

    def test_deterministico_e_vazio(self):
        self.assertEqual(self.idx.buscar("pedido 500"), self.idx.buscar("pedido 500"))
        self.assertEqual(indice.Indice().buscar("qualquer"), [])
        self.assertEqual(indice.bloco([]), "")

    def test_bloco_e_marca(self):
        b = indice.bloco(self.idx.buscar("pedido 500", 3))
        self.assertIn("`src/loja/pedidos.ts`", b)
        nomes = [x["nome"] for x in blocos.segmentar("Você é o Coder.\n\n" + b + "\n\n## Este job\n\nIssue: x\n")]
        self.assertIn("indice", nomes)


class Replay(unittest.TestCase):
    def test_indice_acha_o_que_o_prompt_nao_cita(self):
        eps = historico()
        eps.append({"job_id": 999, "issue": "Pedido inexistente devolve 500", "prompt": "Plano: mudar src/loja/pedidos.ts",
                    "tocados": {"src/loja/pedidos.ts", "src/loja/erros.ts"}})
        r = indice.avaliar(eps, k=5)
        ultimo = r["casos"][-1]
        self.assertEqual((ultimo["alvo"], ultimo["indice"], ultimo["prompt"], ultimo["novos"]), (2, 2, 1, 1))
        self.assertEqual(r["pontuados"], len(eps) - indice.MIN_JOBS)
        self.assertGreater(r["recall_indice"], r["recall_prompt"])
        self.assertGreater(r["tokens_poupados_por_job"], 0)


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class ComBanco(unittest.TestCase):
    def setUp(self):
        from app import db, observability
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
        indice._cache.clear()
        self.db = db

    def test_episodios_do_registro_e_api(self):
        db = self.db
        for i in range(7):
            j = db.one("INSERT INTO jobs (title, issue, repo, agent) VALUES ('t', %s, 'dono/r', 'claude') RETURNING id", f"pedido {i} com erro 500")["id"]
            ev = [{"kind": "tool_use", "name": "Read", "input": {"file_path": f"/data/work/job-{j}/r/src/loja/pedidos.ts"}},
                  {"kind": "tool_use", "name": "Edit", "input": {"file_path": "src/loja/erros.ts"}}]
            db.q("INSERT INTO agent_runs (job_id, step, agent, data) VALUES (%s, 'code', 'claude', %s)", j, db.j({"prompt": "p", "events": ev}))
        eps = indice.episodios("dono/r")
        self.assertEqual(len(eps), 7)
        self.assertEqual(eps[0]["tocados"], {"src/loja/pedidos.ts", "src/loja/erros.ts"})
        r = indice.api_avaliar("dono/r", k=5)
        self.assertEqual(r["pontuados"], 2)
        self.assertEqual(r["recall_indice"], 1.0)
        self.assertEqual({d for d, _ in indice.api_buscar("dono/r", "erro 500 no pedido")["lista"]}, {"src/loja/pedidos.ts", "src/loja/erros.ts"})


if __name__ == "__main__":
    unittest.main()
