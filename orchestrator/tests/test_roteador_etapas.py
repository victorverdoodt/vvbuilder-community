"""As etapas do roteador (roteador.py, "etapas"): a CLI e o modelo de cada etapa por dificuldade, por definição fixa ou pela
folga da cota do plano. Sem banco (o db é trocado por dublês):

    cd orchestrator && python3 -m unittest tests.test_roteador_etapas
"""

import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from app import esteira, graph, roteador

JOB = {"id": 7, "title": "t", "issue": "i", "repo": "loja", "agent": "auto"}
DEPOIS = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
ANTES = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()


def caps(*ids):
    return {i: {"id": i, "installed": True, "configured": True} for i in ids}


def escolher(etapas, etapa, prontos, nivel="media", leituras=None, **kw):
    with mock.patch.object(roteador.db, "settings", return_value={"roteador": {"etapas": etapas}}), \
         mock.patch.object(esteira, "perfil", return_value=None):
        return roteador.escolher({"id": 7, "repo": "loja"}, nivel, "m", caps=prontos, sem=set(), etapa=etapa,
                                 leituras=leituras or [], **kw)


class Etapa(unittest.TestCase):
    def test_etapa_pela_chave(self):
        self.assertEqual([roteador.etapa(k) for k in ("plan", "spec", "code-r2", "fix-3", "fix-3-r2", "critique-2", "turno-4")],
                         ["plan", "spec", "code", "fix", "fix", "critique", "conversa"])


class Modos(unittest.TestCase):
    def test_fixo_usa_a_lista_da_etapa_e_so_nela(self):
        r = escolher({"plan": {"modo": "fixo", "candidatos": ["codex:gpt-5", "claude-code:claude-sonnet-5-5"]}}, "plan",
                     caps("codex", "claude-code"))
        self.assertEqual((r["agent"], r["model"], r["nivel"], r["modo"]), ("codex", "gpt-5", "etapa", "fixo"))
        self.assertEqual(r["motivo"], "etapa plan, modo fixo")
        # Outra etapa segue a dificuldade.
        r = escolher({"plan": {"modo": "fixo", "candidatos": ["codex:gpt-5"]}}, "code", caps("codex", "claude-code"), nivel="complexa")
        self.assertEqual((r["agent"], r["model"], r["nivel"]), ("claude-code", "claude-opus-5-5", "complexa"))
        self.assertNotIn("modo", r)

    def test_fixo_sem_nada_pronto_cai_nos_niveis(self):
        r = escolher({"fix": {"modo": "fixo", "candidatos": ["gemini:x"]}}, "fix", caps("claude-code"), nivel="complexa")
        self.assertEqual((r["agent"], r["nivel"]), ("claude-code", "complexa"))
        self.assertIn("nada pronto em etapas.fix", r["motivo"])

    def test_atalho_em_texto_e_o_modo_fixo(self):
        self.assertEqual(roteador.validar({"etapas": {"spec": "claude-code:claude-haiku-5-5"}}),
                         {"etapas": {"spec": {"modo": "fixo", "candidatos": ["claude-code:claude-haiku-5-5"]}}})

    def test_cota_vai_primeiro_na_assinatura_com_mais_folga(self):
        etapas = {"code": {"modo": "cota", "candidatos": ["claude-code:claude-opus-5-5", "codex:gpt-5"]}}
        leituras = [{"provedor": "anthropic", "janela": "5h", "usado": 81, "reset": DEPOIS},
                    {"provedor": "anthropic", "janela": "7d", "usado": 30, "reset": DEPOIS},
                    {"provedor": "openai", "janela": "primaria", "usado": 22, "reset": DEPOIS}]
        r = escolher(etapas, "code", caps("claude-code", "codex"), leituras=leituras)
        self.assertEqual((r["agent"], r["modo"]), ("codex", "cota"))
        self.assertIn("janela do plano em 22%", r["motivo"])
        # A janela que já voltou não conta: o Claude fica com 30%, e o Codex com 40% passa para trás.
        leituras = [{"provedor": "anthropic", "janela": "5h", "usado": 81, "reset": ANTES},
                    {"provedor": "anthropic", "janela": "7d", "usado": 30, "reset": DEPOIS},
                    {"provedor": "openai", "janela": "primaria", "usado": 40, "reset": DEPOIS}]
        self.assertEqual(escolher(etapas, "code", caps("claude-code", "codex"), leituras=leituras)["agent"], "claude-code")

    def test_cota_sem_leitura_conta_no_meio_e_empate_segue_a_lista(self):
        etapas = {"fix": {"modo": "cota", "candidatos": ["claude-code:claude-opus-5-5", "codex:gpt-5", "gemini:x"]}}
        leituras = [{"provedor": "openai", "janela": "primaria", "usado": 70, "reset": DEPOIS}]
        ordem = [t for t, _ in roteador.por_folga(etapas["fix"]["candidatos"], leituras)]
        self.assertEqual(ordem, ["claude-code:claude-opus-5-5", "gemini:x", "codex:gpt-5"])
        bloqueado = [{"provedor": "anthropic", "janela": "5h", "bloqueado": True, "reset": DEPOIS}]
        self.assertEqual(roteador.uso("claude-code", "claude-opus-5-5", bloqueado), 100.0)

    def test_revisor_da_etapa_nao_prefere_outra_cli(self):
        etapas = {"critique": {"modo": "fixo", "candidatos": ["claude-code:claude-sonnet-5-5"]}}
        r = escolher(etapas, "critique", caps("claude-code", "opencode"), outra_cli="claude-code", revisor=True)
        self.assertEqual((r["agent"], r["model"], r["nivel"]), ("claude-code", "claude-sonnet-5-5", "etapa"))


