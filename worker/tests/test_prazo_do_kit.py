"""A ferramenta de plugin longa (um render do Blender) não cai aos 3 ou 5 minutos: o kit diz o prazo dela (prazo_max_s no
kit.json), o MCP kit e a espera da CLI vão até ele, e o relay só mata o servidor depois do prazo do worker."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import acp_cliente, kit_mcp, kits, mcps

RELAY = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "kits", "cli-relay")


def _relay():
    sys.path.insert(0, RELAY)
    try:
        import acp_relay
    finally:
        sys.path.remove(RELAY)
    return acp_relay


class PrazoDoKit(unittest.TestCase):
    def setUp(self):
        self.pasta = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.pasta, True)

    def kit(self, nome, manifesto):
        os.makedirs(os.path.join(self.pasta, nome))
        with open(os.path.join(self.pasta, nome, "kit.json"), "w") as f:
            json.dump({"id": nome, **manifesto}, f)

    def test_o_kit_diz_o_prazo_e_ele_fica_entre_o_piso_e_o_teto(self):
        self.kit("blender", {"plugin": "vvpost-ferramenta-blender", "prazo_max_s": 2400, "ferramentas": {"vv-blender render": "PNG"}})
        self.kit("curto", {"prazo_max_s": 5, "ferramentas": {"curto": "x"}})
        self.kit("longo", {"prazo_max_s": 99999, "ferramentas": {"longo": "x"}})
        self.kit("ruim", {"prazo_max_s": "muito", "ferramentas": {"ruim": "x"}})
        e = kits.executaveis(self.pasta)
        self.assertEqual({n: e[n]["prazo_s"] for n in e},
                         {"vv-blender": 2400, "curto": kits.PRAZO_MIN_S, "longo": kits.PRAZO_TETO_S, "ruim": None})
        self.assertEqual(kits.prazo_maior(self.pasta), kits.PRAZO_TETO_S)
        self.assertIsNone(kits.prazo_maior(os.path.join(self.pasta, "nada")))

    def test_o_mcp_kit_roda_ate_o_prazo_do_kit_da_ferramenta(self):
        with tempfile.TemporaryDirectory() as d:
            for nome in ("vv-blender", "ffmpeg"):
                caminho = os.path.join(d, nome)
                with open(caminho, "w") as f:
                    f.write("#!/bin/sh\necho ok\n")
                os.chmod(caminho, 0o755)
            kit = {"vv-blender": {"uso": "render", "kit": "blender", "plugin": "vvpost-ferramenta-blender",
                                  "caminho": os.path.join(d, "vv-blender"), "prazo_s": 2400},
                   "ffmpeg": {"uso": "converte", "kit": "midia", "plugin": "vvpost-ferramenta-midia",
                              "caminho": os.path.join(d, "ffmpeg"), "prazo_s": None}}
            regra = {"permitir": ["*"], "bloquear": []}
            prazos = []
            real = subprocess.run

            def rodar(*a, **k):
                prazos.append(k.get("timeout"))
                return real(*a, **k)
            with mock.patch.object(kit_mcp, "KIT", kit), mock.patch.object(kit_mcp, "REGRA", regra), \
                 mock.patch.object(kit_mcp.subprocess, "run", side_effect=rodar):
                self.assertEqual(kit_mcp.prazo_de("vv-blender"), 2400)
                self.assertEqual(kit_mcp.prazo_de("ffmpeg"), kit_mcp.PRAZO_MAX_S)
                esquema = kit_mcp._ferramentas_mcp()[0]["inputSchema"]["properties"]["prazo_s"]
                self.assertEqual(esquema["maximum"], 2400)
                kit_mcp.executar({"ferramenta": "vv-blender"}, d)
                kit_mcp.executar({"ferramenta": "vv-blender", "prazo_s": 9999}, d)
                kit_mcp.executar({"ferramenta": "ffmpeg", "prazo_s": 2400}, d)
                kit_mcp.executar({"ferramenta": "vv-blender", "prazo_s": 30}, d)
        self.assertEqual(prazos, [2400, 2400, kit_mcp.PRAZO_MAX_S, 30])

    def test_o_tempo_esgotado_diz_o_prazo(self):
        with tempfile.TemporaryDirectory() as d:
            caminho = os.path.join(d, "lento")
            with open(caminho, "w") as f:
                f.write("#!/bin/sh\nsleep 5\n")
            os.chmod(caminho, 0o755)
            kit = {"lento": {"uso": "x", "kit": "k", "plugin": None, "caminho": caminho, "prazo_s": None}}
            with mock.patch.object(kit_mcp, "KIT", kit), mock.patch.object(kit_mcp, "REGRA", {"permitir": ["*"]}):
                self.assertTrue(kit_mcp.executar({"ferramenta": "lento", "prazo_s": 1}, d).startswith("saída tempo esgotado (1 s)"))

    def test_a_espera_da_cli_pelo_mcp_kit_cobre_o_prazo_maior(self):
        task = {"job": {"id": 7}, "step": "code", "_agente_remoto": True}
        with mock.patch.object(mcps, "_kit_na_maquina", return_value=True), mock.patch.dict(os.environ, {"VVBUILDER_MCPS": ""}):
            with mock.patch.object(kits, "prazo_maior", return_value=None):
                self.assertEqual(mcps.do_passo(task)["kit"]["timeout_s"], 900)
            with mock.patch.object(kits, "prazo_maior", return_value=2400):
                self.assertEqual(mcps.do_passo(task)["kit"]["timeout_s"], 2460)


class PrazoNoRelay(unittest.TestCase):
    def test_o_acp_cliente_passa_os_prazos_pelo_ambiente(self):
        visto = {}

        class Parar(Exception):
            pass

        def abrir(cmd, **k):
            visto["env"] = k.get("env") or {}
            raise Parar
        cfg = {"comando": ["x"], "cwd": "/", "mcp": {"kit": {"command": "python3", "timeout_s": 2460},
                                                    "canal": {"command": "python3"}}}
        with mock.patch.object(acp_cliente.subprocess, "Popen", side_effect=abrir):
            with self.assertRaises(Parar):
                acp_cliente.main(["acp_cliente", json.dumps(cfg), "oi"])
        self.assertEqual(json.loads(visto["env"]["VVBUILDER_MCP_PRAZOS"]), {"kit": 2460})
        self.assertEqual(visto["env"].get("PATH"), os.environ.get("PATH"))

    def test_o_relay_guarda_o_prazo_de_cada_servidor(self):
        relay = _relay()
        self.addCleanup(relay.SERVIDORES.clear)
        with mock.patch.dict(os.environ, {"VVBUILDER_MCP_PRAZOS": json.dumps({"kit": 2460, "ruim": "x"})}):
            relay._guardar_mcps([{"name": "kit", "command": "python3"}, {"name": "ruim", "command": "python3"},
                                 {"name": "vvpost", "command": "node"}])
        self.assertEqual(relay.SERVIDORES["kit"]["prazo_s"], 2460)
        self.assertNotIn("prazo_s", relay.SERVIDORES["ruim"])
        self.assertNotIn("prazo_s", relay.SERVIDORES["vvpost"])
        with mock.patch.dict(os.environ, {"VVBUILDER_MCP_PRAZOS": "{quebrado"}):
            self.assertEqual(relay._prazos_do_worker(), {})

    def test_o_relay_nao_mata_a_ferramenta_antes_do_prazo_do_servidor(self):
        relay = _relay()
        kit = {"prazo_s": 900}
        with mock.patch.dict(os.environ, {"RELAY_MCP_TIMEOUT_S": ""}):
            # O caso do render do retrato: o chat pediu 300 s e o relay matou o Blender no meio. Agora o piso é o do servidor.
            self.assertEqual(relay.prazo_da_chamada(kit, 300, {"ferramenta": "vv-blender"}), 900)
            self.assertEqual(relay.prazo_da_chamada(kit, None, {}), 900)
            # tempo_s e o prazo_s da ferramenta só alongam.
            self.assertEqual(relay.prazo_da_chamada(kit, 1500, {}), 1500)
            self.assertEqual(relay.prazo_da_chamada({"prazo_s": 2460}, None, {"prazo_s": 2400}), 2460)
            self.assertEqual(relay.prazo_da_chamada(kit, None, {"prazo_s": 2400}), 2430)
            self.assertEqual(relay.prazo_da_chamada(kit, 99999, {}), relay.CHAMADA_MCP_MAX_S)
            # Sem prazo do servidor, como antes: tempo_s, ou RELAY_MCP_TIMEOUT_S, ou 180.
            self.assertEqual(relay.prazo_da_chamada({}, None, {}), relay.CHAMADA_MCP_S)
            self.assertEqual(relay.prazo_da_chamada({}, 60, {}), 60)
            self.assertEqual(relay.prazo_da_chamada({}, "x", "texto"), relay.CHAMADA_MCP_S)
        with mock.patch.dict(os.environ, {"RELAY_MCP_TIMEOUT_S": "400"}):
            self.assertEqual(relay.prazo_da_chamada({}, None, {}), 400)
        self.assertGreater(relay.CHAMADA_MCP_MAX_S, kits.PRAZO_TETO_S + 60)


if __name__ == "__main__":
    unittest.main()
