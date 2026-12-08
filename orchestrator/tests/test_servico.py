"""A API de serviço do benchmark (app/servico.py): sem o token certo nada passa, e com ele chega às rotas do SWE-bench."""

import os
import unittest
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import benchmark_swe, servico

CHAVE = {"VVBUILDER_SECRET_KEY": "k" * 32}


class Servico(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(servico.router)
        self.c = TestClient(app)

    def test_desligada_sem_token_configurado(self):
        with mock.patch.dict(os.environ, {"VVBUILDER_SECRET_KEY": ""}):
            self.assertEqual(servico.token(), "")
            self.assertEqual(self.c.get("/api/servico/benchmarks/1/export", headers={"Authorization": "Bearer "}).status_code, 503)

    def test_token_errado_ou_ausente(self):
        with mock.patch.dict(os.environ, CHAVE):
            self.assertEqual(self.c.get("/api/servico/benchmarks/1/export").status_code, 401)
            self.assertEqual(self.c.get("/api/servico/benchmarks/1/export", headers={"Authorization": "Bearer " + "x" * 40}).status_code, 401)

    def test_token_certo(self):
        with mock.patch.dict(os.environ, CHAVE):
            tok = servico.token()
        self.assertEqual(len(tok), 64)
        with mock.patch.dict(os.environ, {"VVBUILDER_SECRET_KEY": "j" * 32}):
            self.assertNotEqual(servico.token(), tok)  # outra instalação, outro token
        with mock.patch.dict(os.environ, CHAVE), mock.patch.object(benchmark_swe, "predicoes", return_value=[{"instance_id": "a__b-1"}]) as p:
            r = self.c.get("/api/servico/benchmarks/7/predicoes?agent=opencode", headers={"Authorization": f"Bearer {tok}"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), [{"instance_id": "a__b-1"}])
        p.assert_called_once_with(7, "opencode", None)


if __name__ == "__main__":
    unittest.main()
