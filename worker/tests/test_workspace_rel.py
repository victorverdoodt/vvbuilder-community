"""A pasta do workspace do VVPost no repositório (steps.workspace_rel): o projeto do zero no workspace do VVPost (kind
"vvpost") não tem vvpost/, e o passo spec rodava sem o MCP do VVPost (teste de 09/12).

    cd worker && python3 -m unittest discover tests
"""

import os
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import steps


def tarefa(kind: str | None = None) -> dict:
    return {"step": "spec", "job": {"id": 1, "repo": "r"}, "repo": {"name": "r", **({"kind": kind} if kind else {})}}


class WorkspaceRel(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(steps, "project_of", return_value={"key": "p"})
        p.start()
        self.addCleanup(p.stop)

    def test_vvpost_quando_a_pasta_existe(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "vvpost"))
            self.assertEqual(steps.workspace_rel(tarefa("vvpost"), d), "vvpost")

    def test_regressao_repositorio_do_vvpost_sem_pasta_vvpost_usa_a_raiz(self):
        with tempfile.TemporaryDirectory() as d:
            open(os.path.join(d, "README.md"), "w").close()
            self.assertEqual(steps.workspace_rel(tarefa("vvpost"), d), ".")
            with mock.patch.object(steps, "tenant", return_value=None):
                mcp = steps.mcp_server(tarefa("vvpost"), d, lambda _: None)
            self.assertIsNotNone(mcp, "o spec precisa do MCP do VVPost")
            self.assertEqual(mcp["args"][mcp["args"].index("--workspace") + 1], os.path.normpath(d))

    def test_raiz_com_marcas_de_workspace(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "flows"))
            self.assertEqual(steps.workspace_rel(tarefa("github"), d), ".")

    def test_sem_workspace_nenhum_fica_a_configurada_e_sem_mcp(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(steps.workspace_rel(tarefa("github"), d), "vvpost")
            with mock.patch.object(steps, "tenant", return_value=None):
                self.assertIsNone(steps.mcp_server(tarefa("github"), d, lambda _: None))

    def test_no_workspace(self):
        self.assertTrue(steps.no_workspace("vvpost/flows/a.flow.obk", "vvpost"))
        self.assertFalse(steps.no_workspace("src/app.js", "vvpost"))
        self.assertTrue(steps.no_workspace("flows/tarefas/criar.flow.obk", "."))
        self.assertTrue(steps.no_workspace("vvpost.docs.json", "."))
        self.assertTrue(steps.no_workspace("docs/proposta.md", "."))
        self.assertFalse(steps.no_workspace("src/app.js", "."))


if __name__ == "__main__":
    unittest.main()
