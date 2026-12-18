"""Só o relay opera (relay_modo.py): a regra relay_modo (auto, ligado, desligado), a hora da última chamada do painel e a
escolha automática que vira "acp-relay" (o agente sem escolha, o Revisor auto, o roteador auto); a escolha explícita
vale. E as rotas: POST /api/relay/modo, o modo no GET /api/relay/estado e o token nas rotas da etapa. Sem banco:

    cd orchestrator && python3 -m unittest tests.test_relay_modo
"""

import unittest
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import db, esteira, graph, relay_api, relay_fila, relay_modo, roteador

RELAY = {"id": "acp-relay", "installed": True, "configured": True}
CLAUDE = {"id": "claude-code", "installed": True, "configured": True}


def painel(**regras):
    return mock.patch.object(db, "settings", return_value={**db.DEFAULT_SETTINGS, **regras})


class Modo(unittest.TestCase):
    def test_ligado_e_desligado_nao_olham_a_hora(self):
        with mock.patch.object(db, "one") as one:
            self.assertTrue(relay_modo.ativo({"relay_modo": "ligado"}))
            self.assertFalse(relay_modo.ativo({"relay_modo": "desligado"}))
        one.assert_not_called()

    def test_auto_pela_ultima_chamada_do_painel(self):
        with mock.patch.object(db, "one", return_value={"ok": 1}) as one:
            self.assertTrue(relay_modo.ativo({"relay_modo": "auto"}))
        self.assertIn("relay_visto", one.call_args.args[0])
        self.assertIn("campainha >", one.call_args.args[0])
        self.assertEqual(one.call_args.args[1:], (relay_modo.RELAY_OCIOSO_S, relay_modo.CAMPAINHA_S))
        with mock.patch.object(db, "one", return_value=None):
            self.assertFalse(relay_modo.ativo({}))
        with mock.patch.object(db, "one", side_effect=RuntimeError("sem tabela")):
            self.assertFalse(relay_modo.ativo({}))

    def test_modo_desconhecido_vira_auto(self):
        self.assertEqual(relay_modo.modo({"relay_modo": "talvez"}), "auto")
        self.assertEqual(relay_modo.modo({}), "auto")

    def test_visto_grava_no_maximo_a_cada_intervalo_e_nao_derruba(self):
        with mock.patch.object(db, "q") as q:
            relay_modo.visto()
        self.assertIn("ON CONFLICT (id) DO UPDATE", q.call_args.args[0])
        self.assertEqual(q.call_args.args[1], relay_modo.VISTO_INTERVALO_S)
        with mock.patch.object(db, "q", side_effect=RuntimeError("banco piscou")):
            relay_modo.visto()

    def test_campainha_grava_so_a_hora_dela_e_nao_derruba(self):
        with mock.patch.object(db, "q") as q:
            relay_modo.campainha()
        sql = q.call_args.args[0]
        self.assertIn("SET campainha = now()", sql)
        self.assertNotIn("SET em", sql)
        # A linha nova nasce com a hora de uso já vencida: a campainha não vira uso do chat.
        self.assertEqual(q.call_args.args[1:], (relay_modo.RELAY_OCIOSO_S + 1, relay_modo.VISTO_INTERVALO_S))
        with mock.patch.object(db, "q", side_effect=RuntimeError("sem coluna")):
            relay_modo.campainha()

    def test_sem_o_kit_pronto_nem_le_a_regra(self):
        with mock.patch.object(relay_modo, "ativo") as ativo:
            self.assertFalse(relay_modo.automatico({"claude-code": CLAUDE}))
        ativo.assert_not_called()
        with mock.patch.object(relay_modo, "ativo", return_value=True):
            self.assertTrue(relay_modo.automatico({"acp-relay": RELAY}))


