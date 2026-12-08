"""Os passos de extensão do worker (extensoes.py): o despacho acha o passo registrado e recusa o que ninguém registrou."""

import unittest
from unittest import mock

from vvbuilder_worker import extensoes, steps


class Despacho(unittest.TestCase):
    def tarefa(self, step):
        return {"step": step, "job": {"id": 1, "agent": "simulado"}, "repo": {}}

    def test_passo_registrado_vai_para_a_extensao(self):
        with mock.patch.dict(extensoes.passos, {"meu_passo": lambda task, log: {"ok": task["step"]}}):
            self.assertEqual(steps.dispatch(self.tarefa("meu_passo"), print, lambda *a: None), {"ok": "meu_passo"})

    def test_passo_que_ninguem_registrou_e_desconhecido(self):
        with self.assertRaisesRegex(ValueError, "passo desconhecido"):
            steps.dispatch(self.tarefa("nenhum"), print, lambda *a: None)


if __name__ == "__main__":
    unittest.main()
