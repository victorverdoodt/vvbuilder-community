"""O disco do worker (disco.py): retenção das pastas de job guardando a mídia, folga mínima e a faxina do Docker sem
tocar em volume.

    cd worker && python3 -m unittest tests.test_disco
"""

import os
import subprocess
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import disco


class Pastas(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.p = mock.patch.object(disco, "DATA", self.tmp)
        self.p.start()

    def tearDown(self):
        self.p.stop()
        subprocess.run(["rm", "-rf", self.tmp])

    def criar(self, job: int, rel: str, conteudo: bytes = b"x") -> str:
        caminho = os.path.join(self.tmp, "work", f"job-{job}", rel)
        os.makedirs(os.path.dirname(caminho), exist_ok=True)
        with open(caminho, "wb") as f:
            f.write(conteudo)
        return caminho

    def test_apaga_a_pasta_do_job_e_guarda_a_midia_da_evidencia(self):
        self.criar(7, "repo/src/main.c")
        self.criar(7, "repo/build/recomp.bin", b"0" * 4096)
        self.criar(7, "ghidra/projeto.gpr")
        self.criar(7, "repo/evidencias/midia/batalha.gif", b"GIF89a")
        self.criar(7, "capturas/inicio.png", b"\x89PNG")
        self.criar(8, "repo/src/main.c")
        self.criar(9, "repo/src/main.c")
        os.makedirs(os.path.join(self.tmp, "work", "outra-coisa"))
        self.assertEqual(disco.pastas(), [7, 8, 9])
        # 8 tem passo rodando; 99 não tem pasta aqui; "x" não é job.
        self.assertEqual(disco.limpar_jobs([7, 8, 99, "x"], ocupados={8}), [7])
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "work", "job-7")))
        guardada = os.path.join(self.tmp, "evidencias", "job-7")
        with open(os.path.join(guardada, "midia", "batalha.gif"), "rb") as f:
            self.assertEqual(f.read(), b"GIF89a")
        self.assertTrue(os.path.exists(os.path.join(guardada, "capturas", "inicio.png")))
        self.assertFalse(os.path.exists(os.path.join(guardada, "repo")))
        self.assertEqual(disco.pastas(), [8, 9])

    def test_folga_minima(self):
        with mock.patch.dict(os.environ, {"VVBUILDER_DISCO_FOLGA_GB": "1000000"}):
            self.assertTrue(disco.pouco())
            self.assertTrue(disco.estado()["pouco"])
        with mock.patch.dict(os.environ, {"VVBUILDER_DISCO_FOLGA_GB": "0"}):
            self.assertFalse(disco.pouco())
        # Sem a variável: 30 GB ou 15% do disco, o que for menor.
        with mock.patch.dict(os.environ, {"VVBUILDER_DISCO_FOLGA_GB": ""}), \
                mock.patch.object(disco, "_total_livre", return_value=(100 * disco.GB, 20 * disco.GB)):
            self.assertEqual(disco.folga(), 15 * disco.GB)
            self.assertFalse(disco.pouco())
        with mock.patch.dict(os.environ, {"VVBUILDER_DISCO_FOLGA_GB": ""}), \
                mock.patch.object(disco, "_total_livre", return_value=(1000 * disco.GB, 29 * disco.GB)):
            self.assertEqual(disco.folga(), 30 * disco.GB)
            self.assertTrue(disco.pouco())

    def test_medir_por_categoria(self):
        self.criar(7, "repo/a.bin", b"0" * 8192)
        uso = disco.medir()
        self.assertEqual(uso["pastas_de_job"], 1)
        self.assertGreaterEqual(disco._du([os.path.join(self.tmp, "work")]), 8192)
        self.assertIn("jobs_gb", uso)
        self.assertEqual(uso["evidencias_gb"], 0)


