"""O grafo das decisões ao vivo (decisoes_ao_vivo.py), o terminal que o desenha (scripts/decisoes.py) e o replay das
políticas contra os casos reais (decisoes_replay.py). Sem banco, o retrato, o quadro e o replay; com VVBUILDER_TEST_DB,
o aviso do Postgres e o retrato lido do banco:

    cd orchestrator && python3 -m unittest tests.test_decisoes_ao_vivo
"""

import importlib.util
import os
import re
import time
import unittest
from pathlib import Path

from app import decisoes, decisoes_ao_vivo, decisoes_replay, triagem

DB = os.environ.get("VVBUILDER_TEST_DB")
_spec = importlib.util.spec_from_file_location("decisoes_tui", Path(__file__).parents[2] / "scripts" / "decisoes.py")
tui = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tui)
ANSI = re.compile(r"\x1b\[[0-9;]*m")

RESUMO = {"dias": 7, "pontos": [{"ponto": "triagem", "total": 12, "discordou": 5, "fechadas": 8, "recompensa": 0.625},
                                {"ponto": "repetir", "total": 3, "discordou": 0, "fechadas": 2, "recompensa": 1.0},
                                {"ponto": "novo_ponto", "total": 1, "discordou": 0, "fechadas": 0, "recompensa": None}]}


def decisao(i, ponto, regra, sombra=None, escolha=None, **extra):
    return {"id": i, "ponto": ponto, "job_id": 423, "task_key": f"gates-{i}", "item": None, "contexto": {"classe": "parado"},
            "escolha_regra": regra, "escolha_modelo": sombra, "escolha": escolha or regra, "politica": "regra",
            "status": "aberta", "recompensa": None, "criada": "2026-11-05T18:41:02", **extra}


RECENTES = [decisao(40, "triagem", "fix", "medir"), decisao(39, "repetir", "repetir", escolha="parar", status="fechada", recompensa=1.0),
            decisao(38, "triagem", "fix", "fix")]


class Retrato(unittest.TestCase):
    def test_pontos_no_passo_certo_com_a_situacao(self):
        r = decisoes_ao_vivo.montar(RESUMO, RECENTES)
        p = {x["id"]: x for x in r["pontos"]}
        self.assertEqual((p["triagem"]["no"], p["triagem"]["situacao"], p["triagem"]["discordou"]), ("gates", "ativo", 5))
        self.assertEqual(p["triagem"]["ultima"]["id"], 40)  # a mais nova do ponto
        self.assertEqual((p["triagem"]["ultima"]["regra"], p["triagem"]["ultima"]["sombra"]), ("fix", "medir"))
        self.assertEqual(p["dividir"]["situacao"], "planejado")
        self.assertEqual(p["dividir"]["fase"], 5)
        self.assertEqual(p["novo_ponto"]["no"], "fila")  # ponto sem mapa não some do desenho
        self.assertEqual(r["ultima_id"], 40)
        self.assertEqual([s["id"] for s in r["passos"]][:4], ["fila", "plan", "code", "gates"])

    def test_ponto_da_fase_1_sem_decisao_espera(self):
        r = decisoes_ao_vivo.montar({"dias": 7, "pontos": []}, [])
        p = {x["id"]: x for x in r["pontos"]}
        self.assertEqual((p["triagem"]["situacao"], p["repetir"]["situacao"]), ("registrando", "registrando"))
        self.assertEqual(r["feed"], [])

    def test_todo_ponto_esta_num_passo(self):
        passos = {i for i, _ in decisoes_ao_vivo.PASSOS}
        for p in decisoes_ao_vivo.PONTOS:
            self.assertIn(p["no"], passos, p["id"])
        self.assertTrue(set(decisoes.PONTOS) <= {p["id"] for p in decisoes_ao_vivo.PONTOS})


