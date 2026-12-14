"""O ambiente do job no VVPost (steps.nota_ambiente): o MCP só dispara cenários no ambiente do --allow-env. No teste do
zero até a entrega (14/12) o Preparo ligou o repositório ao env.dev, o passo spec criou só o local e o MCP bloqueou todo
execute_dry_run do agente, que não sabia em que ambiente rodar. Quando o ambiente do job falta no workspace, o prompt
diz qual é e como criá-lo; quando existe, não acrescenta nada."""

import json
import os
import tempfile
import unittest

from vvbuilder_worker import steps


class AmbienteDoJob(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = self.tmp.name
        os.makedirs(os.path.join(self.repo, "environments"))
        with open(os.path.join(self.repo, "vvpost.project.json"), "w") as f:
            f.write("{}")
        self.task = {"repo": {"name": "p", "kind": "vvpost", "vvpost": {"environment": "env.dev"}}, "job": {"id": 1, "repo": "p"}}

    def ambiente_json(self, nome, id_):
        with open(os.path.join(self.repo, "environments", nome), "w") as f:
            json.dump({"id": id_, "variables": {}}, f)

    def test_ambiente_ausente_vira_nota_com_o_nome_e_o_upsert(self):
        self.ambiente_json("local.env.json", "local")
        nota = steps.nota_ambiente(self.task, self.repo)
        self.assertIn("`env.dev`", nota)
        self.assertIn("upsertEnvironment", nota)
        self.assertIn("local", nota)  # os que existem, para copiar as variáveis

    def test_ambiente_presente_em_json_nao_acrescenta_nada(self):
        self.ambiente_json("dev.env.json", "env.dev")
        self.assertEqual(steps.nota_ambiente(self.task, self.repo), "")

    def test_ambiente_presente_em_obk_nao_acrescenta_nada(self):
        with open(os.path.join(self.repo, "environments", "dev.env.obk"), "w") as f:
            f.write("environment env.dev\n  BASE_URL type=string value=http://localhost:3000\n")
        self.assertEqual(steps.nota_ambiente(self.task, self.repo), "")

    def test_sem_workspace_nao_acrescenta_nada(self):
        os.remove(os.path.join(self.repo, "vvpost.project.json"))
        os.rmdir(os.path.join(self.repo, "environments"))
        self.task["repo"]["kind"] = "github"
        self.assertEqual(steps.nota_ambiente(self.task, self.repo), "")


if __name__ == "__main__":
    unittest.main()
