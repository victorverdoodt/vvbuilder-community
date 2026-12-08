"""Os limites de uso dos planos que o provedor diz (limites.py): quem está no limite, quando volta, a espera da cota que
vai até o reset e o roteador que deixa para o fim o plano perto do limite. A regra é pura; a marca da cota com a hora de
volta e o heartbeat, contra Postgres (VVBUILDER_TEST_DB).

    cd orchestrator && python3 -m unittest tests.test_limites
"""

import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

DB = os.environ.get("VVBUILDER_TEST_DB")
if DB:
    os.environ["DATABASE_URL"] = DB

import yaml  # noqa: E402,F401 - o roteador lê o padrão em YAML

from app import cotas, db, esteira, graph, limites, roteador  # noqa: E402
from app import grafo_despacho as gd  # noqa: E402 - depois do graph (import circular)

AGORA = datetime(2026, 11, 25, 14, 0, tzinfo=timezone.utc)


def leitura(provedor="anthropic", janela="5h", usado=None, reset=None, bloqueado=False, fonte="cabecalho", saldo=None,
            em=AGORA - timedelta(minutes=5)):
    return {"provedor": provedor, "janela": janela, "usado": usado, "reset": reset, "saldo": saldo, "moeda": None,
            "bloqueado": bloqueado, "fonte": fonte, "maquina": "pc", "em": em}


class Regra(unittest.TestCase):
    def test_janela_acima_do_alto_tira_da_frente_ate_voltar(self):
        l = leitura(usado=93, reset=AGORA + timedelta(hours=2))
        self.assertIn("93% usado, volta às 16:00 UTC", limites.motivo(l, AGORA))
        self.assertIsNone(limites.motivo(leitura(usado=93, reset=AGORA - timedelta(minutes=1)), AGORA))  # já voltou
        self.assertIsNone(limites.motivo(leitura(usado=60, reset=AGORA + timedelta(hours=2)), AGORA))

    def test_limite_por_minuto_e_429_sem_hora_nao_contam(self):
        curto = leitura(janela="429", fonte="429", usado=100, bloqueado=True, reset=AGORA + timedelta(seconds=40),
                        em=AGORA - timedelta(seconds=10))
        self.assertIsNone(limites.motivo(curto, AGORA))
        self.assertIsNone(limites.motivo(leitura(janela="429", fonte="429", usado=100, bloqueado=True), AGORA))
        # A assinatura que diz "rejected" sem reset vale por SEM_RESET_S.
        self.assertIsNotNone(limites.motivo(leitura(bloqueado=True), AGORA))

    def test_saldo_zerado(self):
        self.assertEqual(limites.motivo(leitura("deepseek", "saldo", saldo=0.0, bloqueado=True, fonte="chave"), AGORA),
                         "deepseek: sem saldo")

    def test_volta_e_o_reset_mais_tarde_das_janelas_esgotadas(self):
        ls = [leitura(usado=100, reset=AGORA + timedelta(hours=1)), leitura(janela="7d", usado=100, reset=AGORA + timedelta(days=2)),
              leitura(janela="7d_opus", usado=50, reset=AGORA + timedelta(days=3))]
        self.assertEqual(limites.volta("claude-code", ls, AGORA), AGORA + timedelta(days=2))
        self.assertIsNone(limites.volta("codex", ls, AGORA))
        self.assertEqual(limites.volta("opencode-go", [leitura("opencode", "429", 100, AGORA + timedelta(hours=3), True, "429")], AGORA),
                         AGORA + timedelta(hours=3))

    def test_espera_vai_ate_o_reset(self):
        self.assertEqual(limites.espera_max(None, 86400, AGORA), 86400)
        self.assertEqual(limites.espera_max(AGORA + timedelta(days=3), 86400, AGORA), 3 * 86400 + 900)
        self.assertEqual(limites.espera_max(AGORA + timedelta(hours=1), 86400, AGORA), 86400)
        self.assertEqual(limites.espera_max(AGORA + timedelta(days=3), 0, AGORA), 0)  # 0: sem limite, como antes

    def test_nome_do_portao(self):
        self.assertEqual([limites.portao(p) for p in ("claude-code", "codex", "google", "opencode-go", "xai")],
                         ["anthropic", "openai", "gemini", "opencode", "xai"])


