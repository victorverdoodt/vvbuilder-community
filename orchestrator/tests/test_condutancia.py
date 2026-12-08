"""A condutância das rotas do roteador em modo sombra (condutancia.py): o resultado de cada job, o decaimento, o prior,
a nota com o custo e o que o adaptativo escolheria. Sem banco (o db é trocado por dublês):

    cd orchestrator && python3 -m unittest discover tests
"""

import unittest
from unittest import mock

from app import condutancia as c

DIA = 86400
AGORA = 1_800_000_000.0
NIVEIS = {"simples": ["opencode:deepseek/deepseek-flash", "claude-code:claude-haiku-5-5"],
          "media": ["claude-code:claude-sonnet-5-5", "opencode:deepseek/deepseek-v4-pro"],
          "complexa": ["claude-code:claude-opus-5-5"]}


def obs(braco, r, nivel="simples", custo=0.3, dias=0, origem="roteado", peso=1.0, passo="code"):
    return {"job": 1, "origem": origem, "passo": passo, "braco": braco, "nivel": nivel, "r": r, "peso": peso, "custo": custo, "em": AGORA - dias * DIA}


def contexto(saida, nome):
    return next(x for x in saida if x["contexto"] == nome)


def braco(ctx, nome):
    return next(b for b in ctx["bracos"] if b["braco"] == nome)


class Resultado(unittest.TestCase):
    def test_entregue_de_primeira_vale_um_e_com_correcao_meio(self):
        self.assertEqual(c.resultado(True, "delivered", 0, 0), 1.0)
        self.assertEqual(c.resultado(True, "released", 2, 0), 0.5)
        self.assertEqual(c.resultado(True, "delivered", 0, 1), 0.5)

    def test_recusado_e_gates_valem_zero_e_falha_nao_conta(self):
        self.assertEqual(c.resultado(False, "rejected", 1, 0), 0.0)
        self.assertEqual(c.resultado(False, "gates_failed", 2, 0), 0.0)
        for status in ("failed", "cancelled", "running", "budget_exceeded"):
            self.assertIsNone(c.resultado(False, status, 0, 0), status)


class Conta(unittest.TestCase):
    def test_sem_dado_vale_a_ordem_da_lista(self):
        saida = c.condutancia([], NIVEIS, AGORA)
        self.assertEqual([x["contexto"] for x in saida], ["code/simples", "code/media", "code/complexa"])
        for x in saida:
            self.assertEqual(x["escolheria"], x["hoje"])
            self.assertFalse(x["diverge"])
        # Um candidato só: nada a explorar.
        self.assertIsNone(contexto(saida, "code/complexa")["explora"])
        self.assertEqual(contexto(saida, "code/simples")["explora"], "claude-code:claude-haiku-5-5")

    def test_hoje_pula_o_provedor_sem_cota(self):
        niveis = {"simples": ["opencode:opencode-go/deepseek-v4.1-flash", "opencode:deepseek/deepseek-flash"]}
        x = contexto(c.condutancia([], niveis, AGORA, sem={"opencode-go"}), "code/simples")
        self.assertEqual(x["hoje"], "opencode:deepseek/deepseek-flash")
        self.assertEqual(x["sem_cota"], ["opencode:opencode-go/deepseek-v4.1-flash"])
        x = contexto(c.condutancia([], niveis, AGORA), "code/simples")
        self.assertEqual(x["hoje"], "opencode:opencode-go/deepseek-v4.1-flash")
        self.assertNotIn("sem_cota", x)

    def test_o_que_entrega_engrossa_e_troca_a_escolha(self):
        flash, haiku = NIVEIS["simples"]
        o = [obs(flash, 0.0, custo=0.45) for _ in range(6)] + [obs(haiku, 1.0, custo=0.10) for _ in range(6)]
        x = contexto(c.condutancia(o, NIVEIS, AGORA), "code/simples")
        self.assertEqual(x["escolheria"], haiku)
        self.assertTrue(x["diverge"])
        self.assertGreater(braco(x, haiku)["entrega"], braco(x, flash)["entrega"])
        self.assertEqual(braco(x, haiku)["producao"], 6)

    def test_decaimento_afina_o_resultado_velho(self):
        flash = NIVEIS["simples"][0]
        novo = braco(contexto(c.condutancia([obs(flash, 0.0)], NIVEIS, AGORA), "code/simples"), flash)
        velho = braco(contexto(c.condutancia([obs(flash, 0.0, dias=c.MEIA_VIDA_DIAS)], NIVEIS, AGORA), "code/simples"), flash)
        self.assertAlmostEqual(novo["peso"], 1.0)
        self.assertAlmostEqual(velho["peso"], 0.5)
        self.assertGreater(velho["entrega"], novo["entrega"])

    def test_custo_desempata_com_a_mesma_entrega(self):
        sonnet, pro = NIVEIS["media"]
        o = [obs(sonnet, 1.0, "media", custo=1.5) for _ in range(10)] + [obs(pro, 1.0, "media", custo=0.1) for _ in range(10)]
        x = contexto(c.condutancia(o, NIVEIS, AGORA), "code/media")
        self.assertLess(abs(braco(x, sonnet)["entrega"] - braco(x, pro)["entrega"]), 0.1)
        self.assertEqual(x["escolheria"], pro)

    def test_benchmark_de_modelo_fixo_entra_em_todo_nivel_e_entrega_errada_pesa_dobrado(self):
        pro = "opencode:deepseek/deepseek-v4-pro"
        niveis = {**NIVEIS, "complexa": ["claude-code:claude-opus-5-5", pro]}
        o = [obs(pro, 0.0, nivel=None, origem="benchmark", peso=2.0)]
        saida = c.condutancia(o, niveis, AGORA)
        for nome in ("code/media", "code/complexa"):
            b = braco(contexto(saida, nome), pro)
            self.assertEqual((b["benchmark"], b["peso"]), (1, 2.0))
        # O nível em que o modelo não é candidato não recebe nada.
        self.assertTrue(all(b["peso"] == 0 for b in contexto(saida, "code/simples")["bracos"]))

    def test_resultado_de_outro_nivel_nao_conta(self):
        flash = NIVEIS["simples"][0]
        x = contexto(c.condutancia([obs(flash, 0.0, nivel="media")], NIVEIS, AGORA), "code/simples")
        self.assertEqual(braco(x, flash)["peso"], 0)


