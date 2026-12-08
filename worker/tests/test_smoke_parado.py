"""O smoke que não progride falha antes do teto (smoke.parado_s e smoke.progresso; DW3, 05/11: o smoke do 423 ficou
644 s sem jogada nova até o teto de 900 s, e falhou em 11 de 12 rodadas).

    cd worker && python3 -m unittest tests.test_smoke_parado
"""

import json
import os
import sys
import tempfile
import time
import unittest

from vvbuilder_worker import manifest, steps

# Grava a evidência parcial, imprime duas jogadas e trava (sem jogada nova, mas ainda falando).
TRAVA = ("import json,os,sys,time; os.makedirs('evidencias', exist_ok=True); "
         "json.dump({'status': 'em_curso', 'turno': 2}, open('evidencias/m6.json', 'w')); "
         "print('{\"evento\": \"requisicao\", \"rota\": \"/a/moves\"}', flush=True); "
         "print('{\"evento\": \"requisicao\", \"rota\": \"/a/moves\"}', flush=True)\n"
         "for i in range(200):\n    print('esperando a ponte', flush=True); time.sleep(0.1)")
# Uma jogada a cada 0,2 s por 2 s, e termina com a evidência alcançada.
JOGA = ("import json,os,time; os.makedirs('evidencias', exist_ok=True)\n"
        "for i in range(10):\n    print('{\"evento\": \"requisicao\", \"rota\": \"/a/moves\"}', flush=True); time.sleep(0.2)\n"
        "json.dump({'status': 'alcancado'}, open('evidencias/m6.json', 'w'))")
PROGRESSO = r'"rota": "[^"]*/moves"'


def smoke(repo, codigo, **extra):
    with open(os.path.join(repo, "vvbuilder.json"), "w") as f:
        json.dump({"app": {"command": ["true"]}, "test": {"command": ["true"]},
                   "smoke": {"command": [sys.executable, "-c", codigo], "evidencia": ["evidencias/*.json"], "campo": "status",
                             "timeoutSeconds": 60, "parado_s": 10, "progresso": PROGRESSO}}, f)
    sm = manifest.load(repo).smoke
    return {**sm, **extra}


class SmokeParado(unittest.TestCase):
    def setUp(self):
        self.repo = tempfile.mkdtemp()
        self.logs = []

    def test_le_parado_s_e_progresso(self):
        sm = smoke(self.repo, "pass")
        self.assertEqual((sm["parado_s"], sm["progresso"]), (10, PROGRESSO))

    def test_recusa_parado_s_e_regex_ruins(self):
        for ruim in ({"parado_s": 5}, {"parado_s": True}, {"progresso": "(sem fechar"}, {"progresso": ""}):
            with open(os.path.join(self.repo, "vvbuilder.json"), "w") as f:
                json.dump({"app": {"command": ["true"]}, "smoke": {"command": ["x"], **ruim}}, f)
            with self.assertRaises(manifest.ManifestError, msg=ruim):
                manifest.load(self.repo)

    def test_o_item_herda_parado_s_do_vvbuilder_json(self):
        smoke(self.repo, "pass")
        base = manifest.load(self.repo)
        item = steps.smoke_do_item({"smoke_item": {"command": ["b"]}}, base)
        self.assertEqual((item["parado_s"], item["progresso"]), (10, PROGRESSO))
        self.assertNotIn("parado_s", manifest.ler_smoke({"command": ["b"]}, "x"))

    def test_sem_jogada_nova_falha_antes_do_teto_com_o_ultimo_estado(self):
        sm = smoke(self.repo, TRAVA, parado_s=1)
        inicio = time.monotonic()
        r = steps.smoke_do_gate(self.repo, sm, manifest.Context(0), self.logs.append)
        self.assertLess(time.monotonic() - inicio, 10)  # o comando sozinho levaria 20 s
        self.assertFalse(r["ok"])
        self.assertIn("sem progresso", r["parado"])
        self.assertIn("/moves", r["output"])              # a última jogada
        self.assertIn("esperando a ponte", r["output"])   # a cauda da saída: as linhas que não contam como progresso
        self.assertIn('"turno": 2', r["output"])          # a evidência como estava

    def test_o_relogio_comeca_no_primeiro_progresso(self):
        # DW3, 05/11: o gates-14 do 423 morreu aos 90 s (parado_s) recompilando o módulo do duelo, antes do primeiro
        # /moves. Antes do primeiro progresso vale só o timeoutSeconds.
        sm = smoke(self.repo, "import time\nfor i in range(25):\n    print('compilando', flush=True); time.sleep(0.1)\n" + JOGA,
                   parado_s=1)
        r = steps.smoke_do_gate(self.repo, sm, manifest.Context(0), self.logs.append)
        self.assertTrue(r["ok"], r.get("output"))
        self.assertNotIn("parado", r)

    def test_com_jogadas_regulares_passa(self):
        sm = smoke(self.repo, JOGA, parado_s=1)
        r = steps.smoke_do_gate(self.repo, sm, manifest.Context(0), self.logs.append)
        self.assertTrue(r["ok"], r.get("output"))
        self.assertNotIn("parado", r)

    def test_sem_parado_s_nada_muda(self):
        sm = {k: v for k, v in smoke(self.repo, JOGA).items() if k not in ("parado_s", "progresso")}
        self.assertTrue(steps.smoke_do_gate(self.repo, sm, manifest.Context(0), self.logs.append)["ok"])


if __name__ == "__main__":
    unittest.main()
