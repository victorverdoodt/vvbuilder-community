"""Mídia das evidências (midia.py) e o ps1-gravar (kits/ps1/ps1-gravar, no vvbuilder privado): só GIF, PNG, MP4 e WebM de verdade vão para
o painel, dentro dos tetos, e a pasta fica fora do git do job. O ps1-gravar converte os frames do PCSX-Redux (com um
emulador de mentira) e junta duas telas; precisa do ffmpeg, senão esses testes pulam.

    cd worker && python3 -m unittest discover tests
"""

import importlib.machinery
import importlib.util
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import midia

# O kit de PS1 fica no vvbuilder privado (kits/ps1); aqui o teste só roda onde ele está.
GRAVAR = os.path.join(os.path.dirname(__file__), "..", "..", "kits", "ps1", "ps1-gravar")
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 20
GIF = b"GIF89a" + b"\0" * 20
MP4 = b"\0\0\0\x18ftypisom" + b"\0" * 20


def grava(pasta, nome, dados):
    os.makedirs(pasta, exist_ok=True)
    with open(os.path.join(pasta, nome), "wb") as f:
        f.write(dados)


class Coleta(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.repo = self.dir.name
        self.pasta = os.path.join(self.repo, midia.PASTA)
        self.enviados = []

    def tearDown(self):
        self.dir.cleanup()

    def coletar(self):
        return midia.coletar(self.repo, lambda _: None, lambda nome, kind, conteudo: self.enviados.append((nome, kind, conteudo)))

    def test_sem_pasta_nao_faz_nada(self):
        self.assertIsNone(self.coletar())
        self.assertEqual(self.enviados, [])

    def test_so_formatos_de_verdade(self):
        grava(self.pasta, "a.gif", GIF)
        grava(self.pasta, "b.png", PNG)
        grava(self.pasta, "c.mp4", MP4)
        grava(self.pasta, "rom.mp4", b"\x00" * 64)  # extensão de vídeo, bytes de outra coisa
        grava(self.pasta, "jogo.bin", b"SONY COMPUTER ENTERTAINMENT")
        out = self.coletar()
        self.assertEqual([a["nome"] for a in out["arquivos"]], ["a.gif", "b.png", "c.mp4"])
        self.assertEqual(sorted(r["nome"] for r in out["recusados"]), ["jogo.bin", "rom.mp4"])
        self.assertTrue(self.enviados[0][2].startswith("data:image/gif;base64,"))
        self.assertEqual({k for _, k, _ in self.enviados}, {"midia"})

    def test_tetos_por_arquivo_e_por_job(self):
        grava(self.pasta, "a.png", PNG + b"\0" * 100)
        grava(self.pasta, "b.png", PNG + b"\0" * 100)
        grava(self.pasta, "c.png", PNG + b"\0" * 1000)
        with mock.patch.object(midia, "MAX_ARQUIVO", 500), mock.patch.object(midia, "MAX_JOB", 200):
            out = self.coletar()
        self.assertEqual([a["nome"] for a in out["arquivos"]], ["a.png"])
        motivos = {r["nome"]: r["motivo"] for r in out["recusados"]}
        self.assertIn("no job", motivos["b.png"])
        self.assertIn("por arquivo", motivos["c.png"])

    def test_o_repositorio_sobe_os_tetos_ate_o_da_maquina(self):
        grava(self.pasta, "a.png", PNG + b"\0" * 100)
        grava(self.pasta, "b.png", PNG + b"\0" * 100)
        with open(os.path.join(self.repo, "vvbuilder.json"), "w", encoding="utf-8") as f:
            json.dump({"midia": {"max_arquivo_mb": 1, "max_job_mb": 1, "max_arquivos": 1}}, f)
        with mock.patch.object(midia, "MAX_ARQUIVO", 50), mock.patch.object(midia, "MAX_JOB", 50):
            out = self.coletar()  # o padrão barraria os dois; o repositório pediu mais
        self.assertEqual([a["nome"] for a in out["arquivos"]], ["a.png"])
        self.assertIn("mais de 1 arquivos", out["recusados"][0]["motivo"])
        with mock.patch.object(midia, "TETO_ARQUIVO", 500), mock.patch.object(midia, "TETO_JOB", 300), mock.patch.object(midia, "TETO_ARQUIVOS", 60):
            self.assertEqual(midia.limites(self.repo), (500, 300, 1))  # o pedido não passa do teto da máquina
        with open(os.path.join(self.repo, "vvbuilder.json"), "w", encoding="utf-8") as f:
            json.dump({"midia": {"max_arquivo_mb": True, "max_job_mb": "x"}}, f)
        self.assertEqual(midia.limites(self.repo), (midia.MAX_ARQUIVO, midia.MAX_JOB, midia.MAX_ARQUIVOS))

    def test_link_simbolico_nao_passa(self):
        grava(self.repo, "fora.png", PNG)
        os.makedirs(self.pasta)
        os.symlink(os.path.join(self.repo, "fora.png"), os.path.join(self.pasta, "x.png"))
        self.assertEqual(self.coletar()["arquivos"], [])

    def test_pasta_fora_do_git(self):
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        midia.ignorar(self.repo)
        midia.ignorar(self.repo)
        grava(self.pasta, "a.gif", GIF)
        status = subprocess.run(["git", "status", "--porcelain"], cwd=self.repo, capture_output=True, text=True).stdout
        self.assertEqual(status, "")
        self.assertEqual(open(os.path.join(self.repo, ".git", "info", "exclude")).read().count(f"/{midia.PASTA}/"), 1)


def carregar_gravar():
    loader = importlib.machinery.SourceFileLoader("ps1_gravar", GRAVAR)
    spec = importlib.util.spec_from_loader("ps1_gravar", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


# Emulador de mentira: lê o diretório de saída e quantos frames do Lua que o ps1-gravar gerou e grava frames de 16 bpp
# (BGR555) como o takeScreenShot, com o cabeçalho que o Lua escreve.
FALSO = r'''#!/usr/bin/env python3
import re, struct, sys
script = re.search(r"dofile\(\"(.*)\"\)", sys.argv[sys.argv.index("-exec") + 1]).group(1)
lua = open(script).read()
saida, frames = re.search(r'local saida, frames, cada, pular = "(.*?)", (\d+)', lua).groups()
for n in range(1, int(frames) + 1):
    with open(f"{saida}/{n:06d}.raw", "wb") as f:
        f.write(struct.pack("<HHB", 320, 240, 16) + bytes([n * 8 % 256, 0x7C]) * (320 * 240))
'''


@unittest.skipUnless(shutil.which("ffmpeg"), "sem ffmpeg")
# O ps1-gravar é do kit de PS1, que fica fora do community: o teste só roda onde o kit está.
@unittest.skipUnless(os.path.exists(GRAVAR), "sem o kit de PS1 (kits/ps1)")
class Gravar(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.g = carregar_gravar()
        self.emu = os.path.join(self.dir.name, "emu")
        with open(self.emu, "w") as f:
            f.write(FALSO)
        os.chmod(self.emu, 0o755)

    def tearDown(self):
        self.dir.cleanup()

    def test_jogo_vira_mp4_e_gif(self):
        for ext, inicio in ((".mp4", lambda b: b[4:8] == b"ftyp"), (".gif", lambda b: b[:6] == b"GIF89a")):
            saida = os.path.join(self.dir.name, "midia", "abertura" + ext)
            self.g.main(["jogo", "--bios", "b.bin", "--iso", "j.cue", "--frames", "6", "--cada", "2", "--saida", saida,
                         "--emulador", self.emu, "--tmp", self.dir.name])
            with open(saida, "rb") as f:
                self.assertTrue(inicio(f.read(16)), ext)
            with open(saida, "rb") as f:
                self.assertIsNotNone(midia.tipo(saida, f.read(16)))

    def test_lado_a_lado(self):
        a, b = (os.path.join(self.dir.name, n) for n in ("a.mp4", "b.mp4"))
        for x in (a, b):
            self.g.main(["jogo", "--bios", "b", "--iso", "j", "--frames", "4", "--saida", x, "--emulador", self.emu, "--tmp", self.dir.name])
        saida = os.path.join(self.dir.name, "multi.mp4")
        self.g.main(["lado-a-lado", a, b, "--saida", saida])
        largura = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                                  "-of", "csv=p=0", saida], capture_output=True, text=True).stdout.strip()
        self.assertEqual(largura, "1280,480")

    def test_caminho_com_aspas_nao_quebra_o_lua(self):
        self.assertEqual(self.g.lua_str('a"b\\c'), '"a\\"b\\\\c"')
        with self.assertRaises(SystemExit):
            self.g.lua_str("a\nb")


if __name__ == "__main__":
    unittest.main()
