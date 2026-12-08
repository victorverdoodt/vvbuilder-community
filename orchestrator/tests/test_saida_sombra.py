"""A saída da sombra por projeto dos pontos da fase 2 (saida_sombra.py, nucleo_decisoes.tick_projetos) e as vagas como
recurso no tick (vagas_sombra.py). Sem banco, os critérios e as contas; com VVBUILDER_TEST_DB, a escada e o registro:

    cd orchestrator && python3 -m unittest tests.test_saida_sombra
"""

from __future__ import annotations

import os
import random
import unittest
from unittest import mock

from app import nucleo, nucleo_decisoes, saida_sombra, vagas_sombra

DB = os.environ.get("VVBUILDER_TEST_DB")


def rodadas(n: int, ruido: float = 0.1, vies: float = 0.0, sugerido: float = 0.9, semente: int = 7) -> list[dict]:
    """n rodadas de gates com o real em torno do previsto (ruído relativo) e a sombra prevendo `sugerido` do tempo."""
    rnd = random.Random(semente)
    out = []
    for _ in range(n):
        prev = rnd.uniform(300, 900)
        real = prev / (1 + vies) * (1 + rnd.uniform(-ruido, ruido))
        out.append({"real_s": real, "previsto_s": prev, "previsto_sugerido_s": prev * sugerido})
    return out


class Recursos(unittest.TestCase):
    def test_sai_com_30_rodadas_bem_calibradas(self):
        c = saida_sombra.criterio_recursos(rodadas(60, ruido=0.15))
        self.assertTrue(c["sai"], c["motivo"])
        self.assertLessEqual(c["mediana_erro"], 0.30)
        self.assertTrue(0.85 <= c["cobertura_p90"] <= 0.95, c)

    def test_menos_de_30_nao_sai(self):
        c = saida_sombra.criterio_recursos(rodadas(29, ruido=0.15))
        self.assertFalse(c["sai"])
        self.assertIn("29 de 30 rodadas", c["motivo"])

    def test_vies_segura(self):
        c = saida_sombra.criterio_recursos(rodadas(60, ruido=0.05, vies=0.2))
        self.assertFalse(c["sai"])
        self.assertIn("viés", c["motivo"])

    def test_sombra_mais_lenta_que_a_regra_segura(self):
        c = saida_sombra.criterio_recursos(rodadas(60, ruido=0.15, sugerido=1.2))
        self.assertFalse(c["sai"])
        self.assertIn("no replay a sombra", c["motivo"])

    def test_erro_grande_rebaixa(self):
        c = saida_sombra.criterio_recursos(rodadas(40, ruido=0.05, vies=1.0))
        self.assertTrue(c["rebaixa"], c)
        self.assertFalse(c["sai"])

    def test_sem_rodadas(self):
        self.assertFalse(saida_sombra.criterio_recursos([])["sai"])


class FalharCedo(unittest.TestCase):
    def test_cortar_que_acerta_sai(self):
        linhas = [{"recompensa": 1.0, "poupados_s": 300}] * 28 + [{"recompensa": 0.0}] * 4
        c = saida_sombra.criterio_falhar_cedo(linhas)
        self.assertTrue(c["sai"], c["motivo"])
        self.assertGreater(c["valor"]["sombra_s"], 0)

    def test_cortar_no_cara_ou_coroa_nao_sai(self):
        linhas = [{"recompensa": 1.0, "poupados_s": 300}, {"recompensa": 0.0}] * 20
        c = saida_sombra.criterio_falhar_cedo(linhas)
        self.assertFalse(c["sai"])
        self.assertIn("limite inferior", c["motivo"])

    def test_wilson(self):
        self.assertAlmostEqual(saida_sombra.wilson_inferior(28, 32), 0.719, places=2)
        self.assertEqual(saida_sombra.wilson_inferior(0, 0), 0.0)


class Vagas(unittest.TestCase):
    def test_sugestao(self):
        self.assertEqual(vagas_sombra.sugerir(12, 3, 4.2), 2)   # 12 CPUs, 5 por vaga: 2
        self.assertEqual(vagas_sombra.sugerir(32, 3, 4.2), 3)   # o teto do vvbuilder.json
        self.assertEqual(vagas_sombra.sugerir(4, 3, 8.0), 1)    # nunca abaixo de uma
        self.assertEqual(vagas_sombra.sugerir(12, 3, None), 3)  # sem curva, concorda com a regra

    def test_medir(self):
        rs = [{"gates": {"tests": {"grupos": {"pesado": {"segundos": 600, "espera_vaga": 120}}}}},
              {"gates": {"tests": {"grupos": {"pesado": {"segundos": 500}, "leve": {"segundos": 5}}}}},
              {"gates": {"tests": {"grupos": {"pesado": {"segundos": 9, "reaproveitado": 3}}}}}]
        m = vagas_sombra.medir(rs, "pesado")
        self.assertEqual(m["rodadas"], 2)
        self.assertEqual(m["espera_max_s"], 120.0)
        self.assertIsNone(vagas_sombra.medir(rs, "outro"))

    def test_fila_e_vagas_ficam_em_sombra(self):
        c = saida_sombra.criterio_sem_resultado("vagas", 40)
        self.assertFalse(c["sai"])
        self.assertIn("não é medido", c["motivo"])


