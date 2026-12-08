"""O projeto da decisão quando o job vem do grafo sem o ticket (triagem.projeto_do). DW3, 06/11: a triagem e os recursos
dos jobs 423 e 424 ficaram com projeto nulo e sumiam do placar do projeto. Sem banco:

    cd orchestrator && python3 -m unittest tests.test_triagem_projeto
"""

import unittest
from unittest import mock

from app import triagem


class ProjetoDo(unittest.TestCase):
    def test_sem_ticket_le_do_banco(self):
        with mock.patch.object(triagem.db, "one", return_value={"ticket": {"kind": "projeto", "projeto": 1}}) as one:
            self.assertEqual(triagem.projeto_do({"id": 423, "repo": "dw3"}), 1)
        one.assert_called_once()

    def test_com_ticket_nao_le_e_avulso_fica_nulo(self):
        with mock.patch.object(triagem.db, "one") as one:
            self.assertEqual(triagem.projeto_do({"id": 1, "ticket": {"projeto": "2"}}), 2)
            self.assertIsNone(triagem.projeto_do({"id": 1, "ticket": {"kind": "issue"}}))
        one.assert_not_called()
        with mock.patch.object(triagem.db, "one", return_value=None):
            self.assertIsNone(triagem.projeto_do({"id": 5}))


if __name__ == "__main__":
    unittest.main()
