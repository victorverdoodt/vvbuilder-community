"""Esteira nova nota_viva no worker (nota_viva.py): a nota que chega com o passo rodando entra na sessão viva do agente,
na volta de ferramenta ou, urgente, na hora. DW3, 05/11: a nota 128 chegou ao 421 às 12:57 e o fix-7 desistiu às 12:59
sem lê-la. Sem rede:

    cd worker && python3 -m unittest discover tests
"""

import os
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import agents, caderno, nota_viva, notas_gerente, steps
from vvbuilder_worker.util import LimitReached

N1 = {"id": 1, "autor": "victor", "texto": "O time está no save da cena 3.", "criado": "2026-11-05T12:00:00Z"}
N2 = {"id": 2, "autor": "victor", "texto": "Não reverta o hook, ele é do critério.", "criado": "2026-11-05T12:57:00Z"}
N3 = {**N2, "id": 3, "urgente": True}


class Stream:
    def __init__(self, *kinds):
        self.events = [{"kind": k} for k in kinds]


class NotaViva(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.p = [mock.patch.object(caderno, "DATA", self.dir.name), mock.patch.dict(os.environ, {"WORKER_DATA": self.dir.name})]
        for p in self.p:
            p.start()
        os.environ.pop("VVBUILDER_INSIDE_SANDBOX", None)
        self.task = {"job": {"id": 421}, "projeto": {"id": 7, "item": "28"}, "notas_gerente": [N1], "nota_viva": True}
        notas_gerente.comecar(self.task)
        notas_gerente.gravar(self.task, [N1])
        steps.com_entrada("corrija", self.task)  # o prompt leva a N1

    def tearDown(self):
        for p in self.p:
            p.stop()
        self.dir.cleanup()
        notas_gerente._gravadas.clear()
        notas_gerente.comecar({})

    def test_entra_na_volta_de_ferramenta(self):
        v = nota_viva.Vigia()
        v.stream = Stream("tool_use")
        self.assertIsNone(v.check())  # nada novo
        notas_gerente.gravar(self.task, [N1, N2])
        self.assertIsNone(v.check())  # a ferramenta ainda roda
        v.stream.events.append({"kind": "tool_result"})
        self.assertTrue(v.check().startswith("nota do gerente 2:"))

    def test_gravacao_no_mesmo_tique_do_relogio(self):
        # Regressão (PC do Victor, 05/11): com o mtime igual ao da leitura anterior, a nota nova nunca era lida.
        v = nota_viva.Vigia()
        v.stream = Stream("tool_result")
        self.assertIsNone(v.check())
        antes = os.stat(notas_gerente._local.path)
        notas_gerente.gravar(self.task, [N1, N2])
        os.utime(notas_gerente._local.path, ns=(antes.st_atime_ns, antes.st_mtime_ns))
        self.assertTrue(v.check().startswith("nota do gerente 2:"))

    def test_urgente_entra_na_hora(self):
        v = nota_viva.Vigia()
        v.stream = Stream("tool_use")
        notas_gerente.gravar(self.task, [N1, N3])
        self.assertIn("(urgente)", v.check())

    def test_sem_volta_de_ferramenta_entra_depois_da_espera(self):
        v = nota_viva.Vigia()
        v.stream = Stream("text")
        notas_gerente.gravar(self.task, [N1, N2])
        self.assertIsNone(v.check())
        with mock.patch.object(nota_viva, "ESPERA_MAX_S", -1):
            self.assertIn("entra agora", v.check())

    def test_desligada_ou_outro_passo(self):
        self.assertTrue(notas_gerente.viva())
        notas_gerente.comecar({"job": {"id": 1}})  # o passo seguinte na mesma faixa, sem a esteira
        self.assertFalse(notas_gerente.viva())
        self.assertEqual(notas_gerente.pendentes(), [])

    def test_retoma_a_sessao_com_a_nota_e_pede_confirmacao(self):
        notas_gerente.gravar(self.task, [N1, N2])
        chamadas = []

        def tentativa(agent, prompt, repo, mcp, log, timeout, model, limits, resume, step, vigia, schema, extras, viva=None):
            chamadas.append({"prompt": prompt, "resume": resume, "viva": viva})
            if len(chamadas) == 1:
                e = LimitReached("nota do gerente 2: entra na sessão na volta de ferramenta")
                e.session, e.custo = "s1", 0.25
                raise e
            return 0, "feito", "", mock.Mock(session="s1", tool_calls=1)
        with mock.patch.object(agents, "_attempt", side_effect=tentativa):
            out = agents.run_agent("opencode", "corrija", "/r", None, lambda _: None, limits={"max_turns": 80, "budget_usd": 1.0})
        self.assertEqual(out, (0, "feito"))
        self.assertIsNotNone(chamadas[0]["viva"])
        self.assertEqual(chamadas[1]["resume"], "s1")
        self.assertIn("Não reverta o hook", chamadas[1]["prompt"])
        self.assertIn('"Li a nota"', chamadas[1]["prompt"])
        self.assertNotIn("cena 3", chamadas[1]["prompt"])  # a N1 já estava no prompt
        self.assertEqual(notas_gerente.pendentes(), [])  # entregue uma vez só

    def test_sem_a_esteira_nao_vigia(self):
        notas_gerente.comecar({**self.task, "nota_viva": False})
        steps.com_entrada("corrija", self.task)
        with mock.patch.object(agents, "_attempt", return_value=(0, "ok", "", mock.Mock(session="s", tool_calls=1))) as m:
            agents.run_agent("opencode", "corrija", "/r", None, lambda _: None)
        self.assertNotIn("viva", m.call_args.kwargs)

    def test_junto(self):
        self.assertIsNone(nota_viva.junto(None, None))
        self.assertEqual(nota_viva.junto(lambda: None, lambda: "b")(), "b")


if __name__ == "__main__":
    unittest.main()
