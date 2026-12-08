"""Cache dos testes dos gates (cache_gates.py, manifest.grupos, steps.testes_por_grupo): a chave muda com o que o grupo
exercita, com o vvbuilder.json e com a entrada; só o que passou entra; gate completo e cache desligado rodam tudo:

    cd worker && python3 -m unittest discover tests
"""

import json
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import cache_gates, manifest, steps

VVB = {"app": {"command": ["true"]}, "test": {"command": ["python3", "-c", "pass"], "grupos": [
    {"nome": "m1", "command": ["python3", "-c", "pass"], "depende": ["tests/test_m1.py", "harness/**"]},
    {"nome": "m2", "command": ["python3", "-c", "import sys; sys.exit(1)"], "depende": ["tests/test_m2.py"]}]}}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = os.path.join(self.tmp.name, "repo")
        self.entrada = os.path.join(self.tmp.name, "entrada")
        for d in ("tests", "harness/sub", self.entrada):
            os.makedirs(os.path.join(self.repo, d) if not d.startswith("/") else d, exist_ok=True)
        self.escrever("vvbuilder.json", json.dumps(VVB))
        self.escrever("tests/test_m1.py", "x = 1")
        self.escrever("tests/test_m2.py", "y = 1")
        self.escrever("harness/sub/ram.py", "z = 1")
        pathlib.Path(self.entrada, "jogo.bin").write_bytes(b"rom")
        self.cache = mock.patch.object(cache_gates, "ARQUIVO", os.path.join(self.tmp.name, "gate-cache.json"))
        self.cache.start()

    def tearDown(self):
        self.cache.stop()
        self.tmp.cleanup()

    def escrever(self, rel, texto):
        pathlib.Path(self.repo, rel).write_text(texto)

    def grupos(self):
        return [g["raw"] for g in manifest.load(self.repo).grupos]


class Chave(Base):
    def test_muda_com_o_que_o_grupo_exercita(self):
        antes = cache_gates.consultar(self.repo, self.grupos(), self.entrada)[0]
        self.escrever("tests/test_m2.py", "y = 2")
        depois = cache_gates.consultar(self.repo, self.grupos(), self.entrada)[0]
        self.assertEqual(antes["m1"], depois["m1"])
        self.assertNotEqual(antes["m2"], depois["m2"])
        self.escrever("harness/sub/ram.py", "z = 2")
        self.assertNotEqual(depois["m1"], cache_gates.consultar(self.repo, self.grupos(), self.entrada)[0]["m1"])

    def test_vvbuilder_json_e_entrada_invalidam_tudo(self):
        antes = cache_gates.consultar(self.repo, self.grupos(), self.entrada)[0]
        self.escrever("vvbuilder.json", json.dumps({**VVB, "setup": [{"command": ["true"]}]}))
        meio = cache_gates.consultar(self.repo, self.grupos(), self.entrada)[0]
        pathlib.Path(self.entrada, "bios.bin").write_bytes(b"bios")
        depois = cache_gates.consultar(self.repo, self.grupos(), self.entrada)[0]
        for g in ("m1", "m2"):
            self.assertEqual(len({antes[g], meio[g], depois[g]}), 3)

    def test_so_o_que_passou_entra(self):
        chaves, acertos = cache_gates.consultar(self.repo, self.grupos(), self.entrada)
        self.assertEqual(acertos, {})
        cache_gates.gravar(chaves, {"gates": {"tests": {"grupos": {"m1": {"ok": True, "segundos": 120}, "m2": {"ok": False}}}}}, 40)
        _, acertos = cache_gates.consultar(self.repo, self.grupos(), self.entrada)
        self.assertEqual(list(acertos), ["m1"])
        self.assertEqual(acertos["m1"]["job"], 40)


