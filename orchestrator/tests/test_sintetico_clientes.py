"""N clientes na mesma infra no benchmark sintético (sintetico_clientes.py) e a busca da topologia (sintetico_busca.py).
Sem banco:

    cd orchestrator && python3 -m unittest tests.test_sintetico_clientes
"""

import json
import subprocess
import sys
import unittest
from pathlib import Path

from app import alocacao as al
from app import alocacao_replay as rp
from app import sintetico as sn
from app import sintetico_busca as sb
from app import sintetico_clientes as sc


class Trilhas(unittest.TestCase):
    def test_trilha_e_a_tarefa_decidida_pelo_automato(self):
        ts = sc.trilhas("dw3", 3, "c", [0.0, 10.0, 20.0], semente=1)
        self.assertEqual([t.chegada for t in ts], [0.0, 10.0, 20.0])
        for t in ts:
            self.assertTrue(t.passos)
            self.assertIn("acertou", t.resultado)
            self.assertTrue(any(p["gates"] for p in t.passos))

    def test_bloco_unico_reproduz_o_simulador_da_alocacao(self):
        """Uma trilha de um passo só de gates é o Item do alocacao_replay: o build da GPU do DW3 em -j 2 com a fila vazia
        dura o mesmo nos dois simuladores."""
        item = rp.cenarios()[3].itens[0]  # dw3_j2
        passo = {"passo": "gates", "min": 0.0, "usd": 0.0, "gates": (item.serial, item.paralelo, item.c_eff, 2)}
        t = sc.Trilha("g", "dw3", 0.0, [passo], {"acertou": True, "errada": False, "usd": 0.0})
        m = sc.simular(sc.Cenario("um", 12, [t]), "hoje")
        esperado = rp.simular(rp.cenarios()[3], "hoje")["makespan_min"]
        self.assertAlmostEqual(m["makespan_min"], esperado + sn.DURACAO_MIN["gates_fixo"], delta=1.0)


class Cenarios(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = sc.rodar()

    def test_cenarios_de_referencia_e_deterministicos(self):
        self.assertEqual(set(self.r), {"rajada_vs_constante", "4_clientes", "8_clientes", "valor_alto", "desbloqueador", "dw3_sozinho"})
        self.assertEqual(json.dumps(self.r, sort_keys=True), json.dumps(sc.rodar(), sort_keys=True))

    def test_proposta_ganha_da_fila_de_hoje_e_e_justa(self):
        for nome, res in self.r.items():
            self.assertGreater(res["proposta"]["valor"], res["hoje"]["valor"], nome)
            self.assertLessEqual(res["proposta"]["makespan_min"], res["hoje"]["makespan_min"], nome)
            self.assertTrue(res["proposta"]["justo"], nome)
            self.assertGreaterEqual(res["proposta"]["piso_minimo"], 0.95, nome)

    def test_a_fila_de_hoje_fura_o_piso_do_constante(self):
        hoje = self.r["rajada_vs_constante"]["hoje"]
        self.assertFalse(hoje["justo"])
        self.assertGreater(hoje["clientes"]["constante"]["espera_p95_min"], 60)
        self.assertLess(self.r["rajada_vs_constante"]["proposta"]["clientes"]["constante"]["espera_p95_min"], 10)

    def test_uma_vaga_de_gates_segura_o_dw3(self):
        res = self.r["dw3_sozinho"]
        self.assertGreater(res["hoje"]["clientes"]["dw3"]["espera_p95_min"], res["proposta"]["clientes"]["dw3"]["espera_p95_min"])

    def test_tabela_e_cli(self):
        self.assertIn("piso mín", sc.tabela(self.r))
        # Num processo à parte: o stdout deste é global, e uma thread de outro teste que ainda loga (db.log imprime
        # "[fonte] texto") entrava no meio do JSON capturado (CI do community, 08/12).
        r = subprocess.run([sys.executable, "-m", "app.sintetico_clientes", "--json"], cwd=Path(__file__).resolve().parents[1],
                           capture_output=True, text=True, timeout=300)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        self.assertIn("rajada_vs_constante", json.loads(r.stdout))


class Busca(unittest.TestCase):
    def test_hipercubo_latino_cobre_as_faixas_e_comeca_em_hoje(self):
        cs = sb.amostrar(9, ("hoje", "compactar"), 3)
        self.assertEqual(cs[0], {"receita": "hoje", **{p: getattr(al.Params(), p) for p in sb.ESPACO}})
        for p, (lo, hi) in sb.ESPACO.items():
            vs = sorted(c[p] for c in cs[1:])
            self.assertTrue(lo <= vs[0] and vs[-1] <= hi)
            # uma amostra por faixa: as 8 ficam em 8 faixas diferentes
            faixas = {int((v - lo) / (hi - lo) * 8 - 1e-9) for v in vs}
            self.assertEqual(len(faixas), 8)
        self.assertEqual(cs, sb.amostrar(9, ("hoje", "compactar"), 3))

    def test_halving_pareto_e_sensibilidade(self):
        r = sb.rodar(8, ("hoje", "compactar"), rodadas=(1, 2))
        self.assertEqual(r["rodadas"], [1, 2])
        self.assertEqual(len(r["historico"][0]), 8)
        self.assertLessEqual(len(r["historico"][-1]), 2)
        self.assertTrue(r["pareto"])
        for a in r["pareto"]:
            self.assertTrue(a["justo"])
        self.assertEqual(r["hoje"]["sementes"], 2)
        self.assertEqual(set(r["sensibilidade"]), set(sb.ESPACO))
        self.assertIn("fronteira de Pareto", sb.tabela(r))

    def test_api_devolve_as_tres_tabelas(self):
        r = sb.api_sintetico(tarefas=20, sementes=1)
        self.assertEqual(set(r), {"politicas", "receitas", "clientes"})
        self.assertEqual(len(r["politicas"]), len(sn.MISTURAS))