def _sai(ponto, projeto):
    if ponto == "recursos":
        return {"ponto": ponto, "n": 40, "sai": True, "rebaixa": False, "motivo": "40 rodadas, erro mediano 12%"}
    return saida_sombra.criterio_sem_resultado(ponto, 3)


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class Escada(unittest.TestCase):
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
        from app import decisoes, nucleo_fluxo, observability
        db.script(observability.SCHEMA)
        db.script(nucleo.SCHEMA)
        db.script(decisoes.SCHEMA)
        nucleo_fluxo.init() if hasattr(nucleo_fluxo, "init") else None
        nucleo._cache.clear()
        nucleo_decisoes._cache.clear()
        self.db = db

    def tick(self, criterio=_sai, modo="auto"):
        return nucleo_decisoes.tick_projetos(nucleo.degraus(), nucleo.mudar, modo, criterio=criterio, projetos=[7])

    def test_primeira_subida_espera_o_victor(self):
        self.assertEqual(self.tick(), 0)
        d = nucleo.degraus()
        self.assertEqual(d["decisao:recursos@7"]["degrau"], "sombra")
        self.assertEqual(d["decisao:recursos@7"]["evidencia"]["aguarda"], "aprovar")
        self.assertEqual(d["decisao:vagas@7"]["degrau"], "sombra")
        self.assertFalse(nucleo_decisoes.age_no_projeto("recursos", 7))
        cartao = next(c for c in nucleo.cartoes() if c["alvo"] == "decisao:recursos@7")
        self.assertIn("aprovar", cartao["acoes"])

        nucleo.pedir(nucleo.PedidoInput(alvo="decisao:recursos", acao="aprovar", texto="pode"))
        self.assertEqual(self.tick(), 1)
        self.assertEqual(nucleo.degraus()["decisao:recursos@7"]["degrau"], "guarda")
        self.assertTrue(nucleo_decisoes.age_no_projeto("recursos", 7))
        self.assertFalse(nucleo_decisoes.age_no_projeto("recursos", 8))

    def test_sombra_do_nucleo_so_propoe(self):
        nucleo.pedir(nucleo.PedidoInput(alvo="decisao:recursos@7", acao="aprovar"))
        self.assertEqual(self.tick(modo="sombra"), 0)
        self.assertEqual(nucleo.degraus()["decisao:recursos@7"]["degrau"], "sombra")

    def test_rebaixa_volta_sozinho(self):
        nucleo.mudar("decisao:recursos@7", "guarda", "teste")
        ruim = lambda p, j: {"ponto": p, "n": 40, "sai": False, "rebaixa": p == "recursos", "motivo": "erro mediano 60%"}  # noqa: E731
        self.assertEqual(self.tick(criterio=ruim), 1)
        self.assertEqual(nucleo.degraus()["decisao:recursos@7"]["degrau"], "sombra")

    def test_aprovar_so_em_ponto_de_decisao(self):
        from fastapi import HTTPException
        with self.assertRaises(HTTPException):
            nucleo.pedir(nucleo.PedidoInput(alvo="mecanismo:compactar", acao="aprovar"))

    def test_criterio_do_banco(self):
        from app import decisoes
        for x in rodadas(35, ruido=0.15):
            did = decisoes.registrar("recursos", "4", regra="4", modelo="6", projeto=7, repo="dw3")
            decisoes.fechar(did, x, None)
        c = saida_sombra.criterio("recursos", 7)
        self.assertEqual(c["n"], 35)
        self.assertTrue(c["sai"], c["motivo"])
        self.assertEqual(saida_sombra.projetos(), [7])
        self.assertEqual(saida_sombra.api_saida(projeto=7)["projetos"][0]["pontos"][1]["ponto"], "falhar_cedo")

    def test_vagas_no_tick(self):
        db = self.db
        db.q("INSERT INTO workers (name, last_seen, info) VALUES ('w1', now(), %s)", db.j({"carga": {"cpus": 12}}))
        j = db.one("INSERT INTO jobs (title, issue, repo, agent, status, ticket) VALUES ('t', 'i', 'dw3', 'a', 'running', %s) RETURNING id",
                   db.j({"projeto": 7}))["id"]
        db.q("INSERT INTO tasks (job_id, key, step, payload, status, worker) VALUES (%s, 'gates-0', 'gates', '{}', 'running', 'w1')", j)
        grupos = lambda repo: {"pesado": 3}  # noqa: E731
        curvas = lambda repo: {"pesado": {"c_eff": 4.2}}  # noqa: E731
        self.assertEqual(vagas_sombra.tick(grupos, curvas), 1)
        self.assertEqual(vagas_sombra.tick(grupos, curvas), 0)  # o mesmo estado não grava de novo
        d = db.one("SELECT * FROM decisoes WHERE ponto = 'vagas'")
        self.assertEqual((d["escolha"], d["escolha_regra"], d["escolha_modelo"], d["projeto"]), ("3", "3", "2", 7))
        self.assertEqual(d["contexto"]["cpus_maquina"], 12)
        self.assertIsNone(vagas_sombra.fechar({"id": d["id"], "contexto": d["contexto"], "repo": "dw3"}))  # a janela não passou


if __name__ == "__main__":
    unittest.main()
