"""A conferência visual que falha fechada (esteira_nova visual_fechada, seção 4.5 do artigo do DW3: o Revisor aprovava sem
ler os quadros, e o dono conferia à mão). Sem banco:

    cd orchestrator && python3 -m unittest tests.test_visual_fechada
"""

import os
import unittest
from unittest import mock

from app import esteira_nova, graph

TICKET = {"kind": "projeto", "projeto": 9, "fase": "execucao", "item": "5"}
VISTO = {"imagem_mostra": "o boss inteiro", "criterio_pede": "o boss inteiro", "bate": True}


def critique(**extra):
    return {"verdict": "aprovar", "findings": [], **extra}


class Inconclusiva(unittest.TestCase):
    def test_sem_o_que_ver_nao_e_inconclusiva(self):
        self.assertIsNone(graph.visual_inconclusiva(critique()))

    def test_viu_e_bateu(self):
        self.assertIsNone(graph.visual_inconclusiva(critique(visual=VISTO, visual_exigido=True, visual_quadros=True, visual_vistos=3)))

    def test_nao_conseguiu_ver(self):
        c = critique(visual={**VISTO, "bate": None}, visual_exigido=True, visual_quadros=True, visual_vistos=0)
        self.assertIn("não conseguiu ver", graph.visual_inconclusiva(c))

    def test_sem_visual_preenchido(self):
        self.assertIn("não preencheu", graph.visual_inconclusiva(critique(visual_exigido=True)))

    def test_disse_que_bate_sem_abrir_quadro(self):
        c = critique(visual=VISTO, visual_exigido=True, visual_quadros=True, visual_vistos=0)
        self.assertIn("sem abrir nenhum quadro", graph.visual_inconclusiva(c))

    def test_sem_quadros_o_bate_vale(self):
        # Sem imagem na evidência, o critério de tela pode se provar pela RAM: não há quadro para abrir.
        c = critique(visual=VISTO, visual_exigido=True, visual_quadros=False, visual_vistos=0)
        self.assertIsNone(graph.visual_inconclusiva(c))

    def test_regressao_job_431_midia_duplicada(self):
        c = critique(visual=VISTO, visual_exigido=True, visual_quadros=True, visual_vistos=2,
                     visual_duplicados=[["evidencias/midia/m7-campo.gif", "evidencias/midia/m7-invocacao.gif"]])
        self.assertIn("m7-campo.gif = evidencias/midia/m7-invocacao.gif", graph.visual_inconclusiva(c))
        self.assertIn("visual_duplicados", graph.VISUAL_CAMPOS)

    def test_worker_antigo_sem_contagem_nao_acusa(self):
        self.assertIsNone(graph.visual_inconclusiva(critique(visual=VISTO, visual_exigido=True, visual_quadros=True)))

    def test_passo_que_falhou(self):
        self.assertIn("não rodou", graph.visual_inconclusiva(critique(visual_erro="sem resposta do worker")))


class ComVisual(unittest.TestCase):
    def test_falha_do_passo_marca_o_erro(self):
        with mock.patch.object(graph, "dispatch", side_effect=graph.StepFailed("critique-visual: sem resposta")), \
             mock.patch.object(graph.db, "event"):
            r = graph.com_visual({"id": 1}, "critique", {"veredito": "aprovar", "achados": []}, {})
        self.assertIn("sem resposta", r["visual_erro"])

    def test_leva_a_contagem_da_conferencia(self):
        v = {"so_visual": True, "veredito": "aprovar", "achados": [], "visual": VISTO, "visual_exigido": True,
             "visual_quadros": True, "visual_vistos": 0}
        with mock.patch.object(graph, "dispatch", return_value=v):
            r = graph.com_visual({"id": 1}, "critique", {"veredito": "aprovar", "achados": []}, {})
        self.assertEqual(r["visual_vistos"], 0)
        self.assertTrue(r["visual_exigido"])


def one(esteira):
    def f(sql, *a):
        if "esteira_nova" in sql:
            return {"esteira_nova": esteira}
        if "FROM projetos" in sql:
            return {"aprovacao_automatica": None}
        return {"ticket": TICKET}
    return f


class Revisao(unittest.TestCase):
    def review(self, esteira, c):
        with mock.patch.object(graph, "job_of", return_value={"id": 7, "repo": "r", "require_approval": False}), \
             mock.patch.object(graph.db, "one", side_effect=one(esteira)), \
             mock.patch.object(esteira_nova.db, "one", side_effect=one(esteira)), \
             mock.patch.object(graph.db, "event") as ev, mock.patch.object(graph.db, "set_job"), \
             mock.patch.object(graph.esteira, "regras", return_value={"auto_approve_score": 90}), \
             mock.patch.object(graph, "interrupt", return_value={"approved": False, "by": "pessoa"}) as humano:
            graph.review({"job_id": 7, "score": 95, "gates": {"ok": True}, "critique": c})
        return humano.called, " ".join(str(c.args) for c in ev.call_args_list)

    CEGA = critique(visual={**VISTO, "bate": None}, visual_exigido=True, visual_quadros=True, visual_vistos=0)

    def test_ligada_a_inconclusiva_espera_uma_pessoa(self):
        humano, eventos = self.review(["visual_fechada"], self.CEGA)
        self.assertTrue(humano)
        self.assertIn("inconclusiva", eventos)

    def test_desligada_junta_como_hoje(self):
        humano, _ = self.review([], self.CEGA)
        self.assertFalse(humano)

    def test_ligada_e_vista_junta(self):
        humano, _ = self.review(["visual_fechada"], critique(visual=VISTO, visual_exigido=True, visual_quadros=True, visual_vistos=2))
        self.assertFalse(humano)


class Interruptores(unittest.TestCase):
    def test_normalizar_recusa_nome_desconhecido(self):
        with self.assertRaises(ValueError):
            esteira_nova.normalizar(["visual_fechada", "inventada"])
        self.assertEqual(esteira_nova.normalizar(["visual_fechada", "visual_fechada"]), ["visual_fechada"])

    def test_fora_de_projeto_so_o_ambiente(self):
        with mock.patch.dict(os.environ, {"VVBUILDER_ESTEIRA_NOVA": ""}):
            self.assertFalse(esteira_nova.ligada({"kind": "github_issues"}, "visual_fechada"))
        with mock.patch.dict(os.environ, {"VVBUILDER_ESTEIRA_NOVA": "todas"}):
            self.assertTrue(esteira_nova.ligada({"kind": "github_issues"}, "visual_fechada"))

    def test_o_projeto_liga(self):
        with mock.patch.object(esteira_nova.db, "one", return_value={"esteira_nova": ["visual_fechada", "velha"]}), \
             mock.patch.dict(os.environ, {"VVBUILDER_ESTEIRA_NOVA": ""}):
            self.assertEqual(esteira_nova.ligadas(9), {"visual_fechada"})


if __name__ == "__main__":
    unittest.main()
