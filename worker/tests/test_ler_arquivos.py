"""Os gates devolvem os arquivos que o orquestrador pede em "ler_arquivos" (o backlog do planejamento), só de dentro da
pasta do job.

    WORKER_DATA=$(mktemp -d) python3 -m unittest discover tests
"""

import os
import tempfile
import unittest

from vvbuilder_worker import steps  # noqa: F401 - carrega os módulos na ordem certa
from vvbuilder_worker import passo_gates


class LerArquivos(unittest.TestCase):
    def test_le_dentro_da_pasta_e_recusa_fora(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "projeto"))
            with open(os.path.join(d, "projeto", "backlog.json"), "w") as f:
                f.write('{"itens": []}')
            self.assertEqual(passo_gates._ler(d, "projeto/backlog.json"), '{"itens": []}')
            self.assertIsNone(passo_gates._ler(d, "nao/existe.json"))
            self.assertIsNone(passo_gates._ler(d, "../fora.json"))
            self.assertIsNone(passo_gates._ler(d, "/etc/passwd"))
            self.assertIsNone(passo_gates._ler(d, "projeto/backlog.json", limite=3))


if __name__ == "__main__":
    unittest.main()