class Niveis(unittest.TestCase):
    def test_fixo_fora_do_nivel_vai_para_o_mais_perto_em_que_e_candidato(self):
        pro = NIVEIS["media"][1]
        o = [obs(pro, 1.0, nivel="complexa", origem="fixo", peso=c.PESO_FIXO),
             obs("codex:gpt-5", 1.0, nivel="media", origem="fixo", peso=c.PESO_FIXO)]
        ajustadas, fora = c.ajustar_niveis(o, NIVEIS)
        self.assertEqual((ajustadas[0]["nivel"], ajustadas[0]["nivel_roteador"]), ("media", "complexa"))
        self.assertEqual(fora, {"codex:gpt-5": 1})
        b = braco(contexto(c.condutancia(o, NIVEIS, AGORA), "code/media"), pro)
        self.assertEqual(b["fixo"], 1)
        # O roteado fica no nível da rota, sem mudança.
        r = c.ajustar_niveis([obs(pro, 1.0, nivel="complexa")], NIVEIS)[0][0]
        self.assertEqual(r["nivel"], "complexa")

    def test_escolha_sem_amostra_e_exploracao_pelo_prior(self):
        sonnet, pro = NIVEIS["media"]
        o = [obs(sonnet, 0.0, "media", passo="fix") for _ in range(3)]
        x = contexto(c.condutancia(o, NIVEIS, AGORA), "fix/media")
        self.assertEqual(x["escolheria"], pro)
        self.assertTrue(x["pelo_prior"])
        self.assertFalse(x["diverge"])
        # Com amostra do outro, é troca.
        x = contexto(c.condutancia(o + [obs(pro, 1.0, "media", passo="fix")], NIVEIS, AGORA), "fix/media")
        self.assertTrue(x["diverge"])
        self.assertFalse(x["pelo_prior"])


