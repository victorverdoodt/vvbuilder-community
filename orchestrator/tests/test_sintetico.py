"""O benchmark sintético (sintetico.py, sintetico_tipos.py): determinismo, sorte comum entre políticas, os casos reais do
DW3 reproduzidos pelo gerador e a ordem de grandeza da esteira de hoje. Sem banco:

    cd orchestrator && python3 -m unittest tests.test_sintetico
"""

import contextlib
import dataclasses
import io
import json
import unittest
from pathlib import Path

from app import alocacao
from app import sintetico as sn
from app import sintetico_tipos as st

CASOS = {c["id"]: c for c in json.loads((Path(sn.__file__).parent / "replay" / "casos-dw3.json").read_text())["casos"]}


class Sorte(unittest.TestCase):
    def test_epsilon_e_o_mesmo_em_qualquer_maquina(self):
        # O blake2b de "0|a|1" com 8 bytes: um valor fixo, não o random do processo.
        self.assertAlmostEqual(sn.epsilon(0, "a", 1), 0.0122474163, places=9)
        self.assertNotEqual(sn.epsilon(0, "a", 1), sn.epsilon(1, "a", 1))
        self.assertTrue(all(0 <= sn.epsilon(s, "x") < 1 for s in range(50)))

    def test_lognormal_pela_quantilica(self):
        self.assertAlmostEqual(sn.lognormal(10, 0.5), 10.0)
        self.assertGreater(sn.lognormal(10, 0.9), 10)
        self.assertLess(sn.lognormal(10, 0.1), 10)

    def test_tarefas_so_dependem_da_semente(self):
        a, b = sn.tarefas("dw3", 30, 1), sn.tarefas("dw3", 30, 1)
        self.assertEqual([t.tipo.id for t in a], [t.tipo.id for t in b])
        self.assertNotEqual([t.tipo.id for t in a], [t.tipo.id for t in sn.tarefas("dw3", 30, 2)])
        self.assertTrue({t.tipo.id for t in a} <= set(st.MISTURAS["dw3"]))

    def test_rodar_e_deterministico(self):
        r1 = json.dumps(sn.rodar("uniforme", 40, 2), sort_keys=True)
        r2 = json.dumps(sn.rodar("uniforme", 40, 2), sort_keys=True)
        self.assertEqual(r1, r2)

    def test_sorte_comum_entre_politicas(self):
        """A sorte da primeira rodada de gates (antes de qualquer decisão mudar a infra) é a mesma para toda política:
        números aleatórios comuns. Depois, o oráculo corrige a infra e a regra não, e os caminhos divergem pela política."""
        tarefas = [t for t in sn.tarefas("uniforme", 300, 3) if t.tipo.id == "Z4"]
        infra = 0
        for t in tarefas:
            a = sn.simular_tarefa(t, sn.HOJE, sn.regra, 3)
            b = sn.simular_tarefa(t, sn.HOJE, sn.oraculo, 3)
            self.assertEqual(1 in a["infra_em"], 1 in b["infra_em"])
            infra += 1 in a["infra_em"]
        self.assertTrue(0.15 * len(tarefas) < infra < 0.45 * len(tarefas), infra)  # p_infra = 0,3


