"""As passadas "auto" do Revisor (steps.passadas_auto): uma só em diff pequeno, duas em diff grande ou que mexe em gate
e infraestrutura.

    cd worker && python3 -m unittest discover tests
"""

import os
import subprocess
import tempfile
import unittest

from vvbuilder_worker import steps

LIMITES = {"linhas": 300, "arquivos": 8}


def git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


class PassadasAuto(unittest.TestCase):
    def repo(self, arquivos: dict[str, str]) -> str:
        d = self.enterContext(tempfile.TemporaryDirectory())
        git("init", "-q", cwd=d)
        open(os.path.join(d, "README.md"), "w").write("x\n")
        git("add", ".", cwd=d)
        git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x", cwd=d)
        for nome, texto in arquivos.items():
            os.makedirs(os.path.dirname(os.path.join(d, nome)) or d, exist_ok=True)
            open(os.path.join(d, nome), "w").write(texto)
        git("add", "-A", cwd=d)
        return d

    def test_pequeno_uma_passada(self):
        n, porque = steps.passadas_auto(self.repo({"src/a.py": "a = 1\n" * 20}), "HEAD", LIMITES)
        self.assertEqual(n, 1)
        self.assertIn("20 linhas", porque)

    def test_grande_ou_muitos_arquivos_duas(self):
        self.assertEqual(steps.passadas_auto(self.repo({"src/a.py": "a = 1\n" * 300}), "HEAD", LIMITES)[0], 2)
        self.assertEqual(steps.passadas_auto(self.repo({f"src/{i}.py": "x\n" for i in range(8)}), "HEAD", LIMITES)[0], 2)

    def test_gate_ou_infra_duas_mesmo_pequeno(self):
        for nome in ("vvbuilder.json", ".github/workflows/ci.yml", "worker/Dockerfile", "infra/main.tf", "docker-compose.yml"):
            n, porque = steps.passadas_auto(self.repo({nome: "x\n"}), "HEAD", LIMITES)
            self.assertEqual(n, 2, nome)
            self.assertIn(nome, porque)


if __name__ == "__main__":
    unittest.main()
