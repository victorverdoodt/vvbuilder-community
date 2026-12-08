"""O mecanismo compactar (compactar.py): o Fixer só continua a sessão enquanto o contexto cabe no limite e o modelo é o
mesmo. Job 186: o fix-2 em Opus releu 676K tokens da sessão do fix-1. Sem banco:

    cd orchestrator && python3 -m unittest tests.test_compactar
"""

import unittest
from unittest import mock

from app import compactar, mecanismos

JOB = {"id": 186, "repo": "r"}


def run(model="claude-sonnet-4-5-20250929", turns=10, entrada=0, cache=0, contexto=None):
    return {"model": model, "turns": turns, "input_tokens": entrada, "cache_read_tokens": cache, "cache_creation_tokens": 0,
            "data": {"session": "s1", **({"contexto": contexto} if contexto is not None else {})}}


class Motivo(unittest.TestCase):
    def test_contexto_medido_acima_do_limite(self):
        self.assertIn("61K", compactar.motivo(run(contexto=61_000), None, 60_000))
        self.assertIsNone(compactar.motivo(run(contexto=59_000), None, 60_000))

    def test_sem_medida_estima_pelos_totais(self):
        # fix-1 do 186: 423K lidos do cache em 12 turnos, ~70K no fim.
        self.assertEqual(compactar.contexto(run(turns=12, entrada=1_000, cache=423_000)), 70_666)
        self.assertIsNotNone(compactar.motivo(run(turns=12, entrada=1_000, cache=423_000), None, 60_000))
        self.assertIsNone(compactar.contexto(run(turns=0)))

    def test_modelo_mudou_de_familia(self):
        self.assertIn("modelo mudou", compactar.motivo(run(contexto=10), "opus", 60_000))
        self.assertIsNone(compactar.motivo(run(contexto=10), "sonnet", 60_000))  # o apelido é o mesmo modelo
        self.assertIsNone(compactar.motivo(run(model="deepseek/deepseek-chat", contexto=10), "deepseek-chat", 60_000))

    def test_sem_execucao_continua(self):
        self.assertIsNone(compactar.motivo(None, "opus", 60_000))


class Aplicar(unittest.TestCase):
    def aplicar(self, ultima, regras=None, modelo=None):
        with mock.patch.object(compactar, "ultima_execucao", return_value=ultima), \
             mock.patch.object(compactar.esteira, "regras", return_value=regras or {}), \
             mock.patch.object(compactar.db, "event") as ev:
            return compactar.aplicar(JOB, "fix-2", {"resume": "s1", "passagem": "p"}, modelo), ev

    def test_passou_do_limite_sessao_nova_com_a_passagem(self):
        extra, ev = self.aplicar(run(contexto=676_000), modelo="opus")
        self.assertIsNone(extra["resume"])
        self.assertEqual(extra["passagem"], "p")
        ev.assert_called_once()

    def test_dentro_do_limite_continua(self):
        extra, ev = self.aplicar(run(contexto=20_000))
        self.assertEqual(extra["resume"], "s1")
        ev.assert_not_called()

    def test_limite_padrao_deixa_retomar_a_sessao_media_do_dw3(self):
        # DW3, 10/11: com 60K nenhum fix retomava; a mediana do contexto da rodada anterior era de 224K.
        ds = "deepseek/deepseek-v4.1-flash"
        extra, _ = self.aplicar(run(model=ds, contexto=224_000), modelo=ds)
        self.assertEqual(extra["resume"], "s1")
        extra, _ = self.aplicar(run(model=ds, contexto=445_000), modelo=ds)
        self.assertIsNone(extra["resume"])

    def test_limite_cabe_na_janela_do_modelo(self):
        # Num modelo de 200K, 300K nunca dispararia: o limite fica em 70 % da janela.
        with mock.patch.object(compactar.esteira, "regras", return_value={}):
            self.assertEqual(compactar.limite(None, "deepseek/deepseek-v4.1-flash"), 300_000)
            self.assertEqual(compactar.limite(None, "claude-sonnet-4-6"), 140_000)
            self.assertEqual(compactar.limite(None, "claude-sonnet-4-6[1m]"), 300_000)
            self.assertEqual(compactar.limite(None, "modelo-desconhecido"), 140_000)
        extra, _ = self.aplicar(run(contexto=150_000), modelo="sonnet")
        self.assertIsNone(extra["resume"])

    def test_limite_da_regra(self):
        extra, _ = self.aplicar(run(contexto=20_000), regras={"compactar_limite": 15_000})
        self.assertIsNone(extra["resume"])

    def test_erro_ao_ler_continua_como_antes(self):
        with mock.patch.object(compactar, "ultima_execucao", side_effect=RuntimeError("x")), mock.patch.object(compactar.db, "log"):
            self.assertEqual(compactar.aplicar(JOB, "fix-2", {"resume": "s1"}, None)["resume"], "s1")


class NoPayload(unittest.TestCase):
    def payload(self, mec):
        from app import graph, projetos
        extra = {"iteration": 2, "resume": "s1", "prompt": "p"}
        with mock.patch.object(graph.esteira, "aplicar_perfil", side_effect=lambda j, s, e: ({"model": "opus"}, e)), \
             mock.patch.object(projetos, "modelo_do_item", return_value=None), \
             mock.patch.object(graph.mecanismos, "do_job", return_value=mec), \
             mock.patch("app.grafo_despacho.budget.check", return_value={}), \
             mock.patch("app.grafo_despacho.memory.block", return_value=""), \
             mock.patch("app.grafo_despacho.esteira_nova.ligada", return_value=False), \
             mock.patch("app.grafo_despacho.notas_gerente.do_job", return_value=None), \
             mock.patch.object(graph, "notas_do_item", return_value=None), mock.patch.object(graph.db, "one", return_value={}), \
             mock.patch.object(compactar, "ultima_execucao", return_value=run(contexto=676_000)), \
             mock.patch.object(compactar.esteira, "regras", return_value={}), mock.patch.object(compactar.db, "event"):
            return graph.extra_do_passo(JOB, {}, "fix-2", "fix", extra)[1]

    def test_so_com_a_chave_ligada(self):
        self.assertIsNone(self.payload({"compactar": True})["resume"])
        self.assertEqual(self.payload({})["resume"], "s1")


class Chave(unittest.TestCase):
    def test_ligado_por_padrao_e_aceito_no_benchmark(self):
        self.assertIn("compactar", mecanismos.NOMES)
        self.assertTrue(mecanismos.padrao()["compactar"])  # ligado em 06/11, depois do benchmark sintético
        self.assertEqual(mecanismos.limpar({"compactar": 1}), {"compactar": True})


if __name__ == "__main__":
    unittest.main()
