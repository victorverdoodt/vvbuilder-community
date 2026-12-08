"""Nota do gerente no worker (notas_gerente.py): o arquivo no caderno do item, o prompt do passo, as notas novas que a
continuação do agente recebe e o ping do log que as traz com o passo rodando. Sem rede:

    cd worker && python3 -m unittest discover tests
"""

import os
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import agents, caderno, notas_gerente, steps
from vvbuilder_worker.util import TaskLog, LimitReached

N1 = {"id": 1, "autor": "victor", "texto": "O time está no save da cena 3, não no do boot.", "criado": "2026-11-01T17:00:00Z"}
N2 = {"id": 2, "autor": "victor", "texto": "Use o state cena3.sav do caderno.", "criado": "2026-11-01T17:10:00Z"}


class Notas(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.p = [mock.patch.object(caderno, "DATA", self.dir.name), mock.patch.dict(os.environ, {"WORKER_DATA": self.dir.name})]
        for p in self.p:
            p.start()
        os.environ.pop("VVBUILDER_INSIDE_SANDBOX", None)
        self.task = {"job": {"id": 305}, "projeto": {"id": 9, "item": "4"}, "notas_gerente": [N1]}

    def tearDown(self):
        for p in self.p:
            p.stop()
        self.dir.cleanup()
        notas_gerente._gravadas.clear()

    def test_arquivo_no_caderno_do_item(self):
        self.assertTrue(notas_gerente.gravar(self.task, [N1]))
        self.assertFalse(notas_gerente.gravar(self.task, [N1]))  # nada mudou
        path = os.path.join(caderno.pasta(self.task), "NOTAS-GERENTE.md")
        self.assertIn("cena 3", open(path).read())
        self.assertTrue(notas_gerente.gravar(self.task, [N1, N2]))
        self.assertIn("cena3.sav", open(path).read())

    def test_job_comum_grava_na_pasta_do_job(self):
        task = {"job": {"id": 7}, "notas_gerente": [N1]}
        notas_gerente.gravar(task, [N1])
        self.assertTrue(os.path.exists(os.path.join(self.dir.name, "work", "job-7", ".vvbuilder", "NOTAS-GERENTE.md")))

    def test_prompt_e_continuacao_com_as_notas_novas(self):
        notas_gerente.gravar(self.task, [N1])
        prompt = steps.com_entrada("faça X", self.task)
        self.assertIn("cena 3", prompt)
        self.assertIn("NOTAS-GERENTE.md", prompt)
        self.assertEqual(notas_gerente.notas_novas(), "")  # a única nota já estava no prompt
        notas_gerente.gravar(self.task, [N1, N2])
        novas = notas_gerente.notas_novas()
        self.assertIn("cena3.sav", novas)
        self.assertNotIn("cena 3,", novas)
        self.assertEqual(notas_gerente.notas_novas(), "")  # já entregue

    def test_sem_nota_job_comum_fica_igual(self):
        self.assertEqual(steps.com_entrada("faça X", {"job": {"id": 1}}), "faça X")
        self.assertEqual(notas_gerente.com_notas("revise", {"job": {"id": 1}}), "revise")
        self.assertIn("cena 3", notas_gerente.com_notas("revise", {"job": {"id": 1}, "notas_gerente": [N1]}))

    def test_continuacao_por_turnos_leva_a_nota_nova(self):
        notas_gerente.gravar(self.task, [N1])
        steps.com_entrada("faça X", self.task)
        notas_gerente.gravar(self.task, [N1, N2])
        prompts = []

        class Stream:
            session, tool_calls, turns, cost = "s1", [1], 3, None

        def tentativa(agent, prompt, *a, **k):
            prompts.append(prompt)
            if len(prompts) == 1:
                e = LimitReached("teto de turnos")
                e.session = "s1"
                raise e
            return 0, "ok", "", Stream()

        with mock.patch.object(agents, "_attempt", side_effect=tentativa), mock.patch.object(agents, "continuar_no_teto", return_value=True):
            agents.run_agent("claude", "faça X", self.dir.name, None, lambda l: None, limits={"max_turns": 10})
        self.assertIn("cena3.sav", prompts[1])


class Ping(unittest.TestCase):
    def test_resposta_do_ping_entrega_as_notas(self):
        recebidas = []
        log = TaskLog(lambda lines: {"ok": True, "notas_gerente": [N1]}, ping=False)
        log.ao_notas = recebidas.append
        log("linha")
        log.flush()
        log.close()
        self.assertEqual(recebidas[0], [N1])


if __name__ == "__main__":
    unittest.main()
