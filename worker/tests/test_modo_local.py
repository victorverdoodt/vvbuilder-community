"""O modo local (docker-compose.local.yml, vvpost/docs/modo-local.md): a esteira numa máquina só, com o vvpost-community
e sem o vvpost-enterprise. Confere no texto do compose o que faria o modo local voltar a precisar do repositório
privado ou quebraria o sandbox (os nomes do contêiner e do volume que o worker passa ao Docker)."""

import os
import re
import tempfile
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
COMPOSE = (RAIZ / "docker-compose.local.yml").read_text(encoding="utf-8")


def servicos() -> set[str]:
    bloco = COMPOSE.split("\nservices:\n", 1)[1].split("\nvolumes:\n", 1)[0]
    return set(re.findall(r"^  ([a-z][a-z0-9-]*):\s*$", bloco, re.M))


def variavel(nome: str) -> str:
    m = re.search(rf"^\s+{nome}: (.*)$", COMPOSE, re.M)
    assert m, nome
    return m.group(1).strip().strip('"')


class ModoLocal(unittest.TestCase):
    def test_sem_o_tenant(self):
        self.assertEqual(servicos(), {"db", "orchestrator", "worker", "fake-github"})
        self.assertEqual(variavel("TENANT_ENABLED"), "false")
        self.assertEqual(variavel("VVPOST_ENTERPRISE_MODULE"), "")

    def test_nao_le_o_vvpost_enterprise(self):
        self.assertEqual(variavel("ENTERPRISE"), "nao")
        self.assertNotIn("VVPOST_ENTERPRISE_DIR", COMPOSE)
        self.assertNotIn("../vvpost-enterprise", COMPOSE)
        self.assertIn("FROM node:24-trixie-slim AS enterprise-nao", (RAIZ / "worker/Dockerfile").read_text(encoding="utf-8"))

    def test_sandbox_com_os_nomes_do_projeto(self):
        projeto = re.search(r"^name: (\S+)$", COMPOSE, re.M).group(1)
        # O nome do projeto do Compose (-p, ou o name: daqui): a pilha de cada instalação do plugin tem o seu.
        self.assertEqual(variavel("VVBUILDER_SANDBOX_ATTACH"), "${COMPOSE_PROJECT_NAME:-" + projeto + "}-worker-1")
        self.assertEqual(variavel("VVBUILDER_SANDBOX_VOLUME"), "${COMPOSE_PROJECT_NAME:-" + projeto + "}_worker-data")
        self.assertEqual(variavel("VVBUILDER_SANDBOX_GATEWAY_HOST"), "worker")
        self.assertIn("worker-data:/data", COMPOSE)
        self.assertEqual(variavel("VVBUILDER_SANDBOX_IMAGE"), variavel("VVBUILDER_WORKER_IMAGE"))

    def test_setup_gera_o_que_o_compose_exige(self):
        exigidas = set(re.findall(r"\$\{(\w+):\?", COMPOSE))
        setup = (RAIZ / "setup.sh").read_text(encoding="utf-8")
        locais = set(re.search(r'keys="([^"]+)"', setup).group(1).split())
        self.assertLessEqual(exigidas, locais)


class ContratoEmObk(unittest.TestCase):
    def test_obk_conta_como_contrato(self):
        from vvbuilder_worker import steps  # noqa: F401 (carrega os módulos na ordem do worker)
        from vvbuilder_worker.passo_gates import arquivos_de_contrato
        with tempfile.TemporaryDirectory() as ws:
            for rel in ("connectors/pedidos.connector.obk", "environments/vvbuilder.env.obk", ".vvpost/x.obk"):
                os.makedirs(os.path.dirname(os.path.join(ws, rel)), exist_ok=True)
                open(os.path.join(ws, rel), "w").close()
            self.assertEqual(arquivos_de_contrato(ws), ["connectors/pedidos.connector.obk"])


if __name__ == "__main__":
    unittest.main()
