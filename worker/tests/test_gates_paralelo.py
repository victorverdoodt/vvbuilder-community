"""Os grupos de teste em paralelo (manifest test.paralelo, steps.testes_por_grupo): rodam juntos até a largura pedida,
cada um com a sua saída e o seu resultado, na ordem do manifesto; o cancelamento do passo chega às threads; e
test.paralelo inválido é recusado (DW3, 03/11: os grupos somavam ~450 s por rodada):

    cd worker && python3 -m unittest discover tests
"""

import json
import os
import tempfile
import threading
import time
import unittest

from vvbuilder_worker import manifest, steps, util

DORME = "import time, sys; time.sleep(1.0); print('fim', sys.argv[1]); sys.exit(int(sys.argv[2]))"


def vvb(paralelo=None, n=3, falha=None):
    teste = {"command": ["true"], "grupos": [
        {"nome": f"g{i}", "command": ["python3", "-c", DORME, f"g{i}", "1" if i == falha else "0"], "depende": [f"t{i}.py"]}
        for i in range(n)]}
    if paralelo is not None:
        teste["paralelo"] = paralelo
    return {"app": {"command": ["true"]}, "test": teste}


class Paralelo(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()
        util.watch_cancel(None)

    def gate(self, dados, log=None):
        with open(os.path.join(self.repo, "vvbuilder.json"), "w") as f:
            json.dump(dados, f)
        spec = manifest.load(self.repo)
        linhas = []
        inicio = time.monotonic()
        r = steps.testes_por_grupo(self.repo, spec, manifest.Context(0), log or linhas.append, {})
        return r, time.monotonic() - inicio, linhas

    def test_um_a_um_por_padrao(self):
        r, dt, _ = self.gate(vvb())
        self.assertGreaterEqual(dt, 3.0)
        self.assertTrue(r["ok"])

    def test_juntos_com_saida_e_ordem_de_cada_grupo(self):
        r, dt, linhas = self.gate(vvb(paralelo=3, falha=1))
        self.assertLess(dt, 2.5)
        self.assertEqual(list(r["grupos"]), ["g0", "g1", "g2"])
        self.assertEqual([g["ok"] for g in r["grupos"].values()], [True, False, True])
        self.assertFalse(r["ok"])
        saida = r["output"]
        self.assertLess(saida.index("== g0"), saida.index("== g1"))
        self.assertLess(saida.index("== g1"), saida.index("== g2"))
        self.assertIn("== g1 (saiu com 1)", saida)
        self.assertTrue(any(l.startswith("[g2] fim g2") for l in linhas))

    def test_o_grupo_que_falha_avisa_na_hora(self):
        # O Revisor em paralelo para no primeiro grupo reprovado, sem esperar os outros (paralelo.Revisor.gate_falhou).
        with open(os.path.join(self.repo, "vvbuilder.json"), "w") as f:
            json.dump(vvb(paralelo=3, falha=1), f)
        avisos = []
        r = steps.testes_do_gate({"cache_gates": None}, self.repo, manifest.load(self.repo), manifest.Context(0),
                                 lambda _: None, ao_falhar=avisos.append)
        self.assertFalse(r["ok"])
        self.assertEqual(avisos, ["tests/g1"])

    def test_largura_limita_quantos_rodam(self):
        _, dt, _ = self.gate(vvb(paralelo=2, n=4))
        self.assertGreaterEqual(dt, 2.0)
        self.assertLess(dt, 3.5)

    def test_cancelamento_chega_aos_grupos(self):
        ev = threading.Event()
        util.watch_cancel(ev)
        threading.Timer(0.3, ev.set).start()
        with self.assertRaises(util.Cancelled):
            self.gate(vvb(paralelo=3))

    def test_suite_inteira_pelos_grupos_com_paralelo(self):
        dados = vvb(paralelo=3)
        dados["test"]["command"] = ["python3", "-c", "import sys; sys.exit(7)"]  # não roda: os grupos são a suíte
        with open(os.path.join(self.repo, "vvbuilder.json"), "w") as f:
            json.dump(dados, f)
        spec = manifest.load(self.repo)
        inicio = time.monotonic()
        r = steps.testes_do_gate({"cache_gates": None}, self.repo, spec, manifest.Context(0), lambda _: None)
        self.assertLess(time.monotonic() - inicio, 2.5)
        self.assertTrue(r["ok"])
        self.assertEqual(list(r["grupos"]), ["g0", "g1", "g2"])

    def test_sem_paralelo_a_suite_inteira_e_o_comando(self):
        dados = vvb()
        dados["test"]["command"] = ["python3", "-c", "import sys; sys.exit(7)"]
        with open(os.path.join(self.repo, "vvbuilder.json"), "w") as f:
            json.dump(dados, f)
        r = steps.testes_do_gate({"cache_gates": None}, self.repo, manifest.load(self.repo), manifest.Context(0), lambda _: None)
        self.assertEqual(r["exitCode"], 7)

    def test_paralelo_invalido(self):
        for ruim in (0, 9, "3", True):
            with self.assertRaises(manifest.ManifestError):
                self.gate(vvb(paralelo=ruim))


if __name__ == "__main__":
    unittest.main()
