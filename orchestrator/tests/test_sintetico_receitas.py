"""O catálogo de receitas da esteira no benchmark sintético (sintetico_receitas.py): a tabela receita × tipo, a poda por
não regressão em valor e em qualidade, o mapa por tipo (D11) e o arrependimento entre misturas. Sem banco:

    cd orchestrator && python3 -m unittest tests.test_sintetico_receitas
"""

import contextlib
import io
import json
import unittest
from dataclasses import replace

from app import sintetico as sn
from app import sintetico_receitas as sr


class Catalogo(unittest.TestCase):
    def test_hoje_e_a_receita_padrao_e_os_nomes_batem(self):
        self.assertIs(sr.CATALOGO["hoje"], sn.HOJE)
        for nome, r in sr.CATALOGO.items():
            self.assertEqual(nome, r.nome)
        self.assertGreaterEqual(len(sr.CATALOGO), 8)

    def test_mapa_do_fluxo_mede_antes_e_destrava_quem_precisa_medir(self):
        t = next(t for t in sn.tarefas("dw3", 200, 2) if t.tipo.id == "Z3" and t.dificuldade == "media")
        sem = sn.simular_tarefa(t, sn.HOJE, sn.regra, 2)
        com = sn.simular_tarefa(t, sr.CATALOGO["mapa_fluxo"], sn.regra, 2)
        self.assertLessEqual(com["rodadas"], sem["rodadas"])

    def test_evidencia_antes_pula_o_gate_que_ia_falhar(self):
        t = next(t for t in sn.tarefas("dw3", 200, 2) if t.tipo.id == "Z5")
        sem = sn.simular_tarefa(t, sn.HOJE, sn.regra, 2)
        com = sn.simular_tarefa(t, sr.CATALOGO["evidencia_antes"], sn.regra, 2)
        self.assertLess(com["gates"], sem["gates"])  # as rodadas são as mesmas, os gates rodados não

    def test_revisor_junto_gasta_token_e_nao_relogio(self):
        t = next(t for t in sn.tarefas("operador", 100, 1) if t.tipo.id == "Z1")
        sem = sn.simular_tarefa(t, sn.HOJE, sn.regra, 1)
        com = sn.simular_tarefa(t, sr.CATALOGO["revisor_junto"], sn.regra, 1)
        self.assertLess(com["minutos"], sem["minutos"])
        self.assertGreaterEqual(com["usd"], sem["usd"] - 1e-9)


class Tabela(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = sr.rodar("uniforme", "sombra", 120, 2)

    def test_hoje_nunca_e_candidata_e_a_poda_cobra_qualidade(self):
        rs = self.r["receitas"]
        self.assertFalse(rs["hoje"]["candidata"])
        curtos = rs["fixes_curtos"]
        self.assertLess(curtos["acertou"], rs["hoje"]["acertou"])  # desiste cedo: entrega menos
        self.assertFalse(curtos["candidata"])                      # e por isso não é candidata, mesmo valendo mais
        self.assertTrue(set(curtos["perde_em"]))

    def test_compactar_300k_nao_regride_e_ganha(self):
        c = self.r["receitas"]["compactar_300k"]
        self.assertTrue(c["candidata"], c["perde_em"])

    def test_sessao_nova_toda_rodada_perde_entrega(self):
        # O compactar de antes (e o de 60K, que dispara em toda rodada): barato, mas a sessão nova acerta menos (DW3, 10/11).
        rs = self.r["receitas"]
        for nome in ("compactar", "compactar_60k"):
            self.assertFalse(rs[nome]["candidata"])
            self.assertLess(rs[nome]["acertou"], rs["compactar_300k"]["acertou"])
            self.assertLess(rs[nome]["valor"], rs["compactar_300k"]["valor"])
        self.assertIn(self.r["uma_para_tudo"], [n for n, a in self.r["receitas"].items() if a["candidata"]])

    def test_mapa_por_tipo_cobre_todo_tipo_e_so_com_qualidade(self):
        hoje = self.r["receitas"]["hoje"]["acerto_por_tipo"]
        for z, nome in self.r["melhor_por_tipo"].items():
            self.assertIn(nome, self.r["receitas"])
            self.assertGreaterEqual(self.r["receitas"][nome]["acerto_por_tipo"][z], hoje[z] - sr.EPSILON)
        self.assertEqual(set(self.r["melhor_por_tipo"]), set(hoje))
        self.assertGreaterEqual(self.r["ganho_d11"], -1e-9)  # escolher por tipo nunca perde da receita única

    def test_arrependimento_e_adversaria(self):
        outro = sr.rodar("operador", "sombra", 120, 2)
        arr = sr.arrependimento([self.r, outro])
        self.assertIn(arr["robusta"], sr.CATALOGO)
        self.assertIn(arr["adversaria"], ("uniforme", "operador"))
        for a in arr["receitas"].values():
            self.assertGreaterEqual(min(a["por_mistura"].values()), -1e-9)
        self.assertEqual(arr["receitas"][arr["robusta"]]["maximo"], min(a["maximo"] for a in arr["receitas"].values()))

    def test_esteiras_novas_com_prior_mexem_so_na_receita_delas(self):
        lote = sn.tarefas("uniforme", 80, 0)  # com o marco (Z9), que o gate_uma_passada pede
        hoje = [sn.simular_tarefa(t, sn.HOJE, sn.regra, 0)["valor"] for t in lote]
        for nome in ("auditor_da_prova", "criterio_no_plano", "escalar_modelo", "descobrir", "fatos_projeto", "fix_exige_diff",
                     "gate_uma_passada", "explorador", "memoria_itens", "nota_viva"):
            rec = sr.CATALOGO[nome]
            outro = [sn.simular_tarefa(t, rec, sn.regra, 0)["valor"] for t in lote]
            self.assertNotEqual(outro, hoje, nome)
        self.assertEqual(hoje, [sn.simular_tarefa(t, sn.HOJE, sn.regra, 0)["valor"] for t in lote])
        passos = {p["passo"] for t in lote for p in sn.simular_tarefa(t, sr.CATALOGO["descobrir"], sn.regra, 0)["passos"]}
        self.assertIn("descobrir", passos)

    def test_catalogo_proprio_e_cli(self):
        pequeno = {"hoje": sn.HOJE, "x": replace(sn.HOJE, nome="x", compactar=True)}
        r = sr.rodar("operador", "regra", 30, 1, catalogo=pequeno)
        self.assertEqual(set(r["receitas"]), {"hoje", "x"})
        self.assertIn("poda", sr.tabela(r))
        with contextlib.redirect_stdout(io.StringIO()) as saida:
            self.assertEqual(sr.main(["--mistura", "operador", "--tarefas", "20", "--sementes", "1", "--json"]), 0)
        # O redirect_stdout vale para o processo: uma thread de outro teste (o "[registro] ..." do benchmark) pode
        # escrever antes do JSON. Só as linhas de log saem; o JSON começa na primeira linha com "{".
        linhas = saida.getvalue().splitlines()
        texto = "\n".join(linhas[next(i for i, l in enumerate(linhas) if l.startswith("{")):])
        self.assertEqual(json.loads(texto)["misturas"][0]["mistura"], "operador")