class Gate(Base):
    def rodar(self, task):
        spec = manifest.load(self.repo)
        ctx = manifest.Context(0)
        acertos = steps.acertos_do_cache(task, self.repo, spec, lambda _: None)
        return acertos, (steps.testes_por_grupo(self.repo, spec, ctx, lambda _: None, acertos) if acertos is not None else None)

    def test_pula_o_aprovado_e_roda_o_resto(self):
        with mock.patch.object(steps.entrada, "local", return_value=self.entrada):
            chaves, _ = cache_gates.consultar(self.repo, self.grupos(), self.entrada)
            cache_gates.gravar(chaves, {"gates": {"tests": {"grupos": {"m1": {"ok": True, "segundos": 90}}}}}, 40)
            task = {"cache_gates": "ligado", "job": {"id": 41}}
            _, tests = self.rodar(task)
        self.assertEqual(tests["grupos"]["m1"], {"ok": True, "reaproveitado": 40, "segundos": 90})
        self.assertFalse(tests["grupos"]["m2"]["ok"])
        self.assertFalse(tests["ok"])
        self.assertEqual(tests["cache"], {"acertos": 1, "segundos_poupados": 90.0})
        self.assertEqual(set(task["_cache_chaves"]), {"m1", "m2"})

    def test_completo_e_desligado_rodam_o_comando_inteiro(self):
        for modo in ("completo", None):
            self.assertIsNone(self.rodar({"cache_gates": modo, "job": {"id": 1}})[0])

    def gate(self, task):
        spec = manifest.load(self.repo)
        linhas = []
        with mock.patch.object(steps.entrada, "local", return_value=self.entrada):
            return steps.testes_do_gate(task, self.repo, spec, manifest.Context(0), linhas.append), linhas

    def aprovar_m1(self):
        chaves, _ = cache_gates.consultar(self.repo, self.grupos(), self.entrada)
        cache_gates.gravar(chaves, {"gates": {"tests": {"grupos": {"m1": {"ok": True, "segundos": 90}}}}}, 40)

    def test_correcao_do_gate_completo_acha_a_falha_sem_rodar_a_suite_inteira(self):
        self.aprovar_m1()
        tests, linhas = self.gate({"cache_gates": "completo", "iteration": 1, "job": {"id": 41}})
        self.assertFalse(tests["ok"])
        self.assertEqual(tests["grupos"]["m1"]["reaproveitado"], 40)
        self.assertNotIn("incremental", tests)
        self.assertFalse(any("suíte inteira" in l for l in linhas))

    def test_correcao_do_gate_completo_que_passa_roda_a_suite_inteira(self):
        vvb = json.loads(json.dumps(VVB))
        vvb["test"]["grupos"][1]["command"] = ["python3", "-c", "pass"]
        vvb["test"]["command"] = ["python3", "-c", "import sys; sys.exit(3)"]  # a suíte pega o que os grupos não pegam
        self.escrever("vvbuilder.json", json.dumps(vvb))
        self.aprovar_m1()
        tests, _ = self.gate({"cache_gates": "completo", "iteration": 2, "job": {"id": 41}})
        self.assertEqual((tests["ok"], tests["exitCode"], tests["incremental"]), (False, 3, True))
        self.assertEqual(list(tests["grupos"]), ["m2"])
        # A primeira passada do gate completo roda direto a suíte inteira.
        tests, _ = self.gate({"cache_gates": "completo", "iteration": 0, "job": {"id": 41}})
        self.assertEqual((tests["exitCode"], "grupos" in tests), (3, False))
        # No sandbox, sem nada reaproveitável, também direto.
        tests, _ = self.gate({"cache_gates": "completo", "iteration": 1, "_cache_gates": {}, "job": {"id": 41}})
        self.assertNotIn("grupos", tests)

    def test_no_sandbox_sem_a_consulta_do_worker_roda_todos(self):
        with mock.patch.dict(os.environ, {"VVBUILDER_INSIDE_SANDBOX": "1"}):
            self.assertEqual(self.rodar({"cache_gates": "ligado", "job": {"id": 1}})[0], {})
            self.assertEqual(self.rodar({"cache_gates": "ligado", "_cache_gates": {"m1": {"job": 3}}, "job": {"id": 1}})[0], {"m1": {"job": 3}})


class Manifesto(unittest.TestCase):
    def test_grupos_validados(self):
        with tempfile.TemporaryDirectory() as d:
            for grupos, erro in [([{"nome": "a", "command": ["x"]}], "depende"), ([{"nome": "a b", "command": ["x"], "depende": ["t"]}], "nome"),
                                 ([{"nome": "a", "command": ["x"], "depende": ["../fora"]}], "depende")]:
                pathlib.Path(d, "vvbuilder.json").write_text(json.dumps({"app": {"command": ["x"]}, "test": {"command": ["x"], "grupos": grupos}}))
                with self.assertRaisesRegex(manifest.ManifestError, erro):
                    manifest.load(d)


if __name__ == "__main__":
    unittest.main()
