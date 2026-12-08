"""O núcleo de autoeficiência (nucleo.py): os critérios da escada, a subida sozinha pela campanha, a volta quando o acerto
cai, os cartões e os pedidos. Sem banco, salvo a classe do fim (VVBUILDER_TEST_DB).

    cd orchestrator && python3 -m unittest tests.test_nucleo
"""

from __future__ import annotations

import os
import unittest
from unittest import mock

from app import nucleo, nucleo_conectoma, nucleo_decisoes, nucleo_esteira, nucleo_fluxo

DB = os.environ.get("VVBUILDER_TEST_DB")
BASE = {"validas": 9, "taxa_acerto": 0.67, "correcoes_media": 1.0, "tokens_por_acerto": 400000, "custo_por_acerto": None}


class Criterios(unittest.TestCase):
    def test_braco_que_economiza_sem_perder_acerto_vence(self):
        ok, motivo = nucleo.julgar_braco(BASE, {**BASE, "tokens_por_acerto": 300000})
        self.assertTrue(ok)
        self.assertIn("-25%", motivo)

    def test_braco_que_perde_acerto_ou_tem_pouco_dado_nao_vence(self):
        self.assertFalse(nucleo.julgar_braco(BASE, {**BASE, "tokens_por_acerto": 1, "taxa_acerto": 0.5})[0])
        self.assertFalse(nucleo.julgar_braco(BASE, {**BASE, "tokens_por_acerto": 1, "validas": 3})[0])
        self.assertFalse(nucleo.julgar_braco(BASE, {**BASE, "tokens_por_acerto": 1, "correcoes_media": 1.5})[0])
        self.assertFalse(nucleo.julgar_braco(BASE, dict(BASE))[0])

    def test_guarda_volta_aplica_ou_espera(self):
        self.assertEqual(nucleo.julgar_guarda([0.5] * 12, [1.0] * 12)[0], "voltar")
        self.assertEqual(nucleo.julgar_guarda([1.0] * 30, [1.0] * 30)[0], "aplicar")
        self.assertIsNone(nucleo.julgar_guarda([1.0] * 15, [1.0] * 15)[0])
        self.assertIsNone(nucleo.julgar_guarda([0.0] * 5, [1.0] * 5)[0])

    def test_so_braco_de_um_mecanismo_prova_o_mecanismo(self):
        self.assertEqual(nucleo._alvos_do_braco("filtro_saida"), ["mecanismo:filtro_saida"])
        self.assertEqual(nucleo._alvos_do_braco("trajeto:agentless"), ["trajeto:agentless"])
        self.assertEqual(nucleo._alvos_do_braco("tudo"), [])


RECEITAS = {"hoje": {"valor": -1.75, "acertou": 0.79, "usd": 5.0, "horas": 2.1, "candidata": False},
            "dividir_cedo": {"valor": -1.73, "acertou": 0.79, "usd": 4.98, "horas": 2.1, "candidata": True, "perde_em": [], "ganha_em": ["Z6"]},
            "mapa_fluxo": {"valor": -0.26, "acertou": 0.96, "candidata": False, "perde_em": ["Z4"], "ganha_em": ["Z3"]}}


class EsteiraNova(unittest.TestCase):
    def test_evidencia_por_tipo_de_mudanca(self):
        self.assertTrue(nucleo_esteira.evidencia("dividir", RECEITAS)[0])
        pode, motivo, _ = nucleo_esteira.evidencia("mapa_fluxo", RECEITAS)
        self.assertFalse(pode)
        self.assertIn("Z4", motivo)
        self.assertTrue(nucleo_esteira.evidencia("vigia", {})[0])
        self.assertFalse(nucleo_esteira.evidencia("delegacao", RECEITAS)[0])
        self.assertEqual(nucleo_esteira.evidencia("visual_fechada", RECEITAS)[2]["tipo"], "pede_pessoa")
        self.assertEqual(nucleo_esteira.evidencia("mudanca_nova", RECEITAS)[2]["tipo"], "sem_medida")
        self.assertEqual(nucleo_esteira.evidencia("explorador", RECEITAS)[1], "o sintético ainda não rodou")
        self.assertEqual(nucleo_esteira.evidencia("criterio_auditado", RECEITAS)[1], "o sintético ainda não rodou")

    def test_intercalado_e_estavel_e_divide(self):
        lados = [nucleo_esteira.intercalado(f"{i}") for i in range(200)]
        self.assertEqual(lados, [nucleo_esteira.intercalado(f"{i}") for i in range(200)])
        self.assertTrue(60 < sum(lados) < 140)

    def test_estimativa_da_receita(self):
        e = nucleo_esteira.estimativa("dividir", RECEITAS, {"tipo": "sintetico"})
        self.assertAlmostEqual(e["valor"]["diferenca"], 0.02)