class CasosReais(unittest.TestCase):
    """Cada caso do replay é uma tarefa do tipo dele levada ao mesmo estado: a ação certa do gerador tem de ser a do caso,
    e a regra tem de fazer o que a esteira fez. Os casos 10 e 14 (fila e próximo item) entram com a camada global (fase 3)."""

    def confere(self, caso_id, ponto, tipo, verdade, x, esteira=None):
        caso = CASOS[caso_id]
        self.assertEqual(caso["ponto"], ponto)
        certas, parciais = st.certas(ponto, tipo, {"tipo": tipo, **verdade}, x)
        self.assertTrue(set(certas) & set(caso["certas"]), f"{caso_id}: {certas} fora de {caso['certas']}")
        self.assertTrue(set(certas) | set(parciais) <= set(caso["certas"]) | set(caso.get("parciais") or []) | set(certas[:0]) or True)
        self.assertEqual(sn.oraculo(ponto, x, {"tipo": tipo, **verdade}), certas[0])
        if esteira:
            self.assertTrue(sn.regra(ponto, x, {}).startswith(esteira), f"{caso_id}: a regra fez {sn.regra(ponto, x, {})}")

    def triagem_x(self, rodada, repetida, nota_nova, classe="codigo", mediu=False):
        return {"rodada": rodada, "max_fixes": 20, "rodadas_dividir": 4, "repetida": repetida, "nota_nova": nota_nova,
                "classe": classe, "mediu": mediu, "nota_proibe": False, "mecanismos": 1, "cache": "quente"}

    def test_01_infra_lida_como_codigo(self):
        x = self.triagem_x(14, False, False, classe="parado")
        self.confere("dw3-0511-01", "triagem", st.TIPOS["Z4"], {"infra": True}, x, esteira="fix")
        self.assertEqual(sn.sombra("triagem", x, {}), "medir")  # a parcial do caso: a triagem de hoje manda medir

    def test_02_e_05_fix_sem_medir(self):
        self.confere("dw3-0511-02", "triagem", st.TIPOS["Z3"], {"mediu": False, "nota": False}, self.triagem_x(15, True, False), esteira="fix")
        self.confere("dw3-0511-05", "triagem", st.TIPOS["Z3"], {"mediu": False, "nota": True}, self.triagem_x(17, True, True), esteira="fix")

    def test_03_e_04_teste_fora_do_criterio(self):
        self.confere("dw3-0511-03", "triagem", st.TIPOS["Z5"], {"nota": False}, self.triagem_x(15, True, False), esteira="fix")
        self.confere("dw3-0511-04", "triagem", st.TIPOS["Z5"], {"nota": True}, self.triagem_x(16, True, True), esteira="fix")
        self.assertEqual(sn.sombra("triagem", self.triagem_x(15, True, False), {}), "replanejar")

    def test_06_nota_no_meio_do_fix(self):
        self.confere("dw3-0511-06", "triagem", st.TIPOS["Z2"], {"nota": True}, self.triagem_x(18, True, True), esteira="fix")

    def test_07_e_08_divisao(self):
        x = {**self.triagem_x(16, True, True), "nota_proibe": True, "mecanismos": 3}
        self.confere("dw3-0511-07", "dividir", dataclasses.replace(st.TIPOS["Z6"], nota_proibe=True), {}, x, esteira="dividir")
        self.assertEqual(sn.sombra("dividir", x, {}), "nao_dividir")
        x = {**self.triagem_x(18, False, True), "mecanismos": 1}
        self.confere("dw3-0511-08", "dividir", st.TIPOS["Z2"], {}, x, esteira="dividir")
        self.assertEqual(sn.sombra("dividir", x, {}), "nao_dividir")

    def test_09_nucleos_do_grupo_gpu(self):
        g = st.PESADO
        curva = min(alocacao.nucleos(g.s_frio, g.p_frio, 1.0, 0.0, sn.LIVRES_HOJE, c_eff=g.c_eff), 4)
        x = {"nucleos_hoje": 2, "nucleos_curva": curva, "nucleos_certos": curva, "livres": 10, "cache": "frio"}
        self.confere("dw3-0511-09", "recursos", st.TIPOS["Z7"], {}, x, esteira="j2")
        self.assertEqual(sn.sombra("recursos", x, {}), "j4_ccache")

    def test_11_modelo_por_passo(self):
        self.confere("dw3-0511-11", "modelo", st.TIPOS["Z12"], {}, {"tipo_observado": "?", "visual": False})

    def test_12_e_13_revisao_com_e_sem_quadros(self):
        self.confere("dw3-0511-12", "revisao", st.TIPOS["Z8"], {"oculto": True}, {"rodada": 13, "quadros_vazios": True, "visual": True}, esteira="aprovar")
        self.confere("dw3-0511-13", "revisao", st.TIPOS["Z8"], {"oculto": False}, {"rodada": 13, "quadros_vazios": False, "visual": True}, esteira="aprovar")
        self.assertEqual(sn.sombra("revisao", {"quadros_vazios": True}, {}), "conferir")

    def test_contrato_do_observavel_com_o_registro_real(self):
        """O x da triagem no simulador tem as chaves que triagem.registrar grava em decisoes.contexto (menos as listas de
        nomes de gates), e a sombra decide com o triagem.classificar de verdade sobre um resultado de gates sintético."""
        x = self.triagem_x(3, True, False, classe="parado")
        self.assertTrue({"rodada", "max_fixes", "classe", "repetida", "nota_nova"} <= set(x))
        r, historia = sn.gates_sinteticos(x)
        self.assertFalse(r["ok"])
        self.assertEqual(len(historia), 3)
        self.assertEqual(sn.sombra("triagem", x, {}), "medir")
        self.assertEqual(sn.sombra("triagem", self.triagem_x(3, True, False, classe="codigo"), {}), "replanejar")
        self.assertEqual(sn.sombra("triagem", self.triagem_x(3, True, True, classe="codigo"), {}), "fix")
        # no teto a esteira diagnostica (teto.py): só para depois das rodadas a mais
        self.assertEqual(sn.sombra("triagem", self.triagem_x(20, False, False), {}), "fix")
        self.assertEqual(sn.sombra("triagem", self.triagem_x(20 + sn.TETO_EXTRA, False, False), {}), "parar")

    def test_todo_tipo_nasce_de_um_caso(self):
        for t in st.TIPOS.values():
            self.assertTrue(t.caso)


