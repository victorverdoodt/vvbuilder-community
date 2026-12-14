"""O esforço no roteador (roteador.py, W4 dos aprendizados do Claude Code): o "#esforço" no fim do candidato e o padrão
por etapa e por nível em "esforco", até o job.esforco que o worker passa à CLI. Sem banco (o db é trocado por dublês):

    cd orchestrator && python3 -m unittest tests.test_roteador_esforco
"""

import unittest
from unittest import mock

from app import esteira, graph, roteador  # graph antes: ele importa grafo_despacho
from app import grafo_despacho


def caps(*ids):
    return {i: {"id": i, "installed": True, "configured": True} for i in ids}


def escolher(cfg, nivel="media", etapa="code", prontos=None, **kw):
    with mock.patch.object(roteador.db, "settings", return_value={"roteador": cfg}), \
         mock.patch.object(esteira, "perfil", return_value=None):
        return roteador.escolher({"id": 7, "repo": "loja"}, nivel, "m", caps=prontos or caps("claude-code", "codex"),
                                 sem=set(), etapa=etapa, leituras=[], **kw)


class Candidato(unittest.TestCase):
    def test_esforco_no_fim_do_candidato_com_e_sem_conta(self):
        self.assertEqual(roteador.candidato("claude-code:claude-opus-5-5@pessoal#high"), ("claude-code", "claude-opus-5-5"))
        self.assertEqual(roteador.conta_de("claude-code:claude-opus-5-5@pessoal#high"), "pessoal")
        self.assertEqual(roteador.esforco_de("claude-code:claude-opus-5-5@pessoal#high"), "high")
        self.assertEqual(roteador.esforco_de("codex#xhigh"), "xhigh")
        self.assertEqual(roteador.candidato("codex#xhigh"), ("codex", None))
        self.assertIsNone(roteador.esforco_de("claude-code:claude-opus-5-5"))

    def test_esforco_desconhecido_nao_e_candidato(self):
        self.assertFalse(roteador.valido("claude-code:claude-opus-5-5#altissimo"))
        with self.assertRaises(ValueError):
            roteador.validar({"niveis": {"media": ["claude-code:claude-sonnet-5-5#turbo"]}})

    def test_validar_esforco_por_etapa_e_nivel(self):
        self.assertEqual(roteador.validar({"esforco": {"plan": "high", "simples": "low"}}),
                         {"esforco": {"plan": "high", "simples": "low"}})
        for ruim in ({"plan": "turbo"}, {"deploy": "low"}, ["low"]):
            with self.assertRaises(ValueError):
                roteador.validar({"esforco": ruim})


class Escolha(unittest.TestCase):
    def test_o_do_candidato_vence_o_da_etapa_e_o_do_nivel(self):
        cfg = {"niveis": {"media": ["claude-code:claude-sonnet-5-5#low"]}, "esforco": {"code": "high", "media": "medium"}}
        self.assertEqual(escolher(cfg)["esforco"], "low")

    def test_o_da_etapa_vence_o_do_nivel(self):
        cfg = {"niveis": {"media": ["claude-code:claude-sonnet-5-5"]}, "esforco": {"plan": "high", "media": "medium"}}
        self.assertEqual(escolher(cfg, etapa="plan")["esforco"], "high")
        self.assertEqual(escolher(cfg, etapa="code")["esforco"], "medium")

    def test_nivel_de_cima_usa_o_esforco_do_nivel_em_que_achou(self):
        # Nada pronto em media: vai complexa, com o esforço de complexa.
        cfg = {"niveis": {"media": ["gemini:x"], "complexa": ["claude-code:claude-opus-5-5"]}, "esforco": {"media": "low", "complexa": "xhigh"}}
        r = escolher(cfg)
        self.assertEqual((r["nivel"], r["esforco"]), ("complexa", "xhigh"))

    def test_sem_esforco_a_rota_nao_leva_a_chave(self):
        self.assertNotIn("esforco", escolher({"niveis": {"media": ["claude-code:claude-sonnet-5-5"]}}))

    def test_etapa_fixa_com_esforco(self):
        r = escolher({"etapas": {"critique": {"modo": "fixo", "candidatos": ["codex:gpt-5#xhigh"]}}}, etapa="critique")
        self.assertEqual((r["agent"], r["model"], r["esforco"]), ("codex", "gpt-5", "xhigh"))

    def test_registro_diz_o_esforco(self):
        eventos = []
        with mock.patch.object(roteador.db, "q"), mock.patch.object(roteador.db, "j", side_effect=lambda x: x), \
                mock.patch.object(roteador.db, "event", side_effect=lambda *a: eventos.append(a[2])):
            roteador.registrar(7, "code", {"agent": "claude-code", "model": "claude-opus-5-5", "nivel": "complexa", "motivo": "m", "esforco": "high"})
        self.assertIn("esforço high", eventos[0])


class AteOWorker(unittest.TestCase):
    def modelo(self, rota, ticket=None):
        with mock.patch.object(grafo_despacho.esteira, "aplicar_perfil", side_effect=lambda job, step, extra: ({}, extra)), \
                mock.patch.object(grafo_despacho.mecanismos, "do_job", return_value={}):
            model, _ = grafo_despacho.extra_do_passo({"id": 7, "repo": "loja", "agent": "auto"}, ticket or {}, "code", "code", {},
                                                     rota, nova=False)
        return model

    def test_o_esforco_da_rota_vai_ao_job(self):
        self.assertEqual(self.modelo({"agent": "claude-code", "model": "claude-opus-5-5", "esforco": "high"}),
                         {"agent": "claude-code", "model": "claude-opus-5-5", "esforco": "high"})

    def test_o_override_da_frente_passa_por_cima(self):
        m = self.modelo({"agent": "claude-code", "model": "claude-opus-5-5", "esforco": "high"}, {"override": {"esforco": "low"}})
        self.assertEqual(m["esforco"], "low")

    def test_o_revisor_leva_o_esforco_ao_worker(self):
        with mock.patch.object(graph.db, "one", return_value={"result": {}}), \
                mock.patch.object(roteador, "escolher", return_value={"agent": "codex", "model": "gpt-5", "nivel": "revisor", "motivo": "m", "esforco": "xhigh"}), \
                mock.patch.object(roteador, "registrar"):
            who = graph.revisor_roteado({"id": 7, "repo": "loja", "agent": "auto"}, {"agent": "claude-code"})
        self.assertEqual(who["esforco"], "xhigh")


if __name__ == "__main__":
    unittest.main()
