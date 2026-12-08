"""O protocolo entre os agentes no worker (protocolo.py, a cópia do orquestrador) e os esquemas das arestas em esquemas.py.

    cd worker && python3 -m unittest tests.test_protocolo
"""

import os
import unittest

from vvbuilder_worker import esquemas, protocolo

RAIZ = os.path.join(os.path.dirname(__file__), "..", "..")


class Protocolo(unittest.TestCase):
    def test_copia_do_orquestrador_identica(self):
        with open(os.path.join(RAIZ, "worker", "vvbuilder_worker", "protocolo.py"), "rb") as a, \
                open(os.path.join(RAIZ, "orchestrator", "app", "protocolo.py"), "rb") as b:
            self.assertEqual(a.read(), b.read(), "mude os dois protocolo.py juntos")

    def test_esquemas_das_arestas(self):
        self.assertEqual(set(esquemas.POR_ARESTA), set(protocolo.ARESTAS))
        # Nenhum passo pede a resposta num pacote ainda (fase 1 em sombra): o plano e o Fixer seguem em texto.
        self.assertIsNone(esquemas.de("plan"))
        self.assertIsNone(esquemas.de("fix"))

    def test_um_pacote_vale_nos_dois_lados(self):
        p = protocolo.pacote_falhas({"gates": {"tests": {"ok": False, "output": "FAIL a/b.py:3 assert"}}})
        self.assertEqual(protocolo.validar("gates→fixer", p), [])


if __name__ == "__main__":
    unittest.main()
