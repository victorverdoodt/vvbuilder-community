"""A volta a uma rodada (orchestrator rodadas.py) no worker: com "forcar" no checkpoint, a pasta do job desta máquina sai
e o passo a refaz do checkpoint da rodada; sem ele, a pasta que existe fica.

    cd worker && python3 -m unittest discover tests
"""

import os
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import main, steps


class Volta(unittest.TestCase):
    def rodar(self, checkpoint):
        with tempfile.TemporaryDirectory() as data:
            repo = os.path.join(data, "work", "job-7", "repo", ".git")
            os.makedirs(repo)
            task = {"job": {"id": 7}, "checkpoint": checkpoint}
            with mock.patch.object(steps, "DATA", data), mock.patch.object(main, "api", return_value={"base": "b", "patch": "p"}) as api:
                main.restore_checkpoint(task, lambda _: None)
            return task, os.path.isdir(repo), api

    def test_forcar_refaz_a_pasta(self):
        task, existe, api = self.rodar({"base": "b", "task_key": "fix-1", "forcar": True})
        self.assertFalse(existe)
        self.assertEqual(task["_checkpoint"], {"base": "b", "patch": "p"})
        api.assert_called_once_with("GET", "/jobs/7/checkpoint")

    def test_sem_forcar_a_pasta_fica(self):
        task, existe, api = self.rodar({"base": "b", "task_key": "fix-1"})
        self.assertTrue(existe)
        self.assertNotIn("_checkpoint", task)
        api.assert_not_called()


if __name__ == "__main__":
    unittest.main()
