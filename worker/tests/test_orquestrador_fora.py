"""O orquestrador fora do ar no meio de um passo (DW3, 04/11: o fix-2 do 420 caiu com "<urlopen error [Errno 111]
Connection refused>" no reinício do orquestrador, contou como falha do código e o item abriu o 422 do zero). O resultado
pronto espera o orquestrador voltar; o passo que caiu por isso vai como infraestrutura. Sem rede:

    cd worker && python3 -m unittest discover tests
"""

import os
import re
import tempfile
import unittest
import urllib.error
from unittest import mock

from vvbuilder_worker import main, steps, util

RECUSADO = urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))
# O que o orquestrador usa para ver a falha de máquina (orchestrator/app/projetos.py POR_TEMPO, a parte que vale aqui).
INFRA = re.compile(r"infraestrutura", re.I)


class Base(unittest.TestCase):
    def setUp(self):
        self.pedidos = []
        sono = mock.patch.object(main.time, "sleep")
        self.sono = sono.start()
        self.addCleanup(sono.stop)

    def api(self, *falhas):
        restantes = list(falhas)

        def chamar(method, path, body=None):
            self.pedidos.append((method, path, body))
            if path.endswith("/complete") and restantes:
                raise restantes.pop(0)
            return {}
        return mock.patch.object(main, "api", side_effect=chamar)

    def entregues(self):
        return [b for _, p, b in self.pedidos if p.endswith("/complete")]


class Entrega(Base):
    def test_espera_o_orquestrador_voltar_e_entrega(self):
        with self.api(RECUSADO, util.HttpError(502, "bad gateway", "http://o/api/worker/tasks/5/complete")):
            main.complete(5, {"ok": True, "result": {"x": 1}})
        self.assertEqual(len(self.entregues()), 3)
        self.assertEqual(self.entregues()[-1]["result"], {"x": 1})
        self.assertEqual(self.sono.call_count, 2)

    def test_desiste_depois_do_prazo(self):
        with mock.patch.object(main, "ENTREGA_ESPERA_S", 0), self.api(RECUSADO, RECUSADO):
            with self.assertRaises(urllib.error.URLError):
                main.complete(5, {"ok": True})

    def test_lease_vencido_e_erro_do_passo_nao_repetem(self):
        with self.api(util.HttpError(409, "outro", "u")):
            main.complete(5, {"ok": True})
        with self.api(util.HttpError(422, "inválido", "u")), self.assertRaises(util.HttpError):
            main.complete(5, {"ok": True})
        self.assertEqual(len(self.entregues()), 2)

    def test_erro_do_passo(self):
        self.assertRegex(main.erro_do_passo(RECUSADO), INFRA)
        # O erro que volta do sandbox como texto.
        self.assertRegex(main.erro_do_passo(RuntimeError("<urlopen error [Errno 111] Connection refused>")), INFRA)
        self.assertEqual(main.erro_do_passo(RuntimeError("O agente saiu com 2")), "O agente saiu com 2")
        self.assertEqual(main.erro_do_passo(util.HttpError(404, "não há", "u")), "HTTP 404 em u: não há")

    def test_bug_do_worker_e_infraestrutura(self):
        # DW3, 07/11: o NameError do agente_remoto no main.py gastou as 3 tentativas do item 68.
        def quebrado():
            return agente_que_nao_existe  # noqa: F821
        try:  # o erro nasce numa "linha" do main.py do worker
            exec(compile("agente_remoto.ligado('r')", main.__file__, "exec"), {})
        except NameError as e:
            self.assertRegex(main.erro_do_passo(e), INFRA)
            self.assertIn("NameError", main.erro_do_passo(e))
        # O mesmo tipo de erro nascido fora do pacote (aqui, no teste) segue como erro do passo.
        try:
            quebrado()
        except NameError as e:
            self.assertNotRegex(main.erro_do_passo(e), INFRA)
        self.assertEqual(main.erro_do_passo(RuntimeError("x")), "x")


class Passo(Base):
    def executar(self, dispatch, *falhas):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        task = {"id": 41, "key": "fix-2", "step": "fix", "job": {"id": 420, "agent": "claude-code"}, "repo": {"name": "d/r"}}
        with self.api(*falhas), mock.patch.object(steps, "dispatch", side_effect=dispatch), mock.patch.object(steps, "DATA", d.name), \
                mock.patch.object(main.sandbox, "isolated", return_value=False), \
                mock.patch.object(steps, "tenant", return_value=None), mock.patch.object(main, "restore_checkpoint"), \
                mock.patch.object(main, "save_checkpoint"), mock.patch.object(main.visao, "relatar"):
            main.execute(task)

    def test_resultado_pronto_chega_depois_que_o_orquestrador_volta(self):
        self.executar(lambda task, log, upload: {"summary": "corrigi"}, RECUSADO)
        self.assertEqual([b["ok"] for b in self.entregues()], [True, True])
        self.assertEqual(self.entregues()[-1]["result"]["summary"], "corrigi")

    def test_passo_que_caiu_pelo_orquestrador_vai_como_infraestrutura(self):
        def dispatch(task, log, upload):
            raise RECUSADO
        self.executar(dispatch)
        (fim,) = self.entregues()
        self.assertFalse(fim["ok"])
        self.assertRegex(fim["error"], INFRA)


if __name__ == "__main__":
    unittest.main()


class NoMeioDoPasso(unittest.TestCase):
    """O update só do orquestrador não pausa mais os passos: o patch da rodada e o custo do agente, mandados no meio do
    passo, também esperam ele voltar, em vez de o passo cair como infraestrutura."""

    def setUp(self):
        sono = mock.patch.object(main.time, "sleep")
        self.sono = sono.start()
        self.addCleanup(sono.stop)

    def test_espera_e_chama_de_novo(self):
        chamadas = []

        def chamar():
            chamadas.append(1)
            if len(chamadas) < 3:
                raise RECUSADO
            return {"id": 7}
        self.assertEqual(main.esperando(chamar, "passo 41, fix-2.patch"), {"id": 7})
        self.assertEqual(len(chamadas), 3)

    def test_erro_de_verdade_sobe_na_hora(self):
        for erro in (util.HttpError(409, "outro", "u"), util.HttpError(413, "grande", "u"), ValueError("x")):
            chamadas = []

            def chamar():
                chamadas.append(1)
                raise erro
            with self.assertRaises(type(erro)):
                main.esperando(chamar, "x")
            self.assertEqual(len(chamadas), 1)

    def test_prazo(self):
        with mock.patch.object(main, "ENTREGA_ESPERA_S", 0), self.assertRaises(urllib.error.URLError):
            main.esperando(lambda: (_ for _ in ()).throw(RECUSADO), "x")