class Roteador(unittest.TestCase):
    def escolher(self, nivel, prontos, perto):
        with mock.patch.object(roteador.db, "settings", return_value={"roteador": None}), \
                mock.patch.object(esteira, "perfil", return_value=None), \
                mock.patch.object(roteador, "sem_cota", return_value=set()), \
                mock.patch.object(roteador.limites, "perto", return_value=perto):
            return roteador.escolher({"id": 7, "repo": "loja"}, nivel, "m", caps=prontos)

    def test_plano_perto_do_limite_cede_a_vez_no_mesmo_nivel(self):
        prontos = {i: {"id": i, "installed": True, "configured": True} for i in ("claude-code", "opencode")}
        prontos["opencode"]["keys"] = ["DEEPSEEK_API_KEY"]
        simples = ["claude-code:claude-haiku-5-5", "opencode:deepseek/deepseek-flash"]
        with mock.patch.object(roteador, "config", return_value={"teto": "maxima", "niveis": {"simples": simples}}):
            r = self.escolher("simples", prontos, {})
            self.assertEqual(r["agent"], "claude-code")
            r = self.escolher("simples", prontos, {"anthropic": "anthropic (5h): 95% usado, volta às 16:00 UTC"})
            self.assertEqual((r["agent"], r["model"]), ("opencode", "deepseek/deepseek-flash"))
            self.assertIn("limite do plano: anthropic (5h): 95% usado", r["motivo"])

    def test_perto_do_limite_nao_desce_de_nivel(self):
        # O complexa só tem o Opus: perto do limite, ele ainda vale (o provedor não recusou), em vez de cair no media.
        prontos = {i: {"id": i, "installed": True, "configured": True} for i in ("claude-code", "opencode")}
        prontos["opencode"]["keys"] = ["DEEPSEEK_API_KEY"]
        r = self.escolher("complexa", prontos, {"anthropic": "x"})
        self.assertEqual((r["agent"], r["nivel"]), ("claude-code", "complexa"))

    def test_sem_a_leitura_o_roteador_segue(self):
        with mock.patch.object(roteador.limites, "perto", side_effect=RuntimeError("banco")):
            self.assertEqual(roteador._perto(), {})


class Espera(unittest.TestCase):
    def test_espera_ate_o_reset_que_chegou_depois_da_recusa(self):
        volta = datetime.now(timezone.utc) + timedelta(days=2)
        eventos = []
        with mock.patch.object(gd.limites, "volta", side_effect=[None, volta]), \
                mock.patch.object(gd.cotas, "definir_volta") as definir, \
                mock.patch.object(gd.roteador, "sem_cota", side_effect=[{"claude-code"}, set()]), \
                mock.patch.object(graph.db, "one", return_value=None), mock.patch.object(graph.db, "q"), \
                mock.patch.object(graph.db, "merge_result"), \
                mock.patch.object(graph.db, "event", side_effect=lambda j, k, t, *a: eventos.append(t)), \
                mock.patch.object(graph.replicas, "lost", return_value=False), mock.patch.object(graph.time, "sleep"):
            graph.esperar_cota({"id": 9}, "code", "claude-code", "code: provedor: claude-code recusou: cota esgotada (x)")
        definir.assert_called_once_with("claude-code", volta)
        self.assertTrue(any("o provedor diz que a cota de claude-code volta" in t for t in eventos))


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class ComBanco(unittest.TestCase):
    def setUp(self):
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

    def test_heartbeat_grava_a_mais_nova_e_a_cota_vale_ate_o_reset(self):
        agora = datetime.now(timezone.utc)
        iso = lambda d: d.strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
        velha = {"provedor": "anthropic", "janela": "5h", "usado": 100, "reset": iso(agora + timedelta(days=1)),
                 "bloqueado": True, "fonte": "cabecalho", "em": iso(agora - timedelta(minutes=10))}
        nova = {**velha, "reset": iso(agora + timedelta(days=2)), "em": iso(agora - timedelta(minutes=1))}
        self.assertEqual(limites.gravar("pc", [nova, {"lixo": 1}]), 1)
        limites.gravar("vm", [velha])  # a leitura mais velha de outra máquina não passa por cima
        (l,) = limites.atuais()
        self.assertEqual(l["maquina"], "pc")
        self.assertIn("anthropic", limites.perto())
        cotas.registrar("claude-code", None, "usage limit reached", 5)
        (c,) = cotas.ativas()
        self.assertEqual(c["volta"].replace(microsecond=0), (agora + timedelta(days=2)).replace(microsecond=0))
        # O reset passou: a marca sai, e a espera do passo termina.
        db.q("UPDATE cotas SET volta = now() - interval '1 minute', em = now()")
        self.assertEqual(cotas.ativas(), [])
        # Sem hora de volta, vale COTA_AVISO_H como antes.
        cotas.registrar("deepseek", None, "Insufficient Balance", 6)
        self.assertEqual([c["provedor"] for c in cotas.ativas()], ["deepseek"])


if __name__ == "__main__":
    unittest.main()