class Fluxo(unittest.TestCase):
    def test_desfechos(self):
        d = nucleo_fluxo.desfecho
        self.assertEqual((d("sombra", "guarda"), d("guarda", "aplicado"), d("aplicado", "sombra"), d("guarda", "recusado"),
                          d("recusado", "sombra"), d(None, "sombra")), ("subiu", "consolidou", "voltou", "recusado", "reativado", "avaliado"))

    def test_fluxo_marca_o_caminho_que_aconteceu(self):
        linha = {"id": 1, "alvo": "esteira:dividir@3", "de": "sombra", "para": "guarda", "motivo": "ganha em Z6",
                 "evidencia": {"tipo": "sintetico", "receita": "dividir_cedo", "mistura": "dw3"},
                 "estimativa": {"valor": {"base": -1.75, "com": -1.73, "diferenca": 0.02}}, "por": "nucleo"}
        depois = {"id": 2, "alvo": "esteira:dividir@3", "de": "guarda", "para": "sombra", "evidencia": {"_geracao": 4}}
        f = nucleo_fluxo.fluxo(linha, depois)
        self.assertEqual(f["desfecho"], "subiu")
        tomadas = {a["para"]: a["tomada"] for a in f["arestas"]}
        self.assertTrue(tomadas["voltou"])
        self.assertFalse(tomadas["consolidou"])
        self.assertIn("flowchart LR", f["mermaid"])
        self.assertIn("-.-> consolidou", f["mermaid"])

    def test_geracoes_mostram_o_que_consolida_e_o_que_sai(self):
        L = lambda i, a, de, para, g: {"id": i, "alvo": a, "de": de, "para": para, "evidencia": {"_geracao": g}}  # noqa: E731
        g = nucleo_fluxo.geracoes([L(1, "x", None, "guarda", 1), L(2, "y", None, "guarda", 1), L(3, "x", "guarda", "aplicado", 2),
                                   L(4, "y", "guarda", "sombra", 2)])
        tend = {p["alvo"]: p["tendencia"] for p in g["padroes"]}
        self.assertEqual(tend, {"x": "consolidado", "y": "removido"})
        self.assertEqual((g["placar"][1]["consolidou"], g["placar"][1]["voltou"]), (1, 1))


