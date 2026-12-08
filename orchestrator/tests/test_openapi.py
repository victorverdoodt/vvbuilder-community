"""A spec em vvpost/openapi/vvbuilder.json acompanha as rotas: mudou uma, rode python scripts/openapi.py e o vvpost
sync (vvpost/docs/api.md)."""

import subprocess
import sys
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]


class TestOpenapi(unittest.TestCase):
    def test_spec_em_dia(self):
        r = subprocess.run([sys.executable, "scripts/openapi.py", "--check"], cwd=RAIZ, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_ids_sao_os_nomes_das_funcoes(self):
        sys.path.insert(0, str(RAIZ / "scripts"))
        import openapi

        dados = {"paths": {
            "/api/repos": {"post": {"operationId": "add_repo_api_repos_post"}},
            "/api/alertas/jobs": {"get": {"operationId": "listar_api_alertas_jobs_get"}},
            "/api/decisoes": {"get": {"operationId": "listar_api_decisoes_get"}},
        }}
        openapi._ids(dados)
        ids = [o["operationId"] for m in dados["paths"].values() for o in m.values()]
        self.assertEqual(ids, ["add_repo", "listar_alertas_jobs", "listar_decisoes"])

    def test_exemplo_que_passa_no_padrao(self):
        sys.path.insert(0, str(RAIZ / "scripts"))
        import openapi

        no = {"a": {"type": "string", "pattern": "^(|nunca|sempre)$"}, "b": {"type": "string", "pattern": "^https?://x$"}}
        openapi._exemplos(no)
        self.assertEqual((no["a"]["example"], no["b"]["example"]), ("nunca", "https://exemplo.com"))


if __name__ == "__main__":
    unittest.main()