class Terminal(unittest.TestCase):
    def tela(self, estado, t=10.0, novos=None):
        return [ANSI.sub("", x) for x in tui.quadro(estado, t, 120, True, novos or {})]

    def test_desenha_o_grafo_e_o_feed(self):
        linhas = self.tela(decisoes_ao_vivo.montar(RESUMO, RECENTES))
        texto = "\n".join(linhas)
        gates = next(x for x in linhas if "▣ Gates" in x)
        self.assertIn("Triagem da falha", gates)
        self.assertIn("sombra medir ≠", gates)
        self.assertIn("r 0.62", gates)
        self.assertIn("regra repetir · fez parar", texto)  # o trilho do mesmo estado mudou a escolha
        self.assertIn("D2 dividir", texto)
        self.assertIn("fase 5", texto)
        self.assertIn("16 decisões", linhas[0])
        self.assertIn("#423 gates-40", texto)
        self.assertIn("✓ 1.0", texto)

    def test_decisao_nova_pisca(self):
        estado = decisoes_ao_vivo.montar(RESUMO, RECENTES)
        agora = [x for x in self.tela(estado, t=10.25, novos={"triagem": 10.0}) if "Triagem" in x][0]
        depois = [x for x in self.tela(estado, t=30.0, novos={"triagem": 10.0}) if "Triagem" in x][0]
        self.assertIn("✦", agora)
        self.assertNotIn("✦", depois)

    def test_sem_orquestrador(self):
        linhas = self.tela(None)
        self.assertIn("esperando o orquestrador", linhas[0])
        self.assertIn("nenhuma decisão gravada ainda", "\n".join(linhas))

    def test_cabe_na_largura(self):
        for linha in tui.quadro(decisoes_ao_vivo.montar(RESUMO, RECENTES), 1.0, 90, True, {}):
            self.assertLessEqual(len(ANSI.sub("", linha)), 140)

    def test_stream_marca_so_o_que_mudou_depois_da_primeira(self):
        s = tui.Stream("http://x")
        s.receber(decisoes_ao_vivo.montar(RESUMO, RECENTES))
        self.assertEqual(s.novos, {})  # o retrato inicial não pisca
        s.receber(decisoes_ao_vivo.montar(RESUMO, [decisao(41, "triagem", "fix", "fix"), *RECENTES]))
        self.assertEqual(set(s.novos), {"triagem"})


@unittest.skipUnless((Path(__file__).parents[1] / "app" / "static").is_dir(), "o painel web é da nuvem (app/painel.py)")
class Painel(unittest.TestCase):
    """As decisões no painel: a lente "decisões" da página Esteira (static/esteira-viva.js), pelo canal único, com os
    cartões de static/decisoes-vivas.js; o endereço antigo da aba Decisões abre a Esteira com a lente ligada."""

    def test_lente_ligada_ao_canal_unico(self):
        from tests.test_painel_forma import fonte
        static = Path(__file__).parents[1] / "app" / "static"
        html, ev, dv = (fonte(), *((static / f).read_text() for f in ("esteira-viva.js", "decisoes-vivas.js")))
        for trecho in ('href="#esteira"', "/static/decisoes-vivas.js", "/static/decisoes-vivas.css", "esteira: viewEsteiraViva",
                       "vvEsteiraViva.montar", "decisoes: ['agora', 'decisoes']", 'href="#receita"', "receita: viewReceita"):
            self.assertIn(trecho, html)
        self.assertNotIn('href="#decisoes"', html)
        self.assertNotIn('href="#ao-vivo"', html)
        self.assertNotIn('href="#nucleo"', html)  # o Núcleo virou a lente núcleo
        self.assertIn("nucleo: ['agora', 'nucleo']", html)
        self.assertNotIn("viewNucleo", html)
        self.assertIn("/api/esteira/stream?", ev)
        self.assertIn("['decisoes', 'nucleo'].filter((x) => ligadas.has(x))", ev)  # o canal segue as lentes
        self.assertIn("addEventListener('decisoes'", ev)
        self.assertIn("addEventListener('nucleo'", ev)
        self.assertIn("/api/esteira/nucleo/conectoma?", ev)
        self.assertIn("/api/esteira/nucleo/historico/${id}/impacto", ev)
        self.assertIn("root.vvDecisoesVivas = { ponto, escolha", dv)
        self.assertIn("'git-fork'", (static / "vv-ui.js").read_text())


