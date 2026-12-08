"""Repositório que não sobe aplicação (vídeo, biblioteca, CLI): o vvbuilder.json sem app vale, e o gate do contrato só
reprova quando o workspace tem cenários (job 530, projeto de vídeo: reprovava no manifest por falta de app)."""
import json
import os
import tempfile
import unittest

from vvbuilder_worker import manifest, steps


class SemApp(unittest.TestCase):
    def repo(self, data: dict, cenario: bool = False) -> str:
        d = tempfile.mkdtemp()
        with open(os.path.join(d, manifest.FILE), "w") as f:
            json.dump(data, f)
        os.makedirs(os.path.join(d, "vvpost", "flows"))
        if cenario:
            with open(os.path.join(d, "vvpost", "flows", "a.vvpost.json"), "w") as f:
                json.dump({"name": "a"}, f)
        return d

    def contrato(self, repo: str):
        spec = manifest.load(repo)
        return steps.contract_against_app({}, {}, repo, "vvpost", "local", 0, spec, manifest.Context(0), lambda _: None,
                                                lambda *a: None)

    def test_sem_app_carrega_e_descreve(self):
        repo = self.repo({"test": {"command": ["true"]}})
        self.assertIsNone(manifest.load(repo).app)
        self.assertIn("Sem aplicação", manifest.describe(repo, "vvpost", "cli.js"))

    def test_sem_cenarios_passa(self):
        out, shots = self.contrato(self.repo({}))
        self.assertTrue(out["ok"])
        self.assertIsNone(shots)

    def test_com_cenarios_reprova(self):
        out, _ = self.contrato(self.repo({}, cenario=True))
        self.assertFalse(out["ok"])
        self.assertIn("flows/a.vvpost.json", out["output"])

    def test_app_invalido(self):
        with self.assertRaises(manifest.ManifestError):
            manifest.load(self.repo({"app": "npm start"}))


if __name__ == "__main__":
    unittest.main()


class ComAppSemContrato(unittest.TestCase):
    def test_sobe_a_aplicacao_e_pula_o_contrato(self):
        d = tempfile.mkdtemp()
        repo = os.path.join(d, "repo")
        os.makedirs(os.path.join(repo, "vvpost"))
        with open(os.path.join(repo, manifest.FILE), "w") as f:
            json.dump({"app": {"command": ["python3", "-m", "http.server", "{{port}}", "--bind", "127.0.0.1"], "health": "/"}}, f)
        spec = manifest.load(repo)
        port = steps.free_port()
        from unittest import mock
        with mock.patch.object(steps, "contract_local") as local, \
             mock.patch("vvbuilder_worker.passo_gates.screenshots.capture", return_value=None):
            out, _ = steps.contract_against_app({}, {}, repo, "vvpost", "vvbuilder", port, spec, manifest.Context(port),
                                                lambda _: None, lambda *a: None)
        self.assertTrue(out["ok"])
        self.assertTrue(out.get("pulado"))
        local.assert_not_called()
