"""O índice do código (app/codigo.py): as palavras dos identificadores, a fusão das duas buscas e, com VVBUILDER_TEST_DB,
o ciclo de um commit (arquivos, trechos por blob, pronto, busca) e a limpeza dos índices velhos. Com pgvector no banco
(imagem pgvector/pgvector), também a busca por sentido, com vetores de mentira:

    VVBUILDER_TEST_DB=postgresql://vvbuilder:vvbuilder@localhost:5432/vvbuilder python -m unittest tests.test_codigo
"""

from __future__ import annotations

import os
import unittest
from unittest import mock

from app import codigo, db

DB = os.environ.get("VVBUILDER_TEST_DB")


class Palavras(unittest.TestCase):
    def test_identificadores_quebrados(self):
        p = codigo.palavras("calcularFreteGratis(cep) total_do_pedido HTTPServer")
        for w in ("calcularfretegratis", "calcular", "frete", "gratis", "cep", "total_do_pedido", "total", "pedido", "http", "server"):
            self.assertIn(w, p)
        self.assertNotIn("do", p)  # palavra vazia
        self.assertEqual(len(p), len(set(p)))

    def test_fusao(self):
        a = [{"blob": "a", "idx": 0}, {"blob": "b", "idx": 0}]
        b = [{"blob": "b", "idx": 0}, {"blob": "c", "idx": 1}]
        self.assertEqual(codigo.fundir([a, b], 3), [("b", 0), ("a", 0), ("c", 1)])


def _vetor(texto: str) -> list[float]:
    """Um vetor de mentira: frete e preço ficam perto, o resto longe."""
    t = texto.lower()
    return [1.0 if ("frete" in t or "envio" in t) else 0.0, 1.0 if "senha" in t else 0.0, 0.1]


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class Ciclo(unittest.TestCase):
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
        codigo.init()
        self.job = db.one("INSERT INTO jobs (title, issue, repo, agent) VALUES ('t', 'i', 'loja', 'simulado') RETURNING id")["id"]
        self.emb = mock.patch.object(codigo.embedding, "embed", side_effect=lambda ts: [_vetor(t) for t in ts])
        self.emb.start()

    def tearDown(self):
        self.emb.stop()

    def indexar(self, commit: str, arquivos: dict[str, tuple[str, list[dict]]]) -> list[str]:
        r = codigo.registrar(codigo.Arquivos(repo="loja", commit=commit, arquivos=[[p, b] for p, (b, _) in arquivos.items()]))
        faltam = r["faltam"]
        itens = [codigo.Blob(blob=b, caminho=p, trechos=[codigo.Trecho(**t) for t in ts]) for p, (b, ts) in arquivos.items() if b in faltam]
        if itens:
            codigo.gravar(codigo.Trechos(itens=itens))
        codigo.pronto(codigo.Pronto(repo="loja", commit=commit))
        return faltam

    def buscar(self, consulta: str, commit: str | None = None) -> dict:
        return codigo.buscar(codigo.Busca(job_id=self.job, consulta=consulta, commit=commit, n=3))

    FRETE = ("a" * 40, [{"inicio": 4, "fim": 9, "simbolo": "calcularFrete", "texto": "def calcularFrete(cep, peso):\n    return taxa(cep) * peso"}])
    SENHA = ("b" * 40, [{"inicio": 1, "fim": 3, "simbolo": "trocar_senha", "texto": "def trocar_senha(usuario, nova):\n    validar(nova)"}])

    def test_ciclo_e_reuso_por_blob(self):
        self.assertEqual(len(self.indexar("1" * 40, {"src/frete.py": self.FRETE, "src/conta.py": self.SENHA})), 2)
        r = self.buscar("calcular frete", "1" * 40)
        self.assertEqual(r["aviso"], "")
        self.assertEqual(r["resultados"][0]["caminho"], "src/frete.py")
        self.assertEqual((r["resultados"][0]["inicio"], r["resultados"][0]["simbolo"]), (4, "calcularFrete"))
        # O commit seguinte só muda a conta: o frete não é cortado de novo.
        nova = ("c" * 40, [{"inicio": 1, "fim": 2, "simbolo": "trocar_senha", "texto": "def trocar_senha(u, n):\n    pass"}])
        self.assertEqual(self.indexar("2" * 40, {"src/frete.py": self.FRETE, "src/conta.py": nova}), ["c" * 40])
        self.assertTrue(codigo.registrar(codigo.Arquivos(repo="loja", commit="2" * 40, arquivos=[]))["pronto"])

    def test_por_sentido_quando_ha_pgvector(self):
        if not codigo._vetor:
            self.skipTest("o banco não tem pgvector")
        self.indexar("1" * 40, {"src/frete.py": self.FRETE, "src/conta.py": self.SENHA})
        # Nenhuma palavra em comum com o código: só o vetor acha.
        self.assertEqual(self.buscar("custo de envio")["resultados"][0]["caminho"], "src/frete.py")

    def test_commit_sem_indice(self):
        self.assertIsNone(self.buscar("frete", "9" * 40)["commit"])
        self.indexar("1" * 40, {"src/frete.py": self.FRETE})
        r = self.buscar("frete", "9" * 40)
        self.assertEqual(r["commit"], "1" * 40)
        self.assertIn("ainda não está pronto", r["aviso"])

    def test_so_os_ultimos_indices(self):
        for i in range(1, 6):
            self.indexar(str(i) * 40, {"src/frete.py": (f"{i}" * 40, self.FRETE[1])})
        commits = [r["commit"] for r in db.q("SELECT commit FROM code_commits WHERE repo = 'loja'")]
        self.assertEqual(sorted(commits), ["3" * 40, "4" * 40, "5" * 40])
        self.assertEqual(db.one("SELECT count(*) AS n FROM code_chunks")["n"], 3)

    def test_job_de_outro_repositorio_nao_ve(self):
        self.indexar("1" * 40, {"src/frete.py": self.FRETE})
        outro = db.one("INSERT INTO jobs (title, issue, repo, agent) VALUES ('t', 'i', 'outro', 'simulado') RETURNING id")["id"]
        r = codigo.buscar(codigo.Busca(job_id=outro, consulta="frete"))
        self.assertEqual(r["resultados"], [])


if __name__ == "__main__":
    unittest.main()
