"""Os gargalos da esteira (gargalos.py): fila, serviço, paralelo, ocupação, retrabalho, o gargalo, as recomendações e os
três eixos por repositório. Sem banco:

    cd orchestrator && python3 -m unittest discover tests
"""

import unittest

from app import gargalos as g

H = 3600


def t(step, key, criado, inicio, fim, status="done"):
    return {"step": step, "key": key, "status": status, "criado": criado, "inicio": inicio, "fim": fim}


class Pico(unittest.TestCase):
    def test_conta_o_maior_numero_de_abertos(self):
        self.assertEqual(g.pico([(0, 10), (5, 15), (12, 20)]), 2)
        self.assertEqual(g.pico([(0, 10), (10, 20)]), 1)
        self.assertEqual(g.pico([]), 0)


class PorPasso(unittest.TestCase):
    TASKS = [t("code", "code", 0, 10, 1000), t("gates", "gates-1", 1000, 2 * H, 2 * H + 600),
             t("fix", "fix-1", 3 * H, 3 * H + 5, 3 * H + 300), t("gates", "gates-2", 3 * H + 300, 4 * H, 4 * H + 600),
             t("gates", "gates-1", 0, 2 * H, 2 * H + 600, status="failed")]

    def test_fila_servico_paralelo_e_retrabalho(self):
        ps = {p["passo"]: p for p in g.por_passo(self.TASKS, 7 * 86400)}
        gates = ps["gates"]
        self.assertEqual(gates["passos"], 3)
        self.assertEqual(gates["falhas"], 1)
        self.assertEqual(gates["paralelo"], 2)
        self.assertGreater(gates["fila_h"], 4)
        # gates-2 (depois da correção) é retrabalho: 600 de 1800 s.
        self.assertAlmostEqual(gates["retrabalho"], 0.333, places=3)
        self.assertEqual(ps["fix"]["retrabalho"], 1.0)
        self.assertEqual(ps["code"]["retrabalho"], 0.0)
        # Ordenado pela fila: o gates vem primeiro.
        self.assertEqual(g.por_passo(self.TASKS, 7 * 86400)[0]["passo"], "gates")

    def test_o_que_ainda_espera_conta_ate_agora(self):
        ps = g.por_passo([t("gates", "gates-1", 0, None, None, status="queued")], 86400, agora=2 * H)
        self.assertEqual(ps[0]["na_fila"], 1)
        self.assertEqual(ps[0]["fila_h"], 2.0)


class Gargalo(unittest.TestCase):
    def test_fila_vence_servico(self):
        passos = g.por_passo(PorPasso.TASKS, 7 * 86400)
        x = g.gargalo(passos)
        self.assertEqual((x["tipo"], x["passo"]), ("fila", "gates"))

    def test_sem_fila_o_que_mais_ocupa(self):
        passos = g.por_passo([t("code", "code", 0, 1, 3 * H), t("gates", "gates-1", 0, 1, 600)], 86400)
        x = g.gargalo(passos)
        self.assertEqual((x["tipo"], x["passo"]), ("servico", "code"))
        self.assertEqual(g.gargalo([])["tipo"], "nenhum")


class Recomendacoes(unittest.TestCase):
    def passos(self):
        return g.por_passo(PorPasso.TASKS, 7 * 86400)

    def test_fila_com_maquina_folgada_pede_vagas_e_cheia_pede_maquina(self):
        ps = self.passos()
        self.assertEqual(g.recomendacoes(ps, g.gargalo(ps), 0.3)[0]["regulador"], "vagas")
        self.assertEqual(g.recomendacoes(ps, g.gargalo(ps), 0.95)[0]["regulador"], "maquinas")

    def test_gates_ocupado_pede_cpus_e_retrabalho_pede_autoajuste(self):
        ps = g.por_passo([t("gates", "gates-1", 0, 0, 0.9 * 86400), t("fix", "fix-1", 0, 0, 100)], 86400)
        regs = {r["regulador"] for r in g.recomendacoes(ps, g.gargalo(ps), None)}
        self.assertIn("cpus", regs)
        self.assertIn("autoajuste", regs)

    def test_carga_media_do_heartbeat(self):
        ws = [{"info": {"carga": {"load1": 6, "cpus": 12}}}, {"info": {"carga": {"load1": 2, "cpus": 2}}}, {"info": {}}]
        self.assertEqual(g.carga_das_maquinas(ws), 0.75)
        self.assertIsNone(g.carga_das_maquinas([]))


class PorRepo(unittest.TestCase):
    def test_qualidade_custo_e_tempo(self):
        jobs = [{"repo": "a", "status": "delivered", "entregue": True, "custo": 1.0, "lead_s": 100.0},
                {"repo": "a", "status": "gates_failed", "entregue": False, "custo": 0.5, "lead_s": 50.0},
                {"repo": "a", "status": "running", "entregue": False, "custo": 0.5, "lead_s": None},
                {"repo": "b", "status": "cancelled", "entregue": False, "custo": 0.0, "lead_s": None}]
        rs = {r["repo"]: r for r in g.por_repo(jobs)}
        self.assertEqual(rs["a"]["qualidade"], 0.5)
        self.assertEqual(rs["a"]["custo_por_entrega"], 2.0)
        self.assertEqual(rs["a"]["lead_p50_s"], 100.0)
        self.assertIsNone(rs["b"]["qualidade"])


if __name__ == "__main__":
    unittest.main()