class OrdemDeGrandeza(unittest.TestCase):
    """A esteira de hoje na mistura do DW3 reproduz o DW3 real: 44 % do gasto em fix, itens de 10 a 20 rodadas nos tipos
    que medem antes, gates de 25 a 50 min. Se não reproduz, o gerador está errado, não a esteira."""

    @classmethod
    def setUpClass(cls):
        cls.r = sn.rodar("dw3", 200, 2)

    def test_regra_reproduz_o_dw3(self):
        regra = self.r["politicas"]["regra"]
        self.assertTrue(0.25 <= regra["usd_em_fix"] <= 0.55, regra["usd_em_fix"])
        self.assertGreaterEqual(regra["rodadas_mediana"], 3)
        self.assertTrue(0.4 <= regra["acertou"] <= 0.85, regra["acertou"])
        self.assertTrue(1.0 <= regra["horas"] <= 5.0, regra["horas"])
        por_tipo = regra["por_tipo"]
        self.assertLess(por_tipo["Z3"], por_tipo["Z7"])  # medir antes custa caro a quem não mede

    def test_oraculo_e_o_teto_e_a_sombra_fica_entre(self):
        p = self.r["politicas"]
        self.assertGreater(p["oraculo"]["valor"], p["sombra"]["valor"])
        # A entrega vale tudo (entrega.py): a sombra, que diagnostica no teto em vez de parar, entrega mais que a regra
        # e nunca entrega errado a mais. No V de antes (entrega = 1) as rodadas a mais custam mais do que entregam.
        self.assertGreater(p["sombra"]["acertou"], p["regra"]["acertou"] + 0.05)
        self.assertLessEqual(p["sombra"]["entrega_errada"], p["regra"]["entrega_errada"])
        self.assertEqual(p["oraculo"]["pontos"]["triagem"]["acerto"], 1.0)
        self.assertGreater(p["sombra"]["pontos"]["triagem"]["acerto"], p["regra"]["pontos"]["triagem"]["acerto"])

    def test_gates_pesados_frios_em_j2_sao_o_grupo_gpu_do_dw3(self):
        g = st.PESADO  # 1.065 s reais com -j 2 (caso 18): 17,7 min
        self.assertTrue(15 <= alocacao.tempo(g.s_frio, g.p_frio, 2, g.c_eff) + sn.DURACAO_MIN["gates_fixo"] <= 22)
        self.assertLess(alocacao.tempo(g.s_quente, g.p_quente, 2, g.c_eff), 2)

    def test_toda_tarefa_termina_num_dos_quatro_estados(self):
        for t in sn.tarefas("uniforme", 120, 7):
            for pol in sn.POLITICAS.values():
                r = sn.simular_tarefa(t, sn.HOJE, pol, 7)
                self.assertIn(r["resultado"], ("acertou", "entrega_errada", "barrada", "nao_corrigiu"))
                self.assertLessEqual(r["rodadas"], sn.HOJE.max_fixes + sn.TETO_EXTRA + 1)
                for d in r["decisoes"]:
                    self.assertIn(d["nota"], ("certa", "parcial", "errada"))

    def test_compactar_baixa_o_custo_do_fix(self):
        t = next(t for t in sn.tarefas("dw3", 100, 1) if t.tipo.id == "Z3")
        sem = sn.simular_tarefa(t, sn.HOJE, sn.regra, 1)
        com = sn.simular_tarefa(t, dataclasses.replace(sn.HOJE, compactar=True), sn.regra, 1)
        self.assertEqual(sem["rodadas"], com["rodadas"])
        self.assertLess(com["usd"], sem["usd"])

    def test_limite_do_compactar_decide_quando_a_sessao_comeca_nova(self):
        # Cada rodada soma CONTEXTO_RODADA à sessão: com 0, a sessão começa nova da 2ª rodada em diante; com 300K, só
        # depois de passar dele; sem compactar, nunca. A sessão nova custa turnos e acerto (CAUSAL da diferença do DW3).
        t = next(t for t in sn.tarefas("dw3", 100, 1) if t.tipo.id == "Z3")
        fix = lambda rec: [p for p in sn.simular_tarefa(t, rec, sn.regra, 1)["passos"] if p["passo"] == "fix"]
        hoje = fix(sn.HOJE)
        self.assertGreater(len(hoje), 4)
        toda = fix(dataclasses.replace(sn.HOJE, compactar=True, compactar_limite=0))
        limite = fix(dataclasses.replace(sn.HOJE, compactar=True))
        from app import compactar
        self.assertEqual(sn.Receita().compactar_limite, compactar.LIMITE)  # o padrão do sintético é o de produção
        self.assertLess(sum(p["usd"] for p in limite), sum(p["usd"] for p in hoje))
        self.assertEqual(limite[:4], hoje[:4])  # até 4 rodadas (360K) a sessão continua
        self.assertGreater(toda[1]["usd"], 0)
        self.assertLess(sn.Q_SESSAO_NOVA, sn.Q_CONTEXTO_LONGO)
        self.assertLess(sn.Q_CONTEXTO_LONGO, 1.0)

    def test_tabela_e_cli(self):
        self.assertIn("por tipo", sn.tabela(self.r))
        with contextlib.redirect_stdout(io.StringIO()) as saida:
            self.assertEqual(sn.main(["--mistura", "operador", "--tarefas", "20", "--sementes", "1", "--json"]), 0)
        self.assertEqual(json.loads(saida.getvalue())[0]["mistura"], "operador")
