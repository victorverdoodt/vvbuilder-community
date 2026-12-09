"""O Compose que o VVPost sobe sem o clone (scripts/compose_vvpost.py): só imagens fixadas na tag, sem build, sem
caminho da máquina além do socket do Docker e a porta só em 127.0.0.1."""

import importlib.util
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("compose_vvpost", RAIZ / "scripts" / "compose_vvpost.py")
compose_vvpost = importlib.util.module_from_spec(spec)
spec.loader.exec_module(compose_vvpost)


class ComposeVvpostTest(unittest.TestCase):
    def test_imagens_na_tag_sem_build_nem_pasta_daqui(self):
        doc = compose_vvpost.gerar("v1.2.3")
        self.assertEqual(doc["name"], "vvbuilder-local")
        self.assertEqual(set(doc["services"]), {"db", "orchestrator", "worker"})
        for nome, servico in doc["services"].items():
            self.assertNotIn("build", servico, nome)
            self.assertNotIn("${", servico["image"], nome)
            for v in servico.get("volumes", []):
                origem = v.split(":")[0]
                self.assertTrue(origem == "/var/run/docker.sock" or not origem.startswith(("/", ".", "~")), v)
        self.assertEqual(doc["services"]["worker"]["image"], "ghcr.io/victorverdoodt/vvbuilder-worker:v1.2.3")
        self.assertEqual(doc["services"]["worker"]["environment"]["VVBUILDER_SANDBOX_IMAGE"], "ghcr.io/victorverdoodt/vvbuilder-worker:v1.2.3")
        self.assertEqual(doc["services"]["orchestrator"]["ports"], ["127.0.0.1:${VVBUILDER_PORT:-8090}:8090"])
        self.assertFalse(any(k.startswith("x-") for k in doc))

    def test_manifesto_bate_com_o_arquivo(self):
        m = compose_vvpost.manifesto("v1.2.3")
        texto = compose_vvpost.texto("v1.2.3")
        for imagem in m["images"]:
            self.assertIn(f"image: {imagem}", texto)
        for segredo in m["secrets"]:
            self.assertIn("${" + segredo, texto)
        self.assertIn("${VVBUILDER_PORT", texto)
        self.assertIn("${DOCKER_GID", texto)

    def test_tag_invalida(self):
        with self.assertRaises(ValueError):
            compose_vvpost.gerar("latest")


if __name__ == "__main__":
    unittest.main()