class Replay(unittest.TestCase):
    """O primeiro degrau do funil: as políticas contra os casos do DW3. Estes números mudam só quando a política muda."""

    def test_casos_bem_formados(self):
        casos = decisoes_replay.casos()
        ids = [c["id"] for c in casos]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertGreaterEqual(len(casos), 14)
        pontos = {p["id"] for p in decisoes_ao_vivo.PONTOS}
        for c in casos:
            with self.subTest(c["id"]):
                self.assertIn(c["ponto"], pontos)
                self.assertTrue(c["certas"])
                self.assertTrue(c.get("entrada") or c.get("esteira"))
                if c["ponto"] == "triagem":
                    self.assertTrue(set(c["certas"] + c["parciais"]) <= set(triagem.OPCOES))

    def test_sombra_da_triagem_ganha_da_regra(self):
        r = decisoes_replay.rodar()
        t = next(p for p in r["pontos"] if p["ponto"] == "triagem")
        self.assertEqual((t["regra"]["certa"], t["regra"]["errada"]), (2, 4))
        self.assertEqual((t["sombra"]["certa"], t["sombra"]["parcial"], t["sombra"]["errada"]), (4, 1, 1))
        self.assertGreater(r["com_sombra"]["sombra"], r["com_sombra"]["regra"])
        por_id = {d["id"]: d for d in r["casos"]}
        self.assertEqual(por_id["dw3-0511-01"]["sombra"], "medir")  # o smoke parado não vai ao Fixer
        self.assertEqual(por_id["dw3-0511-04"]["sombra"], "fix")  # a nota nova segura o replanejar

    def test_sombra_de_recursos(self):
        por_id = {d["id"]: d for d in decisoes_replay.rodar()["casos"]}
        self.assertEqual(por_id["dw3-0511-09"]["sombra"], "j4")  # os núcleos certos; o ccache a fórmula não decide
        self.assertEqual(por_id["dw3-0511-09"]["nota_sombra"], "parcial")
        self.assertEqual(por_id["dw3-0511-10"]["sombra"], "duas_vagas")  # a máquina comportava os dois gates

    def test_casos_por_projeto(self):
        self.assertTrue(all(c["projeto"] == "dw3" for c in decisoes_replay.casos()))
        self.assertEqual(decisoes_replay.casos(projeto="acme"), [])

    def test_valor(self):
        self.assertEqual(decisoes_replay.custo({"custo": {"usd": 2.5, "minutos": 240}}), 2.0)
        self.assertEqual(decisoes_replay.custo({"custo": {}, "errada": True}), 3.0)
        caso = {"certas": ["a"], "parciais": ["b"], "custo": {"usd": 2.5}}
        self.assertEqual([decisoes_replay.nota(x, caso) for x in ("a", "b", "c")], [("certa", 0.0), ("parcial", -0.5), ("errada", -1.0)])

    def test_ponto_sem_sombra_nao_pontua_por_ela(self):
        r = decisoes_replay.rodar([{"id": "x", "ponto": "dividir", "esteira": "dividir", "certas": ["nao_dividir"], "parciais": [],
                                    "errada": True, "custo": {}}])
        p = r["pontos"][0]
        self.assertFalse(p["tem_sombra"])
        self.assertEqual((p["regra"]["errada"], p["sombra"]["errada"]), (1, 0))
        self.assertEqual(r["com_sombra"], {"regra": 0, "sombra": 0})
        self.assertIn("sem sombra ainda", decisoes_replay.tabela(r))


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class NoBanco(unittest.TestCase):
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
        db.script(decisoes.SCHEMA)
        db.script(decisoes_ao_vivo.SCHEMA)
        self.db = db

    def test_aviso_ao_gravar_e_ao_fechar(self):
        import psycopg

        with psycopg.connect(DB, autocommit=True) as conn:
            conn.execute("LISTEN vvb_decisao")
            did = decisoes.registrar("triagem", "fix", modelo="medir")
            decisoes.fechar(did, {"x": 1}, 1.0)
            self.db.q("UPDATE decisoes SET recompensa = 0.5 WHERE id = %s", did)  # sem mudar o status: sem aviso
            avisos, fim = [], time.time() + 3
            for n in conn.notifies(timeout=1):
                avisos.append(n.payload)
                if len(avisos) >= 2 or time.time() > fim:
                    break
        self.assertEqual(avisos, [f"triagem:{did}", f"triagem:{did}"])

    def test_cada_projeto_ve_as_suas(self):
        decisoes.registrar("triagem", "fix", modelo="medir", projeto=1, repo="dw3")
        decisoes.registrar("triagem", "fix", modelo="fix", projeto=2, repo="acme-api")
        decisoes.registrar("repetir", "repetir", projeto=2, repo="acme-api")
        um = {p["id"]: p for p in decisoes_ao_vivo.grafo(dias=7, projeto=1)["pontos"]}
        dois = decisoes_ao_vivo.grafo(dias=7, projeto=2)
        self.assertEqual((um["triagem"]["total"], um["triagem"]["discordou"], um["repetir"]["total"]), (1, 1, 0))
        self.assertEqual({p["id"]: p["total"] for p in dois["pontos"] if p["total"]}, {"triagem": 1, "repetir": 1})
        self.assertEqual(dois["projeto"], 2)
        self.assertEqual(len(decisoes.listar(dias=7, repo="dw3")["ultimas"]), 1)
        linhas = [ANSI.sub("", x) for x in tui.quadro(dois, 1.0, 120)]
        self.assertIn("projeto #2", linhas[0])

    def test_retrato_do_banco(self):
        decisoes.registrar("triagem", "fix", modelo="medir", job_id=9, task_key="gates-2", contexto={"classe": "parado"})
        r = decisoes_ao_vivo.grafo(dias=7)
        t = next(p for p in r["pontos"] if p["id"] == "triagem")
        self.assertEqual((t["total"], t["discordou"], t["ultima"]["classe"]), (1, 1, "parado"))
        self.assertEqual(r["feed"][0]["task_key"], "gates-2")


if __name__ == "__main__":
    unittest.main()