class Escolha(unittest.TestCase):
    def banco(self, ativo, caps=(RELAY, CLAUDE), **regras):
        return mock.patch.multiple(db, settings=mock.Mock(return_value={**db.DEFAULT_SETTINGS, **regras}),
                                   one=mock.Mock(return_value={"esteira": {"regras": {}}, "ok": 1} if ativo else None),
                                   q=mock.Mock(return_value=[{"info": {"capabilities": list(caps)}}]))

    def test_agente_sem_escolha_vai_ao_relay(self):
        with self.banco(True):
            self.assertEqual(esteira.agente_padrao("api", {**db.DEFAULT_SETTINGS, "_agente_de_fabrica": True}), "acp-relay")
        with self.banco(False):
            self.assertEqual(esteira.agente_padrao("api", {**db.DEFAULT_SETTINGS, "_agente_de_fabrica": True}), "claude-code")
        # Sem o kit pronto, o de antes.
        with self.banco(True, caps=(CLAUDE,)):
            self.assertEqual(esteira.agente_padrao("api", {**db.DEFAULT_SETTINGS, "_agente_de_fabrica": True}), "claude-code")

    def test_escolha_explicita_vale(self):
        with self.banco(True):
            self.assertEqual(esteira.agente_padrao("api", {**db.DEFAULT_SETTINGS, "default_agent": "codex", "_agente_de_fabrica": False}), "codex")
            # O simulado gravado na esteira do repositório também é escolha.
            self.assertEqual(esteira.agente_padrao("api", {**db.DEFAULT_SETTINGS, "_agente_de_fabrica": False}), "simulado")

    def test_desligado_nunca_vai_ao_relay(self):
        with self.banco(True, relay_modo="desligado"):
            self.assertEqual(esteira.agente_padrao("api", {**db.DEFAULT_SETTINGS, "_agente_de_fabrica": True}), "claude-code")

    def test_revisor_auto_vai_ao_relay_e_o_nomeado_vale(self):
        job = {"id": 7, "repo": "api", "agent": "claude-code"}
        with mock.patch.object(graph.esteira, "regras", return_value={"reviewer_agent": "auto"}), \
             mock.patch.object(graph.db, "one", return_value={"ticket": {}}), mock.patch.object(relay_modo, "automatico", return_value=True):
            self.assertEqual(graph.reviewer_for(job), {"agent": "acp-relay", "same": False})
            self.assertEqual(graph.reviewer_for({**job, "agent": "acp-relay"}), {"agent": "acp-relay", "same": True})
        with mock.patch.object(graph.esteira, "regras", return_value={"reviewer_agent": "codex"}), \
             mock.patch.object(graph.db, "one", return_value={"ticket": {}}), mock.patch.object(relay_modo, "automatico", return_value=True):
            self.assertEqual(graph.reviewer_for(job)["agent"], "codex")

    def test_roteador_auto_vai_ao_relay_em_toda_etapa(self):
        job = {"id": 7, "repo": "api", "agent": "auto"}
        caps = {"acp-relay": RELAY, "claude-code": CLAUDE}
        with mock.patch.object(relay_modo, "ativo", return_value=True), mock.patch.object(roteador, "config") as config:
            for etapa in roteador.ETAPAS:
                rota = roteador.escolher(job, "media", "padrão", caps=caps, etapa=etapa)
                self.assertEqual((rota["agent"], rota["model"], rota["nivel"]), ("acp-relay", None, "media"), etapa)
            self.assertEqual(roteador.escolher(job, "media", "x", caps=caps, revisor=True)["agent"], "acp-relay")
        config.assert_not_called()

    def test_roteador_com_outra_cli_ou_relay_recusado_segue_os_candidatos(self):
        caps = {"acp-relay": RELAY, "claude-code": CLAUDE}
        parar = RuntimeError("os candidatos")
        with mock.patch.object(relay_modo, "ativo", return_value=True), mock.patch.object(roteador, "config", side_effect=parar):
            for job, kw in (({"id": 7, "agent": "claude-code"}, {}), ({"id": 7, "agent": "auto"}, {"recusados": {("acp-relay", None)}}),
                            ({"id": 7, "agent": "auto"}, {"evitar": {("acp-relay", None)}})):
                with self.subTest(job=job, kw=kw), self.assertRaises(RuntimeError):
                    roteador.escolher(job, "media", "x", caps=caps, **kw)


