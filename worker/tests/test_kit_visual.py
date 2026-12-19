import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from vvbuilder_worker import main, kit_mcp, passo_codigo


class Visual(unittest.TestCase):
    def test_obrigatoria(self):
        with tempfile.TemporaryDirectory() as repo, patch.dict(kit_mcp.KIT, {"gerar": {"plugin": "arte", "caminho": "/bin/true"}}):
            acao = {"plugin": "arte", "ferramenta": "gerar", "argumentos": ["a b"]}
            cfg = {"visual_etapa": {"executar": [acao]}, "ferramentas": {"permitir": ["plugin:arte/gerar"]}}
            def rodar():
                passo_codigo.concluir_visual(cfg, repo, lambda _: None)
            rodar()
            cfg["visual_etapa"]["arquivo"] = "saida.png"
            with self.assertRaises(RuntimeError):
                rodar()
            Path(repo, "saida.png").write_bytes(b"teste")
            rodar()
            kit_mcp.KIT["gerar"]["caminho"] = "/bin/false"
            with self.assertRaises(RuntimeError):
                rodar()
            cfg["ferramentas"]["bloquear"] = ["plugin:arte/*"]
            with self.assertRaises(ValueError):
                rodar()
            acao["plugin"] = "outro"
            with self.assertRaises(ValueError):
                rodar()