class FaxinaDocker(unittest.TestCase):
    def docker(self, respostas: dict):
        chamadas = []

        def fake(*args, timeout=None):
            chamadas.append(args)
            for prefixo, (rc, out) in respostas.items():
                if args[:len(prefixo)] == prefixo:
                    return subprocess.CompletedProcess(args, rc, out, "")
            return subprocess.CompletedProcess(args, 0, "", "")
        return fake, chamadas

    def test_tira_sandboxes_parados_imagens_velhas_e_build_cache_sem_tocar_em_volume(self):
        fake, chamadas = self.docker({
            ("container", "prune"): (0, "Deleted Containers:\nabc\n\nTotal reclaimed space: 3GB\n"),
            ("image", "inspect"): (0, "sha256:novo\n"),
            ("images",): (0, "reg/vvbuilder-worker:pc-2\tsha256:novo\t2026-11-03 02:00:00 +0000 UTC\n"
                             "reg/vvbuilder-worker:pc-1\tsha256:velho\t2026-10-01 10:00:00 +0000 UTC\n"
                             "reg/vvbuilder-worker:pc-0\tsha256:usada\t2026-09-01 10:00:00 +0000 UTC\n"
                             "reg/vvbuilder-worker:pc-3\tsha256:mais-nova\t2026-10-20 10:00:00 +0000 UTC\n"
                             "reg/vvbuilder-worker:<none>\tsha256:solta\t2026-08-01 10:00:00 +0000 UTC\n"),
            ("rmi", "reg/vvbuilder-worker:pc-0"): (1, ""),  # um contêiner usa: fica
            ("builder", "prune", "-f", "--max-used-space"): (1, ""),  # Docker antigo: cai no --keep-storage
            ("builder", "prune", "-f", "--keep-storage"): (0, "Total:\t12GB\n"),
        })
        feito = disco.faxina_docker(fake, "reg/vvbuilder-worker:pc-2", "vvbuilder.sandbox")
        self.assertIn(("container", "prune", "-f", "--filter", "label=vvbuilder.sandbox"), chamadas)
        # A mais recente além da atual fica, mesmo velha.
        self.assertNotIn(("rmi", "reg/vvbuilder-worker:pc-3"), chamadas)
        self.assertIn(("rmi", "reg/vvbuilder-worker:pc-1"), chamadas)
        self.assertNotIn(("rmi", "reg/vvbuilder-worker:pc-2"), chamadas)
        self.assertFalse([c for c in chamadas if c[0] == "rmi" and "-f" in c])
        self.assertIn(("builder", "prune", "-f", "--keep-storage", f"{int(disco.CACHE_GB * 1024)}mb"), chamadas)
        self.assertIn("imagem reg/vvbuilder-worker:pc-1", feito)
        self.assertNotIn("imagem reg/vvbuilder-worker:pc-0", feito)
        # ROM, BIOS e Ghidra moram em volumes: nada aqui chega perto deles.
        self.assertFalse([c for c in chamadas if "volume" in c or "--volumes" in c or c[:2] == ("system", "prune")])

    def test_tag_recem_construida_fica_ate_a_troca_usar(self):
        agora = disco.time.time()
        recente = disco.time.strftime("%Y-%m-%d %H:%M:%S +0000 UTC", disco.time.gmtime(agora - 600))
        fake, chamadas = self.docker({
            ("image", "inspect"): (0, "sha256:atual\n"),
            ("images",): (0, f"reg/vvbuilder-worker:pc-b9f1229\tsha256:nova\t{recente}\n"
                             f"reg/vvbuilder-worker:pc-a\tsha256:a\t{recente}\n"
                             "reg/vvbuilder-worker:pc-sem-data\tsha256:b\t?\n"
                             "reg/vvbuilder-worker:pc-velha\tsha256:c\t2026-01-01 00:00:00 +0000 UTC\n"
                             "reg/vvbuilder-worker:pc-velha2\tsha256:d\t2026-01-02 00:00:00 +0000 UTC\n"),
        })
        feito = disco.faxina_docker(fake, "reg/vvbuilder-worker:pc-atual", "vvbuilder.sandbox")
        apagadas = {c[1] for c in chamadas if c[0] == "rmi"}
        self.assertEqual(apagadas, {"reg/vvbuilder-worker:pc-velha", "reg/vvbuilder-worker:pc-velha2"})
        self.assertTrue(any(f.startswith("mantidas (recentes):") and "pc-b9f1229" in f for f in feito))

    def test_nome_antigo_e_orquestrador_entram_e_outro_projeto_nao(self):
        """O PC do dono: o worker passou de vvbuilder-worker:pc-* para ghcr.io e depois vvpost-kits, e o que ficou com o nome
        antigo (e todo orquestrador) nunca saía."""
        ghcr, data = "ghcr.io/victorverdoodt/vvbuilder", "00:00:00 +0000 UTC"
        fake, chamadas = self.docker({
            ("image", "inspect"): (0, "sha256:kit2\n"),
            ("ps", "-aq"): (0, "c1\nc2\n"),
            ("inspect", "--format", "{{.Image}}"): (0, "sha256:kit2\nsha256:orq3\n"),
            ("images",): (0, f"vvpost-kits/vvbuilder-local:b\tsha256:kit2\t2026-01-09 {data}\n"
                             f"vvpost-kits/vvbuilder-local:a\tsha256:kit1\t2026-01-08 {data}\n"
                             f"vvbuilder-worker:pc-2\tsha256:pc2\t2026-01-02 {data}\n"
                             f"vvbuilder-worker:pc-1\tsha256:pc1\t2026-01-01 {data}\n"
                             f"{ghcr}-worker:v2\tsha256:w2\t2026-01-07 {data}\n"
                             f"{ghcr}-worker:v1\tsha256:w1\t2026-01-06 {data}\n"
                             f"{ghcr}-orchestrator:v3\tsha256:orq3\t2026-01-07 {data}\n"
                             f"{ghcr}-orchestrator:v2\tsha256:orq2\t2026-01-06 {data}\n"
                             f"{ghcr}-orchestrator:v1\tsha256:orq1\t2026-01-05 {data}\n"
                             f"loja-api:v2\tsha256:l2\t2026-01-02 {data}\n"
                             f"loja-api:v1\tsha256:l1\t2026-01-01 {data}\n"
                             f"outro/vvbuilder-worker-x:v1\tsha256:x1\t2026-01-01 {data}\n"),
        })
        disco.faxina_docker(fake, "vvpost-kits/vvbuilder-local:b", "vvbuilder.sandbox")
        self.assertEqual({c[1] for c in chamadas if c[0] == "rmi"},
                         {"vvbuilder-worker:pc-1", f"{ghcr}-worker:v1", f"{ghcr}-orchestrator:v1"})


if __name__ == "__main__":
    unittest.main()
