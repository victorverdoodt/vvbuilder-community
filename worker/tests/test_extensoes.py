"""O ponto de extensão do worker (extensoes.py): os passos registrados, e o kit da imagem que traz o próprio código, que o
motor usa sem importá-lo."""

import importlib
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import extensoes, ext_oraculo, gateway, manifest, mcps, steps

EXTENSAO = '''
from vvbuilder_worker import extensoes

extensoes.catalogo["eco"] = {"command": "python3", "args": ["-c", "pass"], "padrao": False, "todos": True,
                             "repassar": ["VVBUILDER_ECO_URL"], "nota": "MCP eco.", "atalho": "Use o eco."}
extensoes.ambiente["VVBUILDER_ECO_URL"] = "eco"


def validar(valor, arquivo):
    if not isinstance(valor, dict) or "rom" not in valor:
        raise ValueError(f"{arquivo}: eco precisa de rom")
    return valor


extensoes.secoes["eco"] = validar
extensoes.rotas["eco"] = lambda job, rota, corpo, metodo: (200, {"job": job, "rota": rota, "metodo": metodo})
extensoes.mcps_do_passo.append(lambda task: {"eco": extensoes.catalogo["eco"]} if task.get("_eco") else {})


def antes(task, inner, log):
    inner["_eco"] = True
    return True


extensoes.antes_do_passo.append(antes)
extensoes.depois_do_passo.append(lambda task, inner, result, log: {**result, "eco": 1})
extensoes.estados["eco"] = lambda: {"ligado": True}
'''


class Despacho(unittest.TestCase):
    def tarefa(self, step):
        return {"step": step, "job": {"id": 1, "agent": "simulado"}, "repo": {}}

    def test_passo_registrado_vai_para_a_extensao(self):
        with mock.patch.dict(extensoes.passos, {"meu_passo": lambda task, log: {"ok": task["step"]}}):
            self.assertEqual(steps.dispatch(self.tarefa("meu_passo"), print, lambda *a: None), {"ok": "meu_passo"})

    def test_passo_que_ninguem_registrou_e_desconhecido(self):
        with self.assertRaisesRegex(ValueError, "passo desconhecido"):
            steps.dispatch(self.tarefa("nenhum"), print, lambda *a: None)


class Kit(unittest.TestCase):
    def setUp(self):
        self.pasta = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.pasta, "eco", "python", "vvbuilder_kit_eco"))
        with open(os.path.join(self.pasta, "eco", "kit.json"), "w") as f:
            json.dump({"id": "eco", "extensao": {"python": "python", "modulo": "vvbuilder_kit_eco"}}, f)
        with open(os.path.join(self.pasta, "eco", "python", "vvbuilder_kit_eco", "__init__.py"), "w") as f:
            f.write(EXTENSAO)
        # Um registro limpo: o oráculo (de dentro) e o kit de teste; o VVCloud não está nesta imagem.
        self.salvo = {k: getattr(extensoes, k) for k in ("catalogo", "secoes", "rotas", "ambiente", "antes_do_passo",
                                                        "mcps_do_passo", "depois_do_passo", "estados", "carregadas", "avisos")}
        for k, v in self.salvo.items():
            setattr(extensoes, k, type(v)())
        self.addCleanup(self._restaurar)
        extensoes._tentou = False
        sys.modules.pop("vvbuilder_kit_eco", None)
        with mock.patch.object(extensoes, "DE_DENTRO", ("vvbuilder_worker.ext_oraculo",)):
            importlib.reload(ext_oraculo)
            extensoes._tentou = False
            extensoes.carregar(self.pasta)

    def _restaurar(self):
        for k, v in self.salvo.items():
            setattr(extensoes, k, v)
        extensoes._tentou = True
        sys.modules.pop("vvbuilder_kit_eco", None)

    def test_carrega_o_kit_e_o_de_dentro(self):
        self.assertIn("vvbuilder_kit_eco", extensoes.carregadas)
        self.assertIn("ext_oraculo", extensoes.carregadas)
        self.assertEqual(extensoes.avisos, [])

    def test_secao_do_vvbuilder_json(self):
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "vvbuilder.json"), "w") as f:
            json.dump({"test": {"command": ["true"]}, "eco": {"rom": "jogo.bin"}}, f)
        self.assertEqual(manifest.load(d).extras["eco"], {"rom": "jogo.bin"})
        with open(os.path.join(d, "vvbuilder.json"), "w") as f:
            json.dump({"test": {"command": ["true"]}, "eco": {}}, f)
        with self.assertRaisesRegex(manifest.ManifestError, "eco precisa de rom"):
            manifest.load(d)

    def test_passo_mcp_atalho_e_resultado(self):
        inner = {}
        self.assertTrue(extensoes.no_antes_do_passo({"step": "code"}, inner, print))
        servidores = mcps.do_passo(inner, "")
        self.assertIn("eco", servidores)
        self.assertEqual(mcps.atalhos({"eco"}, servidores), "Use o eco.")
        with mock.patch.dict(os.environ, {"VVBUILDER_ECO_URL": "http://gw/eco/t"}):
            self.assertEqual(mcps.para(None, {"eco": servidores["eco"]})["eco"]["env"]["VVBUILDER_ECO_URL"], "http://gw/eco/t")
        self.assertEqual(extensoes.no_depois_do_passo({}, inner, {"ok": True}, print), {"ok": True, "eco": 1})
        self.assertEqual(extensoes.no_estado()["eco"], {"ligado": True})

    def test_rota_e_variavel_do_portao(self):
        env = gateway.sandbox_env(77, "http://gw:8399")
        self.assertTrue(env["VVBUILDER_ECO_URL"].startswith("http://gw:8399/eco/vvb-"))
        self.assertTrue(env["VVBUILDER_ORACULO_URL"].startswith("http://gw:8399/oraculo/vvb-"))
        self.assertIn("eco", extensoes.rotas_do_portao())

    def test_kit_quebrado_fica_de_fora(self):
        with open(os.path.join(self.pasta, "eco", "python", "vvbuilder_kit_eco", "__init__.py"), "w") as f:
            f.write("raise RuntimeError('quebrado')\n")
        sys.modules.pop("vvbuilder_kit_eco", None)
        extensoes._tentou = False
        extensoes.avisos.clear()
        with mock.patch.object(extensoes, "DE_DENTRO", ()):
            extensoes.carregar(self.pasta)
        self.assertTrue(any("quebrado" in a for a in extensoes.avisos))


if __name__ == "__main__":
    unittest.main()