class Observacoes(unittest.TestCase):
    def test_producao_le_a_rota_do_coder_e_pula_o_que_nao_conta(self):
        rota = {"agent": "claude-code", "model": "claude-sonnet-5-5", "nivel": "media"}
        rows = [
            {"id": 1, "status": "delivered", "retries": 0, "delivered": True, "fixes": 0, "em": AGORA, "custo": 0.29,
             "agent": "auto", "rotas": {"code": rota}, "runs": []},
            {"id": 2, "status": "failed", "retries": 0, "delivered": False, "fixes": 0, "em": AGORA, "custo": 0.1,
             "agent": "auto", "rotas": {"code": rota}, "runs": []},
            {"id": 3, "status": "gates_failed", "retries": 0, "delivered": False, "fixes": 2, "em": AGORA, "custo": 0.45,
             "agent": "auto", "rotas": {"code": {"agent": "opencode", "model": "deepseek/deepseek-flash", "nivel": "simples"}}, "runs": []},
        ]
        with mock.patch.object(c.db, "q", return_value=rows):
            out = c._producao(30)
        self.assertEqual([(o["job"], o["origem"], o["braco"], o["r"]) for o in out],
                         [(1, "roteado", "claude-code:claude-sonnet-5-5", 1.0), (3, "roteado", "opencode:deepseek/deepseek-flash", 0.0)])

    def test_roteado_conta_plan_fix_e_critique_com_o_custo_do_passo(self):
        rows = [{"id": 4, "status": "delivered", "retries": 0, "delivered": True, "fixes": 1, "em": AGORA, "custo": 1.0, "agent": "auto",
                 "rotas": {"plan": {"agent": "claude-code", "model": "claude-sonnet-5-5", "nivel": "media"},
                           "code": {"agent": "opencode", "model": "deepseek/deepseek-flash", "nivel": "simples"},
                           "fix-1": {"agent": "claude-code", "model": "claude-sonnet-5-5", "nivel": "media"},
                           "critique": {"agent": "codex", "model": "gpt-5", "nivel": "media"}},
                 "runs": [{"step": "plan", "custo": 0.1}, {"step": "code", "custo": 0.5}, {"step": "fix-1", "custo": 0.3},
                          {"step": "critique", "custo": 0.1}]}]
        with mock.patch.object(c.db, "q", return_value=rows):
            out = {o["passo"]: o for o in c._producao(30)}
        self.assertEqual(set(out), {"plan", "code", "fix", "critique"})
        # O job teve correção: o Coder leva 0,5; a correção que fez entregar leva 1.
        self.assertEqual((out["code"]["r"], out["code"]["custo"]), (0.5, 1.0))
        self.assertEqual((out["fix"]["r"], out["fix"]["custo"], out["fix"]["nivel"]), (1.0, 0.3, "media"))
        self.assertEqual(out["plan"]["custo"], 0.1)

    def test_fixo_conta_com_peso_menor_no_nivel_que_o_roteador_daria(self):
        rows = [{"id": 5, "status": "delivered", "retries": 0, "delivered": True, "fixes": 1, "em": AGORA, "custo": 0.8,
                 "agent": "claude-code", "title": "Corrige o typo do README", "issue": "erro de digitação no README",
                 "ticket": None, "plano": "Complexidade: simples\n1. troca a palavra", "rotas": None,
                 "runs": [{"step": "plan", "agent": "claude-code", "model": "claude-sonnet-5-5", "custo": 0.1},
                          {"step": "code", "agent": "claude-code", "model": "claude-haiku-5-5", "custo": 0.2},
                          {"step": "code", "agent": "claude-code", "model": "claude-haiku-5-5", "custo": 0.2},
                          {"step": "fix-1", "agent": "claude-code", "model": "claude-haiku-5-5", "custo": 0.2},
                          {"step": "critique", "agent": "codex", "model": None, "custo": None},
                          {"step": "analyze", "agent": "claude-code", "model": "claude-opus-5-5", "custo": 0.1}]}]
        with mock.patch.object(c.db, "q", return_value=rows):
            out = {o["passo"]: o for o in c._producao(30)}
        self.assertEqual(set(out), {"plan", "code", "fix", "critique"})
        self.assertTrue(all(o["origem"] == "fixo" and o["peso"] == c.PESO_FIXO for o in out.values()))
        self.assertEqual((out["code"]["braco"], out["code"]["nivel"]), ("claude-code:claude-haiku-5-5", "simples"))
        # A correção do simples sobe um nível (roteador.nivel_do_fix); o Planner e o Revisor ficam no nível do passo.
        self.assertEqual(out["fix"]["nivel"], "media")
        self.assertEqual((out["plan"]["nivel"], out["critique"]["braco"]), ("media", "codex"))

    def test_fixo_pesa_metade_e_a_quebra_por_origem_aparece_no_braco(self):
        haiku = NIVEIS["simples"][1]
        o = [obs(haiku, 1.0, origem="fixo", peso=c.PESO_FIXO), obs(haiku, 1.0), obs(haiku, 0.0, origem="benchmark")]
        b = braco(contexto(c.condutancia(o, NIVEIS, AGORA), "code/simples"), haiku)
        self.assertEqual((b["roteado"], b["fixo"], b["benchmark"], b["producao"]), (1, 1, 1, 2))
        self.assertAlmostEqual(b["peso"], 2.5)

    def test_plan_fix_e_critique_so_aparecem_onde_ha_observacao(self):
        sonnet = NIVEIS["media"][0]
        saida = c.condutancia([obs(sonnet, 1.0, "media", passo="fix"), obs("codex", 1.0, "media", passo="critique")], NIVEIS, AGORA)
        nomes = [x["contexto"] for x in saida]
        self.assertIn("fix/media", nomes)
        # O Revisor fora da lista de candidatos não abre contexto; o fix não se mistura com o code.
        self.assertNotIn("critique/media", nomes)
        self.assertEqual(braco(contexto(saida, "code/media"), sonnet)["peso"], 0)

    def test_benchmark_auto_usa_a_rota_e_fixo_o_modelo_da_rodada(self):
        rows = [
            {"job_id": 10, "agent": "auto", "model": "", "outcome": "acertou", "custo": "0.2", "em": AGORA,
             "rota": {"agent": "opencode", "model": "deepseek/deepseek-flash", "nivel": "simples"}},
            {"job_id": 11, "agent": "claude-code", "model": "claude-haiku-5-5", "outcome": "entrega_errada", "custo": None, "em": AGORA, "rota": None},
            {"job_id": 12, "agent": "auto", "model": "", "outcome": "barrada", "custo": None, "em": AGORA, "rota": None},
        ]
        with mock.patch.object(c.db, "q", return_value=rows):
            out = c._benchmark(30)
        self.assertEqual([(o["braco"], o["nivel"], o["r"], o["peso"]) for o in out],
                         [("opencode:deepseek/deepseek-flash", "simples", 1.0, 1.0), ("claude-code:claude-haiku-5-5", None, 0.0, 2.0)])


if __name__ == "__main__":
    unittest.main()
