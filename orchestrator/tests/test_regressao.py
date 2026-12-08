"""O alarme de regressão de tokens (regressao.py) e o ocioso rápido para o catálogo caro (nucleo_mcp.minimo).

    cd orchestrator && python3 -m unittest tests.test_regressao
"""

from __future__ import annotations

import json
import os
import unittest
from unittest import mock

from app import nucleo_mcp, regressao

REA = {"mcp": "rea", "chamadas": 0, "bytes_saida": 305_000}
VVPOST = {"mcp": "vvpost", "chamadas": 3, "bytes_saida": 40_000}


def linha(passo: str, tokens: int, novo: bool, mcps=None, repo="d/dw3") -> dict:
    return {"repo": repo, "passo": passo, "tokens": tokens, "novo": novo, "mcps": mcps}


# O caso do 07/11: o plan de 0,2 M para 2,4 M, com o REA em toda execução nova e em nenhuma antes.
# Da mais nova para a mais velha, como a consulta devolve.
DW3 = [*(linha("plan", 2_400_000 + i, True, [VVPOST, REA]) for i in range(7)),
       *(linha("plan", 200_000 + i, True, [VVPOST]) for i in range(10)),
       *(linha("plan", 200_000 + i, False, [VVPOST]) for i in range(30)),
       *(linha("code", 1_000_000, True) for _ in range(6)), *(linha("code", 900_000, False) for _ in range(20)),
       *(linha("fix", 900_000, True) for _ in range(9)), *(linha("fix", 100, False) for _ in range(3))]


class Comparar(unittest.TestCase):
    def test_o_caso_do_rea_acusa_o_plan_e_aponta_o_rea(self):
        comps = {c["passo"]: c for c in regressao.comparar(DW3)}
        plan = comps["plan"]
        self.assertTrue(plan["alarme"])
        self.assertEqual(plan["fator"], 12.0)
        self.assertEqual(plan["suspeitos"][0]["mcp"], "rea")
        self.assertEqual(plan["suspeitos"][0]["tokens_catalogo"], 76_250)
        self.assertEqual([s["mcp"] for s in plan["suspeitos"]], ["rea"])  # o VVPost não mudou
        self.assertFalse(comps["code"]["alarme"])  # 1,1×: ruído
        self.assertNotIn("fix", comps)  # base com menos de MIN_N execuções: sem comparação
        t = regressao.texto(plan)
        self.assertIn("passo plan", t)
        self.assertEqual((plan["n"], plan["n_base"]), (regressao.RECENTE_N, 39))
        self.assertIn("2,4 M", t)
        self.assertIn("o MCP rea", t)

    def test_o_repositorio_lento_entra_pela_janela_de_execucoes(self):
        # um job por dia: as 5 execuções mais novas espalhadas por dois dias ainda são a recente
        rows = [*(linha("plan", 2_000_000, True, [REA]) for _ in range(5)), *(linha("plan", 200_000, False) for _ in range(5))]
        c = regressao.comparar(rows)[0]
        self.assertEqual((c["n"], c["n_base"], c["alarme"]), (5, 5, True))
        # a recente para nas RECENTE_N mais novas: o resto vai para a base, mesmo dentro das horas
        rows = [linha("plan", 1, True) for _ in range(regressao.RECENTE_N + 5)]
        self.assertEqual(regressao.comparar(rows)[0]["n"], regressao.RECENTE_N)

    def test_sem_mcp_que_explique_diz_onde_olhar(self):
        rows = [*(linha("code", 500_000, True) for _ in range(5)), *(linha("code", 100_000, False) for _ in range(5))]
        c = regressao.comparar(rows)[0]
        self.assertEqual(c["suspeitos"], [])
        self.assertIn("Nenhum MCP explica", regressao.texto(c))

    def test_acusa_uma_vez_por_janela(self):
        regressao._avisados.clear()
        with mock.patch.object(regressao.db, "log") as log:
            self.assertEqual(regressao.tick(DW3, agora=1000.0), 1)
            self.assertEqual(regressao.tick(DW3, agora=2000.0), 0)
            self.assertEqual(regressao.tick(DW3, agora=1000.0 + regressao.REPETIR_H * 3600), 1)
        self.assertEqual(log.call_args.args[0], "regressao")
        self.assertEqual(log.call_args.args[2], "warn")

    def test_erro_na_consulta_nao_derruba(self):
        with mock.patch.object(regressao, "linhas", side_effect=RuntimeError("sem banco")), mock.patch.object(regressao.db, "log"):
            self.assertEqual(regressao.tick(), 0)


class OciosoRapido(unittest.TestCase):
    def test_o_catalogo_caro_sai_com_menos_execucoes(self):
        self.assertEqual(nucleo_mcp.minimo(None), nucleo_mcp.MIN_AMOSTRAS)
        self.assertEqual(nucleo_mcp.minimo(2000), nucleo_mcp.MIN_AMOSTRAS)
        self.assertEqual(nucleo_mcp.minimo(76_000), nucleo_mcp.MIN_RAPIDO)
        self.assertEqual(nucleo_mcp.minimo(16_000), 10)

    def test_o_rea_sai_do_repositorio_com_cinco_execucoes_sem_chamada(self):
        medidas = [{**REA, "repo": "d/dw3"} for _ in range(nucleo_mcp.MIN_RAPIDO)]
        self.assertIn(("rea", "d/dw3"), nucleo_mcp.ociosos_por_repo(medidas))
        r = nucleo_mcp.resumo(medidas)["rea"]
        self.assertTrue(nucleo_mcp.decidir("rea", r)["ocioso"])  # o painel conta a mesma história que o núcleo
        barato = [{"mcp": "web", "chamadas": 0, "bytes_saida": 4000, "repo": "d/dw3"} for _ in range(nucleo_mcp.MIN_RAPIDO)]
        self.assertNotIn(("web", "d/dw3"), nucleo_mcp.ociosos_por_repo(barato))


@unittest.skipUnless(os.environ.get("VVBUILDER_TEST_DB"), "defina VVBUILDER_TEST_DB com um Postgres vazio")
class NoBanco(unittest.TestCase):
    def setUp(self):
        from tests.test_ficha import NoBanco as Base
        Base.setUp(self)
        self.db = regressao.db

    def test_le_as_execucoes_com_o_passo_e_os_mcps(self):
        job = self.db.one("""INSERT INTO jobs (title, issue, repo, agent, status) VALUES ('t', 'i', 'd/dw3', 'opencode', 'running')
                             RETURNING id""")["id"]
        task = self.db.one("""INSERT INTO tasks (job_id, key, step, status, payload, result) VALUES (%s, 'plan', 'plan', 'done', '{}', %s::jsonb)
                              RETURNING id""", job, json.dumps({"mcps_medidos": [REA]}))["id"]
        for i in range(regressao.MIN_N):
            self.db.q("""INSERT INTO agent_runs (job_id, task_id, step, agent, input_tokens, cache_read_tokens, created_at)
                         VALUES (%s, %s, 'plan', 'opencode', 1000, 2400000, now())""", job, task)
            self.db.q("""INSERT INTO agent_runs (job_id, step, agent, input_tokens, created_at)
                         VALUES (%s, 'plan-1', 'opencode', 200000, now() - interval '3 days')""", job)
        c = regressao.comparar(regressao.linhas())[0]
        self.assertEqual((c["repo"], c["passo"], c["n"], c["n_base"]), ("d/dw3", "plan", regressao.MIN_N, regressao.MIN_N))
        self.assertTrue(c["alarme"])
        self.assertEqual(c["suspeitos"][0]["mcp"], "rea")


if __name__ == "__main__":
    unittest.main()
