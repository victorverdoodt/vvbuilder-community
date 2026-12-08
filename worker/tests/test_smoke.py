"""A evidência barata antes da suíte (esteira nova smoke_antes, seção 4.5 do artigo do DW3: no job 417 a suíte inteira
rodou com a evidência já dizendo nao_alcancado). O smoke do vvbuilder.json roda antes dos testes; o que ele mostra que
não alcançou vai ao Fixer sem a suíte nem o contrato.

    cd worker && python3 -m unittest tests.test_smoke
"""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import manifest, steps

GRAVA = ("import json,os,sys; os.makedirs('evidencias', exist_ok=True); "
         "json.dump({'resultado': sys.argv[1]}, open('evidencias/item.json', 'w'))")


def vvbuilder_json(repo, smoke):
    with open(os.path.join(repo, "vvbuilder.json"), "w") as f:
        json.dump({"app": {"command": ["true"]}, "test": {"command": ["true"]}, **({"smoke": smoke} if smoke else {})}, f)


class Manifesto(unittest.TestCase):
    def setUp(self):
        self.repo = tempfile.mkdtemp()

    def test_le_o_smoke_com_os_padroes(self):
        vvbuilder_json(self.repo, {"command": ["python3", "s.py"], "evidencia": "evidencias/*.json"})
        sm = manifest.load(self.repo).smoke
        self.assertEqual((sm["step"].command, sm["step"].timeout, sm["evidencia"], sm["campo"], sm["falha_se"]),
                         (["python3", "s.py"], 300, ["evidencias/*.json"], "resultado", ["nao_alcancado"]))

    def test_sem_smoke(self):
        vvbuilder_json(self.repo, None)
        self.assertIsNone(manifest.load(self.repo).smoke)

    def test_recusa_caminho_absoluto_e_campo_estranho(self):
        for ruim in ({"command": ["x"], "evidencia": ["/etc/x.json"]}, {"command": ["x"], "campo": "a.b"}, {"command": "x"}):
            vvbuilder_json(self.repo, ruim)
            with self.assertRaises(manifest.ManifestError):
                manifest.load(self.repo)


class Gate(unittest.TestCase):
    def setUp(self):
        self.repo = tempfile.mkdtemp()
        self.logs = []

    def smoke(self, resultado, codigo=0):
        cmd = [sys.executable, "-c", GRAVA + f"; sys.exit({codigo})", resultado]
        vvbuilder_json(self.repo, {"command": cmd, "evidencia": ["evidencias/*.json"]})
        spec = manifest.load(self.repo)
        return steps.smoke_do_gate(self.repo, spec.smoke, manifest.Context(0), self.logs.append)

    def test_nao_alcancado_falha(self):
        r = self.smoke("nao_alcancado")
        self.assertFalse(r["ok"])
        self.assertEqual(r["nao_alcancado"], ["evidencias/item.json: resultado = nao_alcancado"])
        self.assertIn("não foi alcançado", r["output"])

    def test_alcancado_passa(self):
        self.assertTrue(self.smoke("alcancado")["ok"])

    def test_comando_com_erro_falha(self):
        self.assertFalse(self.smoke("alcancado", 1)["ok"])

    def test_json_antigo_nao_decide(self):
        os.makedirs(os.path.join(self.repo, "evidencias"))
        velho = os.path.join(self.repo, "evidencias", "outro.json")
        with open(velho, "w") as f:
            json.dump({"resultado": "nao_alcancado"}, f)
        os.utime(velho, (1, 1))
        self.assertTrue(self.smoke("alcancado")["ok"])


class DoItem(unittest.TestCase):
    def test_o_do_item_troca_o_comando_e_herda_o_resto(self):
        repo = tempfile.mkdtemp()
        vvbuilder_json(repo, {"command": ["a"], "evidencia": ["evidencias/*.json"], "campo": "status"})
        spec = manifest.load(repo)
        sm = steps.smoke_do_item({"smoke_item": {"command": ["b"], "env": {"X": "1"}}}, spec)
        self.assertEqual((sm["step"].command, sm["step"].env, sm["campo"], sm["evidencia"]), (["b"], {"X": "1"}, "status", ["evidencias/*.json"]))
        self.assertIs(steps.smoke_do_item({}, spec), spec.smoke)

    def test_so_o_do_item(self):
        repo = tempfile.mkdtemp()
        vvbuilder_json(repo, None)
        sm = steps.smoke_do_item({"smoke_item": {"command": ["b"]}}, manifest.load(repo))
        self.assertEqual((sm["step"].command, sm["campo"]), (["b"], "resultado"))


class NoPasso(unittest.TestCase):
    """_step_gates: com smoke_antes e o smoke falhando, nem os testes nem o contrato rodam."""

    def setUp(self):
        self.repo = tempfile.mkdtemp()
        cmd = [sys.executable, "-c", GRAVA, "nao_alcancado"]
        vvbuilder_json(self.repo, {"command": cmd, "evidencia": ["evidencias/*.json"]})
        self.task = {"step": "gates", "job": {"id": 3, "agent": "simulado"}, "repo": {"default_branch": "main"}, "iteration": 0}

    def gates(self, task):
        real = steps.run
        cli = lambda cmd, *a, **k: (0, "ok") if cmd and cmd[0] == "node" else real(cmd, *a, **k)
        with mock.patch.object(steps, "workdir", return_value=self.repo), mock.patch.object(steps, "project_of", return_value={}), \
                mock.patch.object(steps, "run", side_effect=cli), mock.patch.object(steps, "audit"), \
                mock.patch.object(steps, "testes_do_gate", return_value={"ok": True}) as testes, \
                mock.patch.object(steps, "contract_against_app", return_value=({"ok": True}, None)) as contrato:
            r = steps._step_gates(task, lambda line: None, lambda *a: None)
        return r, testes.called, contrato.called

    def test_smoke_que_falha_pula_a_suite(self):
        r, testes, contrato = self.gates({**self.task, "smoke_antes": True})
        self.assertFalse(r["ok"])
        self.assertFalse(r["gates"]["smoke"]["ok"])
        self.assertFalse(testes or contrato)

    def test_smoke_do_item_invalido_falha_o_gate(self):
        r, testes, _ = self.gates({**self.task, "smoke_antes": True, "smoke_item": {"command": "texto"}})
        self.assertIn("smoke.command", r["gates"]["smoke"]["output"])
        self.assertFalse(testes)

    def test_sem_a_esteira_nova_nao_roda(self):
        r, testes, contrato = self.gates(self.task)
        self.assertNotIn("smoke", r["gates"])
        self.assertTrue(testes and contrato)


if __name__ == "__main__":
    unittest.main()
