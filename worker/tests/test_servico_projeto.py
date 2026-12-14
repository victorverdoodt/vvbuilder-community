"""O serviço do projeto sem saber o que roda nele: o servidor importa os módulos das extensões (SERVICO_MODULOS), passa
cada rota ao módulo que a registrou e junta o estado; o worker só repassa as rotas registradas, com o que o job exige.

    cd worker && python3 -m unittest tests.test_servico_projeto
"""

import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.request
from unittest import mock

from vvbuilder_worker import extensoes, servico_projeto, servico_projeto_srv as srv

MODULO = '''
ROTAS = {"eco": lambda pedido, largou: {"eco": pedido.get("x"), "largou": largou()},
         "ruim": lambda pedido, largou: (_ for _ in ()).throw(ValueError("pedido ruim"))}
def estado():
    return {"eco_no_ar": True}
'''


class Servidor(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        with open(os.path.join(self.dir.name, "ext_eco_servico.py"), "w") as f:
            f.write(MODULO)
        sys.path.insert(0, self.dir.name)
        self.addCleanup(sys.path.remove, self.dir.name)
        for alvo, valor in ((srv.ROTAS, {}), ):
            p = mock.patch.dict(alvo, valor, clear=True)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(srv, "ESTADOS", [])
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(srv, "CHAVE", "k")
        p.start()
        self.addCleanup(p.stop)
        srv.carregar("ext_eco_servico, nao_existe_modulo")
        self.http = srv.ThreadingHTTPServer(("127.0.0.1", 0), srv.Atendente)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.addCleanup(self.http.shutdown)

    def pedir(self, rota, corpo=None, chave="k"):
        req = urllib.request.Request(f"http://127.0.0.1:{self.http.server_address[1]}/{rota}",
                                     None if corpo is None else json.dumps(corpo).encode(), {"X-Oraculo-Chave": chave},
                                     method="GET" if corpo is None else "POST")
        abrir = urllib.request.build_opener(urllib.request.ProxyHandler({})).open
        try:
            with abrir(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_rotas_dos_modulos(self):
        self.assertEqual(self.pedir("eco", {"x": 3}), (200, {"eco": 3, "largou": False}))
        self.assertEqual(self.pedir("ruim", {}), (400, {"erro": "pedido ruim"}))
        self.assertEqual(self.pedir("outra", {})[0], 404)
        self.assertEqual(self.pedir("eco", {"x": 1}, chave="errada")[0], 401)

    def test_estado_junta_os_modulos(self):
        status, r = self.pedir("estado")
        self.assertEqual(status, 200)
        self.assertEqual(r["rotas"], ["eco", "ruim"])
        self.assertTrue(r["eco_no_ar"])


class Worker(unittest.TestCase):
    def test_so_repassa_rota_registrada_e_o_que_o_job_exige(self):
        with mock.patch.dict(extensoes.servico_rotas, {"eco": {}, "fundo": {"exige": "explorador", "recusa": "sem explorador"}}):
            self.assertEqual(servico_projeto.atender(1, "desconhecida", b"{}")[0], 404)
            self.assertEqual(servico_projeto.atender(1, "fundo", b"{}"), (403, {"erro": "sem explorador"}))
            self.assertEqual(servico_projeto.atender(1, "eco", b"{}")[0], 503)  # sem serviço no ar para o job

    def test_config_e_versao_das_extensoes(self):
        with mock.patch.dict(extensoes.servico_config, {"eco": lambda inner: inner.get("eco"), "vazia": lambda inner: None}, clear=True):
            self.assertEqual(servico_projeto.config({"eco": {"a": 1}}), {"eco": {"a": 1}})
        with mock.patch.object(extensoes, "servico_versao", [lambda c, r: "gen-1"]):
            v1 = servico_projeto.versao({"eco": {}}, "repo")
        with mock.patch.object(extensoes, "servico_versao", [lambda c, r: "gen-2"]):
            self.assertNotEqual(v1, servico_projeto.versao({"eco": {}}, "repo"))

    def test_pythonpath_com_as_pastas_dos_kits(self):
        with mock.patch.object(extensoes, "servico_modulos", [("vvre.oraculo_servico", "/opt/vvbuilder-kits/re/python"), ("vvre.rotas", "/opt/vvbuilder-kits/re/python")]):
            nomes, pastas = servico_projeto.modulos()
        self.assertEqual(nomes, ["vvre.oraculo_servico", "vvre.rotas"])
        self.assertEqual(pastas[1:], ["/opt/vvbuilder-kits/re/python"])


if __name__ == "__main__":
    unittest.main()