class Conectoma(unittest.TestCase):
    def test_merge_tem_nos_proprios(self):
        p = nucleo_conectoma.passo
        self.assertEqual([p({"key": k, "step": s}) for k, s in (("deliver-ensaio-2", "deliver"), ("deliver-atualizar-1", "deliver"),
                                                               ("gates-ensaio-2", "gates"), ("deliver", "deliver"))],
                         ["ensaio_merge", "atualizar_principal", "gates_juntado", "deliver"])
        self.assertEqual(p({"key": "code", "step": "code"}, {"conflito": True}), "conflito")

    def jobs(self, voltas: int, n: int, base: int) -> tuple[list, list]:
        js, ts, k = [], [], 0
        for j in range(base, base + n):
            js.append({"id": j, "status": "done", "delivered": True})
            for s in ["plan", "code", "gates"] + ["fix", "gates"] * voltas:
                k += 1
                ts.append({"id": j * 100 + k, "job_id": j, "step": s, "minutos": 10, "usd": 0.1})
        return js, ts

    def test_grafo_real_e_diferenca(self):
        ja, ta = self.jobs(3, 4, 1)
        jd, td = self.jobs(1, 4, 10)
        a, d = nucleo_conectoma.montar(ja, ta), nucleo_conectoma.montar(jd, td)
        self.assertEqual(next(x for x in a["arestas"] if (x["de"], x["para"]) == ("gates", "fix"))["por_job"], 3.0)
        self.assertEqual(next(x for x in a["arestas"] if x["para"] == "entregue")["de"], "gates")
        diff = nucleo_conectoma.diferenca(a, d)
        gf = next(x for x in diff["arestas"] if (x["de"], x["para"]) == ("gates", "fix"))
        self.assertEqual((gf["estado"], gf["volta"]), ("afinou", True))
        self.assertEqual(diff["resumo"]["voltas_por_job"], (6.0, 2.0))
        self.assertLess(diff["resumo"]["usd_por_job"][1], diff["resumo"]["usd_por_job"][0])
        o = diff["organico"]
        self.assertLess(o["custo_fiacao"][1], o["custo_fiacao"][0])
        self.assertEqual(o["voltas"], (6.0, 2.0))
        self.assertEqual(o["caminho_entrega"][1]["nos"], ["início", "plan", "code", "gates", "entregue"])
        self.assertEqual(set(diff["disposicao"]), {x["id"] for x in diff["nos"]})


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
        from app import benchmark, esteira, metrics, observability, projetos
        for s in (observability.SCHEMA, metrics.SCHEMA, benchmark.SCHEMA, projetos.SCHEMA, nucleo.SCHEMA):
            db.script(s)
        esteira.init()
        nucleo._cache.clear()
        nucleo_esteira._cache.clear()
        nucleo_esteira._cache.update({f"s:{m}": (9e18, RECEITAS) for m in ("dw3", "uniforme")})
        nucleo_decisoes._cache.clear()
        nucleo_decisoes._cache["f"] = (9e18, ({"pontos": []}, {}))  # os pontos de decisão têm o teste deles
        self.db = db

    def tearDown(self):
        nucleo._cache.clear()  # o que esta classe ligou não vaza para os testes seguintes
        nucleo_esteira._cache.clear()
        nucleo_decisoes._cache.clear()

    def campanha(self, braco: dict) -> list[dict]:
        return [{"campanha": "c1", "bracos": {"base": {**BASE, "status": "done"},
                                              "filtro_saida": {**BASE, **braco, "status": "done", "contra_base": {}}}}]

    def test_campanha_vencida_sobe_para_guarda_e_liga_no_job(self):
        from app import mecanismos
        with mock.patch("app.contexto.bracos.campanhas", return_value=self.campanha({"tokens_por_acerto": 200000})):
            self.assertEqual(nucleo.tick(), 1)
        d = nucleo.degraus()["mecanismo:filtro_saida"]
        self.assertEqual((d["degrau"], d["por"]), ("guarda", "nucleo"))
        self.assertTrue(mecanismos.do_job({"repo": "dono/r"})["filtro_saida"])

    def test_modo_sombra_so_propoe(self):
        with mock.patch.object(nucleo, "MODO", "sombra"), \
                mock.patch("app.contexto.bracos.campanhas", return_value=self.campanha({"tokens_por_acerto": 200000})):
            self.assertEqual(nucleo.tick(), 0)
        d = nucleo.degraus()["mecanismo:filtro_saida"]
        self.assertEqual((d["degrau"], d["evidencia"]["proposto"]), ("sombra", "c1"))

    def test_recusado_pela_pessoa_nao_sobe_sozinho(self):
        nucleo.pedir(nucleo.PedidoInput(alvo="mecanismo:filtro_saida", acao="recusar", texto="quebrou o log do DW3"))
        with mock.patch("app.contexto.bracos.campanhas", return_value=self.campanha({"tokens_por_acerto": 200000})):
            self.assertEqual(nucleo.tick(), 0)
        self.assertEqual(nucleo.degraus()["mecanismo:filtro_saida"]["degrau"], "recusado")

    def test_pedido_livre_fica_aberto_ate_a_resposta_e_aparece_no_cartao(self):
        p = nucleo.pedir(nucleo.PedidoInput(alvo="mecanismo:indice", acao="texto", texto="por que o índice não ligou?"))
        self.assertEqual(p["estado"], "aberto")
        self.assertEqual(len(nucleo.api_pedidos(abertos=True)["pedidos"]), 1)
        nucleo.api_responder(p["id"], nucleo.RespostaInput(resposta="o braço ainda não rodou"))
        self.assertEqual(nucleo.api_pedidos(abertos=True)["pedidos"], [])
        with mock.patch("app.contexto.bracos.campanhas", return_value=[]):
            c = next(x for x in nucleo.api_nucleo()["cartoes"] if x["alvo"] == "mecanismo:indice")
        self.assertEqual(c["pedidos"][0]["resposta"], "o braço ainda não rodou")
        self.assertIn("recusar", c["acoes"])

    def projeto(self) -> int:
        return self.db.one("""INSERT INTO projetos (repo, objetivo, agent, teto_usd, status) VALUES ('dono/dw3', 'x', 'claude', 100, 'executando')
                              RETURNING id""")["id"]

    def test_esteira_do_projeto_sobe_registra_e_liga_na_metade(self):
        from app import esteira_nova
        pid = self.projeto()
        with mock.patch("app.contexto.bracos.campanhas", return_value=[]):
            nucleo.tick()
        d = nucleo.degraus()
        self.assertEqual(d[f"esteira:dividir@{pid}"]["degrau"], "guarda")
        self.assertEqual(d[f"esteira:vigia@{pid}"]["degrau"], "guarda")
        self.assertEqual(d[f"esteira:mapa_fluxo@{pid}"]["degrau"], "sombra")
        self.assertEqual(d[f"esteira:delegacao@{pid}"]["degrau"], "sombra")
        item_com = next(f"{i}" for i in range(50) if nucleo_esteira.intercalado(f"{i}"))
        item_sem = next(f"{i}" for i in range(50) if not nucleo_esteira.intercalado(f"{i}"))
        self.assertTrue(esteira_nova.ligada({"kind": "projeto", "projeto": pid, "item": item_com}, "dividir"))
        self.assertFalse(esteira_nova.ligada({"kind": "projeto", "projeto": pid, "item": item_sem}, "dividir"))
        self.assertTrue(esteira_nova.ligada({"kind": "projeto", "projeto": pid, "item": item_sem}, "vigia"))
        h = nucleo_fluxo.api_historico(alvo=f"esteira:dividir@{pid}")["linhas"]
        self.assertEqual((h[0]["desfecho"], h[0]["geracao"]), ("subiu", 1))
        self.assertAlmostEqual(h[0]["estimativa"]["valor"]["diferenca"], 0.02)
        f = nucleo_fluxo.api_fluxo(h[0]["id"])
        self.assertEqual(f["nos"][0]["rotulo"], "sintético dw3: receita dividir_cedo")
        g = nucleo_fluxo.api_geracoes(projeto=str(pid))
        self.assertEqual(g["geracoes"], [1])
        p = next(x for x in nucleo_fluxo.api_projetos()["projetos"] if x["projeto"] == pid)
        self.assertIn("dividir", p["organizacao"]["guarda"])
        i = nucleo_conectoma.api_impacto(h[0]["id"])
        self.assertEqual(i["modo"], "intercalado")
        self.assertEqual(nucleo_conectoma.api_conectoma(projeto=str(pid))["jobs"], 0)

    def test_rollback_fica_no_historico_e_nao_sobe_de_novo(self):
        pid = self.projeto()
        with mock.patch("app.contexto.bracos.campanhas", return_value=[]):
            nucleo.tick()
            with mock.patch.object(nucleo_esteira, "acertos", return_value=([0.0] * 12, [1.0] * 12)):
                nucleo.tick()
            nucleo.tick()
        self.assertEqual(nucleo.degraus()[f"esteira:dividir@{pid}"]["degrau"], "sombra")
        h = nucleo_fluxo.api_historico(alvo=f"esteira:dividir@{pid}")["linhas"]
        self.assertEqual([x["desfecho"] for x in h], ["voltou", "subiu"])
        self.assertEqual(h[0]["geracao"], 2)
        self.assertEqual(h[0]["estimativa"]["acerto"]["diferenca"], -1.0)
        # O cartão diz de onde veio: a mesa do painel marca "voltou" pelo anterior, não pelo texto do motivo.
        c = next(x for x in nucleo.cartoes() if x["alvo"] == f"esteira:dividir@{pid}")
        self.assertEqual((c["degrau"], c["anterior"]), ("sombra", "guarda"))

    def test_dono_ligou_a_mao_o_nucleo_nao_mexe(self):
        pid = self.projeto()
        self.db.q("UPDATE projetos SET esteira_nova = '[\"dividir\"]'::jsonb WHERE id = %s", pid)
        with mock.patch("app.contexto.bracos.campanhas", return_value=[]):
            nucleo.tick()
        self.assertNotIn(f"esteira:dividir@{pid}", nucleo.degraus())


if __name__ == "__main__":
    unittest.main()