class Rotas(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(relay_api.router)
        self.c = TestClient(app)
        p = mock.patch.object(relay_modo, "visto")
        self.visto = p.start()
        self.addCleanup(p.stop)

    def test_vigia_nao_conta_como_uso_e_diz_so_a_etapa(self):
        with mock.patch.object(relay_fila, "_a_seguir", return_value={"tarefa_id": "s1", "repo": "api"}), \
                mock.patch.object(relay_modo, "campainha") as campainha:
            r = self.c.get("/api/relay/vigia?espera=0")
        self.assertEqual(r.json(), {"esperando": True, "tarefa_id": "s1"})
        self.visto.assert_not_called()
        campainha.assert_not_called()
        with mock.patch.object(relay_fila, "_a_seguir", return_value=None):
            self.assertEqual(self.c.get("/api/relay/vigia?espera=0").json(), {"esperando": False})
        self.visto.assert_not_called()

    def test_vigia_com_a_campainha_marca_a_campainha(self):
        with mock.patch.object(relay_fila, "_a_seguir", return_value=None), \
                mock.patch.object(relay_modo, "campainha") as campainha:
            self.c.get("/api/relay/vigia?espera=0&campainha=1")
        campainha.assert_called_once()
        self.visto.assert_not_called()

    def test_proxima_continua_contando_como_uso(self):
        with mock.patch.object(relay_fila, "_a_seguir", return_value={"tarefa_id": "s1", "repo": "api"}), \
                mock.patch.object(relay_fila, "encerrar_mortas"):
            self.c.get("/api/relay/proxima?espera=0")
        self.visto.assert_called_once()

    def test_modo_grava_a_regra(self):
        with mock.patch.object(db, "q") as q, mock.patch.object(db, "j", side_effect=lambda v: v), mock.patch.object(db, "log"), \
             painel(relay_modo="ligado"):
            r = self.c.post("/api/relay/modo", json={"modo": "ligado"})
        self.assertEqual(r.json(), {"modo": "ligado", "ativo": True})
        self.assertEqual(q.call_args.args[1], "ligado")
        self.assertEqual(self.c.post("/api/relay/modo", json={"modo": "sempre"}).status_code, 422)
        self.visto.assert_called()

    def test_estado_traz_modo_e_ativo(self):
        with mock.patch.object(relay_fila, "estado", return_value={"esperando": 0, "em_andamento": [], "ultima_atividade_ha_min": None}), \
             painel(relay_modo="desligado"):
            r = self.c.get("/api/relay/estado").json()
        self.assertEqual((r["modo"], r["ativo"], r["esperando"]), ("desligado", False, 0))

    def test_sem_token_403_relay_token(self):
        for metodo, rota, corpo in (("post", "/api/relay/acoes", {"tipo": "ler", "args": {}}), ("post", "/api/relay/entregar", {"resumo": "x"}),
                                    ("post", "/api/relay/desistir", {"motivo": "x"}), ("get", "/api/relay/acoes/a1", None),
                                    ("get", "/api/relay/etapa", None)):
            r = getattr(self.c, metodo)(rota, **({"json": corpo} if corpo is not None else {}))
            self.assertEqual((r.status_code, r.json().get("codigo")), (403, "RELAY_TOKEN"), rota)

    def test_papel_403_com_as_permitidas(self):
        t = {"id": "s1", "job_id": 7, "repo": "api", "passo": "plan", "estado": "em_andamento", "etapa": "plan", "ferramentas": None}
        with mock.patch.object(relay_fila.db, "one", return_value=t), mock.patch.object(relay_fila.db, "q"):
            r = self.c.post("/api/relay/acoes", json={"token": "tk", "tipo": "trocar", "args": {}})
        self.assertEqual((r.status_code, r.json()["codigo"]), (403, "RELAY_PAPEL"))
        self.assertIn("ler", r.json()["permitidas"])

    def test_resumo_md_nas_respostas_e_modelo_resposta(self):
        t = {"id": "s1", "job_id": 7, "repo": "api", "passo": "code", "estado": "em_andamento", "etapa": "code", "ferramentas": None,
             "criada": 0, "na_etapa_s": 30, "resumo_modelo": None}
        acoes = [{"tipo": "ler", "args": {"caminho": "calc.py"}, "estado": "fila", "ok": None, "segundos": 0}]
        with mock.patch.object(relay_fila.db, "one", side_effect=lambda sql, *a: t if sql.startswith("SELECT") else {"id": "a1"} if sql.lstrip().startswith("WITH") else None), \
             mock.patch.object(relay_fila.db, "q", return_value=acoes), mock.patch.object(relay_fila.db, "j", side_effect=lambda v: v):
            respostas = [self.c.post("/api/relay/acoes", json={"token": "tk", "tipo": "ler", "args": {"caminho": "calc.py"}, "espera": 0}),
                         self.c.get("/api/relay/etapa", params={"token": "tk"}),
                         self.c.post("/api/relay/entregar", json={"token": "tk", "resumo": "feito", "espera": 0})]
        for r in respostas:
            self.assertEqual(r.status_code, 200, r.text)
            self.assertIn("| 1 | ler | calc.py | ⏳ |", r.json()["resumo_md"])
        self.assertIn("resumo_md da última resposta", respostas[1].json()["modelo_resposta"])


if __name__ == "__main__":
    unittest.main()
