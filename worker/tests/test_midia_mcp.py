"""O MCP midia (midia_mcp.py): mede e recorta vídeo da pasta do job com o ffmpeg, só dentro dela, e diz o que falta na
máquina. Os testes que precisam do ffmpeg pulam sem ele.

    cd worker && python3 -m unittest tests.test_midia_mcp
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import mcps, mecanismos, midia_mcp

FFMPEG = shutil.which("ffmpeg") and shutil.which("ffprobe")


def gera(caminho: str, dur: int = 2, fonte: str = "testsrc2") -> None:
    sep = ":" if "=" in fonte else "="
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"{fonte}{sep}size=320x180:rate=10:duration={dur}",
                    "-f", "lavfi", "-i", f"sine=frequency=440:duration={dur}", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-shortest", caminho], check=True)


class Catalogo(unittest.TestCase):
    def test_entra_pelo_mecanismo_para_qualquer_modelo_e_desligado_por_padrao(self):
        self.assertFalse(mcps.CATALOGO["midia"]["padrao"])
        self.assertFalse(mcps.CATALOGO["audio"]["padrao"])
        self.assertIn("midia", mecanismos.DESLIGADOS)
        self.assertIn("audio", mecanismos.DESLIGADOS)
        task = {"mecanismos": {"midia": True, "audio": True}, "job": {"id": 7}, "step": "code"}
        with mock.patch.dict(os.environ, {"VVBUILDER_MCPS": ""}):
            out = mcps.do_passo(task)
            self.assertTrue(out["midia"]["env"]["VVBUILDER_MIDIA_RAIZ"].endswith("job-7/repo"))
            self.assertTrue(out["audio"]["env"]["VVBUILDER_AUDIO_RAIZ"].endswith("job-7/repo"))
            self.assertNotIn("midia", mcps.do_passo({"mecanismos": {}, "job": {"id": 7}}))
        for nome in ("midia", "audio"):
            self.assertTrue(mcps.liberado(mcps.CATALOGO[nome], "deepseek/deepseek-flash"))
            self.assertTrue(mcps.liberado(mcps.CATALOGO[nome], "claude-haiku-5-5"))
            self.assertIn("timeout_s", mcps.para("x", {nome: mcps.CATALOGO[nome]})[nome])


class Protocolo(unittest.TestCase):
    def test_lista_e_recusa_ferramenta_e_caminho_fora(self):
        d = tempfile.mkdtemp()
        r = midia_mcp.responder({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, d)
        self.assertEqual([t["name"] for t in r["result"]["tools"]], list(midia_mcp.NOMES))
        self.assertIn("error", midia_mcp.responder({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "x"}}, d))
        r = midia_mcp.responder({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "inspecionar", "arguments": {"arquivo": "../../etc/passwd"}}}, d)
        self.assertTrue(r["result"]["isError"])
        self.assertIn("fora da pasta", r["result"]["content"][0]["text"])
        self.assertIsNone(midia_mcp.responder({"jsonrpc": "2.0", "method": "notifications/initialized"}, d))

    def test_ferramenta_que_falta_na_maquina_diz_a_camada(self):
        with mock.patch.object(midia_mcp.shutil, "which", return_value=None):
            with self.assertRaisesRegex(ValueError, "kit-video"):
                midia_mcp._tem("tesseract")


@unittest.skipUnless(FFMPEG, "precisa do ffmpeg")
class ComFfmpeg(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.raiz = self.dir.name
        os.makedirs(os.path.join(self.raiz, "repo", "evidencias", "midia"))
        self.video = os.path.join("evidencias", "midia", "v.mp4")
        gera(os.path.join(self.raiz, "repo", self.video))

    def tearDown(self):
        self.dir.cleanup()

    def test_inspecionar_mede_forma_e_detalhes(self):
        # O agente roda dentro de repo/ e passa o caminho relativo a ele.
        f = json.loads(midia_mcp.inspecionar({"arquivo": self.video, "detalhes": True}, self.raiz))
        self.assertAlmostEqual(f["duracao_s"], 2.0, delta=0.3)
        self.assertEqual((f["video"]["largura"], f["video"]["altura"]), (320, 180))
        self.assertEqual(f["video"]["fps"], 10)
        self.assertEqual(f["audio"]["canais"], 1)
        d = f["detalhes"]
        self.assertEqual(d["pretos"], [])
        self.assertGreater(d["movimento_medio"], 0.5)  # o testsrc2 se mexe
        self.assertIsInstance(d["loudness_lufs"], float)
        self.assertGreater(d["loudness_lufs"], -40)  # o sine de 440 Hz não é silêncio: o resumo do ebur128, não a 1ª linha (-70)
        self.assertLess(d["loudness_lufs"], -5)  # nem o 0.0 do resumo vazio, quando o ffmpeg recusa uma opção do filtro
        self.assertEqual(d["silencios"], [])

    def test_video_parado_aparece_congelado(self):
        parado = os.path.join(self.raiz, "repo", "parado.mp4")
        gera(parado, 3, "color=c=gray")
        d = json.loads(midia_mcp.inspecionar({"arquivo": "parado.mp4", "detalhes": True}, self.raiz))["detalhes"]
        self.assertTrue(d["congelados"])
        self.assertLess(d["movimento_medio"], 0.1)

    def test_quadros_e_previa(self):
        saida = midia_mcp.quadros({"arquivo": self.video, "instantes": [0.5, 1.5]}, self.raiz).splitlines()
        self.assertEqual(len(saida), 2)
        for q in saida:
            self.assertTrue(q.startswith(os.path.join(self.raiz, "repo", midia_mcp.PASTA_QUADROS)))
            with open(q, "rb") as f:
                self.assertEqual(f.read(8), b"\x89PNG\r\n\x1a\n")
        with self.assertRaisesRegex(ValueError, "instantes"):
            midia_mcp.quadros({"arquivo": self.video, "instantes": []}, self.raiz)
        p = json.loads(midia_mcp.previa({"entrada": self.video, "saida": "previa/v.mp4", "altura": 144, "fps": 5}, self.raiz))
        self.assertEqual(p["video"]["altura"], 144)
        self.assertTrue(os.path.isfile(os.path.join(self.raiz, "previa", "v.mp4")))
        with self.assertRaisesRegex(ValueError, "fora da pasta"):
            midia_mcp.previa({"entrada": self.video, "saida": "../fora.mp4"}, self.raiz)


if __name__ == "__main__":
    unittest.main()
