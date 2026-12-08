"""O evento do job quando os gates reprovam a rodada com o Revisor em paralelo (grafo_gates.revisao_paralela): diz em
que gate o Revisor parou, para separar a revisão parada cedo da descartada depois de rodar inteira.

    cd orchestrator && python3 -m unittest tests.test_revisao_paralela
"""

from __future__ import annotations

import unittest
from unittest import mock

from app import graph  # noqa: F401  (o graph importa o grafo_gates)
from app import grafo_gates


class Evento(unittest.TestCase):
    def evento(self, rv):
        with mock.patch.object(grafo_gates.db, "event") as ev:
            out = grafo_gates.revisao_paralela({"id": 7}, 2, {"round": 0, "who": "x"}, rv, False)
        return out, ev.call_args.args[2]

    def test_diz_o_gate_que_parou_o_revisor(self):
        out, texto = self.evento({"descartada": "os gates falharam", "achados": [], "parada_no_gate": "tests/g1", "comecou": True})
        self.assertEqual(out, {"critique_previa": {}, "revisao_paralela": []})
        self.assertIn("o Revisor parou no gate tests/g1)", texto)
        _, texto = self.evento({"descartada": "os gates falharam", "achados": [], "parada_no_gate": "forma", "comecou": False})
        self.assertIn("parou no gate forma, antes de começar", texto)

    def test_worker_de_antes_sem_o_gate(self):
        _, texto = self.evento({"descartada": "os gates falharam", "achados": []})
        self.assertEqual(texto, "Os gates falharam: a revisão em paralelo foi descartada.")


if __name__ == "__main__":
    unittest.main()
