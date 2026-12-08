"""Fase 2 do orquestrador token-eficiente no orquestrador: a evidência das ferramentas (mecanismos.de_execucoes) e os
braços do benchmark prontos (contexto/bracos.py). Sem banco, salvo a classe do fim (VVBUILDER_TEST_DB).

    cd orchestrator && python3 -m unittest tests.test_token_eficiente_fase2
"""

from __future__ import annotations

import os
import unittest

from app import mecanismos
from app.contexto import bracos

DB = os.environ.get("VVBUILDER_TEST_DB")


class Evidencia(unittest.TestCase):
    def test_pouco_registro_nao_vale(self):
        self.assertIsNone(mecanismos.de_execucoes([{"Read": 3}] * (mecanismos.EVIDENCIA_MIN - 1)))

    def test_cinco_por_cento_das_execucoes(self):
        usadas = [{"Read": 9, "Edit": 2}] * 38 + [{"Glob": 1}] * 2 + [None]  # Glob em 2 de 41 (4,9%): fica fora
        self.assertEqual(mecanismos.de_execucoes(usadas), ["Edit", "Read"])
        self.assertEqual(mecanismos.de_execucoes(usadas + [{"Glob": 1}]), ["Edit", "Glob", "Read"])

    def test_desligados_por_padrao(self):
        p = mecanismos.padrao()
        self.assertFalse(p["filtro_saida"])
        self.assertFalse(p["ferramentas_evidencia"])


class Bracos(unittest.TestCase):
    def test_base_sempre_e_tudo(self):
        self.assertEqual(bracos.bracos(["filtro_saida"]), {"base": {}, "filtro_saida": {"filtro_saida": True}})
        b = bracos.bracos(["tudo"])
        self.assertEqual(b["tudo"], {"filtro_saida": True, "ferramentas_evidencia": True, "indice": True, "mcp_enxuto": True, "web": True})
        self.assertEqual(set(bracos.bracos()), set(bracos.BRACOS))
        with self.assertRaises(ValueError):
            bracos.bracos(["inexistente"])

    def test_todo_braco_usa_mecanismo_conhecido(self):
        for nome, (mec, _, _) in bracos.BRACOS.items():
            self.assertTrue(set(mec) <= set(mecanismos.NOMES), nome)

    def test_comparar(self):
        c = bracos.comparar({"taxa_acerto": 0.5, "tokens_por_acerto": 1000, "custo_por_acerto": None},
                            {"taxa_acerto": 0.5, "tokens_por_acerto": 800, "custo_por_acerto": 1.0})
        self.assertEqual(c["tokens_por_acerto"], {"base": 1000, "braco": 800, "delta": -0.2, "ganhou": True})
        self.assertFalse(c["taxa_acerto"]["ganhou"])
        self.assertIsNone(c["custo_por_acerto"])


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class Campanha(unittest.TestCase):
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
        from app import benchmark
        db.script(benchmark.SCHEMA)
        self.db = db

    def test_cria_uma_rodada_por_braco_e_compara(self):
        from app import benchmark
        caso = benchmark.conjunto()["casos"][0]["id"]
        r = bracos.criar(bracos.CampanhaInput(agentes=[{"agent": "claude"}], bracos=["filtro_saida"], casos=[caso], teto_usd=10))
        self.assertEqual(set(r["rodadas"]), {"base", "filtro_saida"})
        self.assertEqual(r["teto_por_rodada"], 5.0)
        cfg = self.db.one("SELECT config FROM bench_runs WHERE id = %s", r["rodadas"]["filtro_saida"]["id"])["config"]
        self.assertTrue(cfg["mecanismos"]["filtro_saida"])
        self.assertEqual(cfg["braco"], "filtro_saida")
        v = bracos.api_bracos()
        self.assertEqual(v["campanhas"][0]["campanha"], r["campanha"])
        self.assertIn("contra_base", v["campanhas"][0]["bracos"]["filtro_saida"])


    def test_calibrar_sem_dado_fica_no_prior(self):
        from app import decisoes, observability, sintetico_trajetos as st
        self.db.script(observability.SCHEMA)
        self.db.script(decisoes.SCHEMA)
        e = st.calibrar()
        self.assertEqual({x.origem for x in e.values()}, {"prior"})


if __name__ == "__main__":
    unittest.main()
