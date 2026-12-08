"""O núcleo decide, pelas medidas da ponte, se cada MCP roda um por job ou um para N jobs (nucleo_mcp.py):

    cd orchestrator && python3 -m unittest tests.test_nucleo_mcp
"""

import unittest

from app import nucleo_mcp


def medidas(nome, n, partida=0.3, memoria_kb=60_000, chamadas=1, compartilhavel=False, saida=4000):
    return [{"mcp": nome, "compartilhavel": compartilhavel, "partida_s": partida, "memoria_kb": memoria_kb,
             "chamadas": chamadas, "bytes_saida": saida} for _ in range(n)]


class Decidir(unittest.TestCase):
    def test_pouca_amostra_fica_um_por_job(self):
        d = nucleo_mcp.estado(medidas("web", 5, partida=9, compartilhavel=True))["web"]
        self.assertEqual(d["organizacao"], "job")
        self.assertIn("menos que", d["motivo"])

    def test_caro_e_sem_estado_do_job_vira_um_para_n(self):
        d = nucleo_mcp.estado(medidas("web", 30, partida=4.5, compartilhavel=True))["web"]
        self.assertEqual(d["organizacao"], "compartilhado")
        self.assertIn("partida mediana de 4.5 s", d["motivo"])

    def test_caro_mas_le_o_job_fica_um_por_job(self):
        d = nucleo_mcp.estado(medidas("vvpost", 30, memoria_kb=400 * 1024))["vvpost"]
        self.assertEqual(d["organizacao"], "job")
        self.assertIn("lê a pasta do job", d["motivo"])

    def test_mcp_quase_nunca_chamado_aponta_os_tokens_do_catalogo(self):
        d = nucleo_mcp.estado(medidas("codigo", 30, chamadas=0, saida=8000))["codigo"]
        self.assertTrue(d["ocioso"])
        self.assertEqual(d["tokens_catalogo"], 2000)
        self.assertIn("100% das execuções sem chamada", d["motivo"])

    def test_tick_poe_no_servico_e_tira_quando_deixa_de_valer(self):
        mudancas = []
        mudar = lambda *a, **k: mudancas.append(a)
        caro = medidas("web", 30, partida=4.5, compartilhavel=True)
        self.assertEqual(nucleo_mcp.tick({}, mudar, "auto", caro), 1)
        self.assertEqual(mudancas[-1][:2], ("mcp:web", "guarda"))
        nucleo_mcp.tick({}, mudar, "sombra", caro)
        self.assertEqual(mudancas[-1][:2], ("mcp:web", "sombra"))
        self.assertIn("subiria", mudancas[-1][2])
        barato = medidas("web", 30, partida=0.2, compartilhavel=True)
        self.assertEqual(nucleo_mcp.tick({"mcp:web": {"degrau": "guarda"}}, mudar, "auto", barato), 1)
        self.assertEqual(mudancas[-1][:2], ("mcp:web", "sombra"))
        self.assertIn("voltou sozinho", mudancas[-1][2])

    def test_ocioso_num_repositorio_sai_so_dele_e_volta_para_ser_medido(self):
        import datetime
        mudancas = []
        mudar = lambda *a, **k: mudancas.append(a)
        ms = ([{**m, "repo": "dono/a"} for m in medidas("kit", 25, chamadas=0, saida=40_000)]
              + [{**m, "repo": "dono/b"} for m in medidas("kit", 25, chamadas=2, saida=40_000)]
              + [{**m, "repo": "dono/a"} for m in medidas("vvpost", 25, chamadas=0)])
        nucleo_mcp.tick({}, mudar, "auto", ms)
        alvos = [a[0] for a in mudancas if a[1] == "guarda"]
        self.assertEqual(alvos, ["mcp:kit@dono/a"])  # o VVPost nunca sai; o dono/b chama o kit
        velho = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=nucleo_mcp.EXPLORA_DIAS + 1)
        mudancas.clear()
        nucleo_mcp.tick({"mcp:kit@dono/a": {"degrau": "guarda", "desde": velho}}, mudar, "auto", [])
        self.assertEqual(mudancas[-1][:2], ("mcp:kit@dono/a", "sombra"))
        self.assertTrue(mudancas[-1][3]["voltou"])
        mudancas.clear()
        agora = datetime.datetime.now(datetime.timezone.utc)
        nucleo_mcp.tick({"mcp:kit@dono/a": {"degrau": "sombra", "desde": agora, "evidencia": {"voltou": True}}}, mudar, "auto", ms)
        self.assertNotIn("mcp:kit@dono/a", [a[0] for a in mudancas if a[1] == "guarda"])

    def test_ocioso_de_catalogo_barato_fica_e_o_que_saiu_volta(self):
        # DW3, 08/11: o REA (~76 mil tokens) sai; o oráculo (~1.100) e a visão (~190) ficam, e os que já saíram voltam.
        mudancas = []
        mudar = lambda *a, **k: mudancas.append(a)
        ms = ([{**m, "repo": "d/dw3"} for m in medidas("rea", 20, chamadas=0, saida=305_405)]
              + [{**m, "repo": "d/dw3"} for m in medidas("oraculo", 22, chamadas=0, saida=4_400)]
              + [{**m, "repo": "d/dw3"} for m in medidas("visao", 22, chamadas=0, saida=760)])
        nucleo_mcp.tick({}, mudar, "auto", ms)
        self.assertEqual([a[0] for a in mudancas if a[1] == "guarda"], ["mcp:rea@d/dw3"])
        mudancas.clear()
        nucleo_mcp.tick({"mcp:oraculo@d/dw3": {"degrau": "guarda"}, "mcp:rea@d/dw3": {"degrau": "guarda"}}, mudar, "auto", ms)
        self.assertEqual([a[:2] for a in mudancas if a[0].endswith("@d/dw3")], [("mcp:oraculo@d/dw3", "sombra")])
        # Sem a medida do catálogo, o que está fora não volta por aqui (espera EXPLORA_DIAS).
        mudancas.clear()
        nucleo_mcp.tick({"mcp:kit@d/dw3": {"degrau": "guarda"}}, mudar, "auto", [])
        self.assertEqual(mudancas, [])

    def test_visao_e_fixo_nao_sai_e_o_que_saiu_volta_ja(self):
        # DW3, 08/11: sem o visao, o Revisor aprovou os jobs 470 e 471 sem ver nenhum quadro.
        mudancas = []
        mudar = lambda *a, **k: mudancas.append(a)
        ms = [{**m, "repo": "d/dw3"} for m in medidas("visao", 40, chamadas=0, saida=40_000)]  # caro e ocioso: fica
        nucleo_mcp.tick({}, mudar, "auto", ms)
        self.assertEqual([a for a in mudancas if a[1] == "guarda"], [])
        nucleo_mcp.tick({"mcp:visao@d/dw3": {"degrau": "guarda"}}, mudar, "auto", [])  # sem medida, volta igual
        self.assertEqual(mudancas[-1][:2], ("mcp:visao@d/dw3", "sombra"))
        nucleo_mcp._cache.clear()
        nucleo_mcp._cache["mcp:"] = (float("inf"), [{"alvo": "mcp:visao@d/dw3"}, {"alvo": "mcp:rea@d/dw3"}])
        try:
            self.assertEqual(nucleo_mcp.desligados("d/dw3"), ["rea"])  # o despacho já não o tira, antes da volta
        finally:
            nucleo_mcp._cache.clear()

    def test_oraculo_e_fixo_mesmo_caro_e_ocioso(self):
        # DW3, 07/11: o oráculo saiu por ocioso em 22 execuções e o agente passou a ler o C gerado à mão.
        mudancas = []
        mudar = lambda *a, **k: mudancas.append(a)
        ms = [{**m, "repo": "d/dw3"} for m in medidas("oraculo", 40, chamadas=0, saida=40_000)]
        nucleo_mcp.tick({}, mudar, "auto", ms)
        self.assertEqual([a for a in mudancas if a[1] == "guarda"], [])
        nucleo_mcp.tick({"mcp:oraculo@d/dw3": {"degrau": "guarda"}}, mudar, "auto", [])
        self.assertEqual(mudancas[-1][:2], ("mcp:oraculo@d/dw3", "sombra"))

    def test_mcp_do_projeto_nunca_sai_e_o_que_saiu_volta(self):
        # A regra geral dos FIXOS: o MCP que o projeto declara (do_projeto na medida da ponte) não sai por ocioso.
        mudancas = []
        mudar = lambda *a, **k: mudancas.append(a)
        ms = [{**m, "repo": "d/x", "do_projeto": True} for m in medidas("emulador", 40, chamadas=0, saida=40_000)]
        nucleo_mcp.tick({}, mudar, "auto", ms)
        self.assertEqual([a for a in mudancas if a[1] == "guarda"], [])
        nucleo_mcp.tick({"mcp:emulador@d/x": {"degrau": "guarda"}}, mudar, "auto", ms)
        self.assertEqual(mudancas[-1][:2], ("mcp:emulador@d/x", "sombra"))

    def test_sob_demanda_conta_o_catalogo_inteiro_e_nao_volta_inteiro(self):
        # O agente vê a lista curta da ponte; o que pesa (e decide) é o catálogo que o servidor mandou.
        mudancas = []
        ms = [{**m, "repo": "d/dw3", "enxuto": {"antes": 305_405, "depois": 900, "sob_demanda": True}}
              for m in medidas("rea", 20, chamadas=0, saida=900)]
        self.assertEqual(nucleo_mcp.resumo(ms)["rea"]["tokens_catalogo"], 305_405 // 4)
        nucleo_mcp.tick({"mcp:rea@d/dw3": {"degrau": "guarda"}}, lambda *a, **k: mudancas.append(a), "auto", ms)
        self.assertEqual([a for a in mudancas if "@" in a[0]], [])

    def test_medida_quebrada_nao_derruba(self):
        self.assertEqual(nucleo_mcp.estado([{"mcp": 3}, "x", {"mcp": "web", "partida_s": "?"}])["web"]["execucoes"], 1)


if __name__ == "__main__":
    unittest.main()
