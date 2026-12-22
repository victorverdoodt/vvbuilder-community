import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from vvbuilder_worker import previa_isolada as iso, verification


class Bases(unittest.TestCase):
    def test_from_e_copy_from(self):
        texto = ("# syntax comentado\nFROM node:22-slim AS deps\nRUN true\nFROM deps AS build\n"
                 "COPY --from=deps /a /b\nCOPY --from=0 /a /b\nCOPY --from=busybox:1 /bin/sh /sh\n"
                 "FROM \\\n  python:3.12-slim\nFROM scratch\n")
        self.assertEqual(iso.bases(texto), ["node:22-slim", "busybox:1", "python:3.12-slim"])

    def test_recusa_opcoes_e_variaveis(self):
        for linha in ("FROM --platform=linux/arm64 alpine", "FROM $BASE", "FROM -q", "FROM alpine junk"):
            with self.assertRaises(ValueError, msg=linha):
                iso.bases(linha + "\n")


class Runtime(unittest.TestCase):
    def test_falha_sem_o_runtime(self):
        with patch.object(iso, "RUNTIME", "runsc"), patch.object(iso, "docker", return_value=json.dumps({"runc": {}})):
            with self.assertRaisesRegex(ValueError, "runsc"):
                iso.exigir()

    def test_aceita_com_o_runtime(self):
        with patch.object(iso, "RUNTIME", "runsc"), patch.object(iso, "docker", return_value=json.dumps({"runc": {}, "runsc": {}})):
            iso.exigir()
            self.assertEqual(iso.runtime_args(), ["--runtime=runsc"])

    def test_host_e_o_comportamento_antigo(self):
        with patch.object(iso, "isolado", return_value=False), patch.object(iso, "docker") as d:
            iso.exigir()
            self.assertEqual(iso.runtime_args(), [])
            iso.construir(Path("/tmp"), "img", ["--label", "a=b"])
            self.assertEqual(d.call_args.args[:3], ("build", "--network=none", "--quiet"))
            d.assert_called_once()

    def test_build_isolado_nunca_usa_o_docker_build(self):
        chamadas = []
        def docker(*args, **kw):
            chamadas.append(args)
            if args[0] == "info":
                return json.dumps({"runsc": {}})
            if args[0] == "exec" and args[2] == "cat":
                return json.dumps({"manifests": [{"digest": "sha256:" + "a" * 64}]})
            return ""
        canos = []
        with tempfile.TemporaryDirectory() as d, patch.object(iso, "RUNTIME", "runsc"), \
                patch.object(iso, "docker", side_effect=docker), \
                patch.object(iso, "_cano", side_effect=lambda a, b, t: canos.append((a, b)) or ""):
            Path(d, "Dockerfile").write_text("FROM python:3.12-slim\nRUN pip install x\n")
            iso.construir(Path(d), "img", ["--label", "vvbuilder.preview=x"])
        self.assertFalse([c for c in chamadas if c[0] == "build"])
        run = next(c for c in chamadas if c[0] == "run")
        self.assertIn("--runtime=runsc", run)
        self.assertIn("--network=none", run)
        self.assertFalse([a for a in run if a.startswith("-v") or a.startswith("--mount") or "docker.sock" in a])
        build = canos[-1][0]
        self.assertIn("context:python:3.12-slim=oci-layout://b0@sha256:" + "a" * 64, build)
        self.assertIn("force-network-mode=none", build)
        self.assertIn("label:vvbuilder.preview=x", build)
        self.assertEqual(canos[-1][1], ["docker", "load"])
        self.assertEqual(chamadas[-1][:2], ("rm", "-fv"))

    def test_expira_buildkit_esquecido(self):
        with patch.object(iso, "docker", return_value="vvb-build-a 1\nvvb-build-b 99999999999\noutro 1"), \
                patch.object(iso, "remover") as rm:
            iso.expirar()
            rm.assert_called_once_with("vvb-build-a")

    @unittest.skipUnless(os.getenv("VV_TEST_CONTAINER"), "needs Docker com o runsc")
    def test_dockerfile_no_gvisor(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            root.joinpath("Dockerfile").write_text(
                "FROM python:3.12-slim\nRUN uname -r > /k && (python -c \"import urllib.request as r;r.urlopen('https://pypi.org',timeout=3)\" && echo rede > /r || echo sem > /r)\n"
                "HEALTHCHECK CMD true\nCMD sleep 60\n")
            iso.construir(root, "vvb-teste-iso", ["--label", "vvbuilder.teste=1"])
            try:
                saida = subprocess.check_output(["docker", "run", "--rm", "--runtime=runsc", "--network=none",
                                                 "vvb-teste-iso", "cat", "/k", "/r"], text=True).split()
                self.assertNotEqual(saida[0], os.uname().release)
                self.assertEqual(saida[1], "sem")
                self.assertEqual(iso.docker("image", "inspect", "-f", '{{index .Config.Labels "vvbuilder.teste"}}', "vvb-teste-iso"), "1")
            finally:
                subprocess.run(["docker", "image", "rm", "vvb-teste-iso"], capture_output=True)
            subprocess.check_call(["git", "init", "-q", d])
            subprocess.check_call(["git", "-C", d, "add", "."])
            subprocess.check_call(["git", "-C", d, "-c", "user.email=a@b.c", "-c", "user.name=t", "commit", "-qm", "x"])
            self.assertEqual(verification.healthcheck(root, verification.snapshot(root)), "passed")


if __name__ == "__main__":
    unittest.main()