class Validar(unittest.TestCase):
    def test_recusa(self):
        for et in ({"deploy": "codex"}, {"plan": {"modo": "sorte", "candidatos": ["codex"]}}, {"plan": {"modo": "cota"}},
                   {"plan": {"candidatos": ["cursor:x"]}}, {"plan": {"modo": "fixo", "candidatos": ["codex"], "x": 1}}, ["plan"]):
            with self.assertRaises(ValueError, msg=et):
                roteador.validar({"etapas": et})

    def test_dificuldade_sem_candidatos(self):
        self.assertEqual(roteador.validar({"etapas": {"code": {"modo": "dificuldade"}}}),
                         {"etapas": {"code": {"modo": "dificuldade", "candidatos": []}}})

    def test_esteira_yaml_com_etapas(self):
        p = esteira.validar_agentes({"x": {"cli": "auto", "etapas": {"plan": "codex:gpt-5"}}})["x"]
        self.assertEqual(p["roteador"]["etapas"]["plan"], {"modo": "fixo", "candidatos": ["codex:gpt-5"]})
        with self.assertRaises(esteira.Invalido):
            esteira.validar_agentes({"x": {"cli": "codex", "etapas": {"plan": "codex:gpt-5"}}})

    def test_config_junta_as_camadas(self):
        perfil = {"cli": "auto", "roteador": {"etapas": {"fix": {"modo": "cota", "candidatos": ["codex:gpt-5"]}}}}
        with mock.patch.object(roteador.db, "settings", return_value={"roteador": {"etapas": {"plan": {"modo": "fixo", "candidatos": ["codex:gpt-5"]}}}}), \
             mock.patch.object(esteira, "perfil", return_value=perfil):
            self.assertEqual(set(roteador.config("loja")["etapas"]), {"plan", "fix"})


class Despacho(unittest.TestCase):
    """graph.dispatch passa a etapa da chave; a conversa que responde o canal roda na etapa do papel perguntado."""

    def etapa_enviada(self, key, step, ticket=None):
        vistas = []

        def escolher_(job, nivel, motivo, **kw):
            vistas.append(kw.get("etapa"))
            return {"agent": "codex", "model": "gpt-5", "nivel": "etapa", "motivo": "m"}

        with mock.patch.object(graph, "_dispatch", return_value={"ok": 1}), \
             mock.patch.object(graph.db, "one", side_effect=lambda sql, *a: {"result": {}, "ticket": ticket or {}} if "SELECT result" in sql else None), \
             mock.patch.object(graph.db, "event"), \
             mock.patch.object(roteador, "escolher", side_effect=escolher_), mock.patch.object(roteador, "registrar"):
            graph.dispatch(JOB, key, step, {})
        return vistas[0]

    def test_spec_roda_como_code_mas_e_a_etapa_spec(self):
        self.assertEqual(self.etapa_enviada("spec", "code"), "spec")
        self.assertEqual(self.etapa_enviada("fix-2", "fix"), "fix")

    def test_resposta_do_canal_na_etapa_do_papel(self):
        self.assertEqual(self.etapa_enviada("turno-1", "conversa", {"canal_resposta": {"papel": "revisor"}}), "critique")
        self.assertEqual(self.etapa_enviada("turno-1", "conversa"), "conversa")


if __name__ == "__main__":
    unittest.main()
