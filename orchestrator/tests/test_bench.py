"""O conjunto do benchmark (app/bench) se sustenta: cada caso aplica o defeito na base, os testes visíveis passam com o
defeito (nada entrega o bug de graça), o oráculo reprova o defeito e aprova a correção, e a base passa em tudo. Com
VVPOST_CLI (o cli.js do vvpost-community), também o contrato: lint e cenários passam com o defeito. Sem banco:

    cd orchestrator && python3 -m unittest discover tests
"""

import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
import unittest

from app import benchmark

NODE = shutil.which("node")


def write(root: str, files: dict) -> None:
    for rel, content in files.items():
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)


def node_test(root: str, args: list[str]) -> tuple[int, str]:
    r = subprocess.run([NODE, "--test", *args], cwd=root, capture_output=True, text=True, timeout=120)
    return r.returncode, r.stdout + r.stderr


def oracle(root: str, caso: str) -> tuple[int, str]:
    o = benchmark.oracle_payload(caso)
    write(os.path.join(root, o["dir"]), o["files"])
    try:
        return node_test(root, o["command"][2:])
    finally:
        shutil.rmtree(os.path.join(root, o["dir"]))


class Conjunto(unittest.TestCase):
    def test_versao_estavel_e_casos(self):
        c = benchmark.conjunto()
        self.assertEqual(len(c["versao"]), 12)
        self.assertGreaterEqual(len(c["casos"]), 8)
        for k in c["casos"]:
            self.assertIn(k["nivel"], ("fácil", "média", "difícil"))
            self.assertTrue(k["titulo"] and k["categoria"])
        self.assertEqual(benchmark.conjunto()["versao"], c["versao"])

    def test_oraculo_nao_vai_no_repositorio(self):
        for c in benchmark.conjunto()["casos"]:
            files = benchmark.seed(c["id"])["files"]
            self.assertFalse(any(benchmark.ORACLE_DIR in p or "oraculo" in p for p in files), c["id"])
            self.assertNotIn(benchmark.caso(c["id"])["oraculo"], json.dumps(files))

    def test_troca_que_nao_acha_o_trecho(self):
        with self.assertRaises(benchmark.ConjuntoInvalido):
            benchmark.apply_bug({"a.js": "x"}, [{"arquivo": "a.js", "de": "y", "para": "z"}], "teste")

    def test_resultado(self):
        self.assertEqual(benchmark.outcome(True, True), "acertou")
        self.assertEqual(benchmark.outcome(True, False), "entrega_errada")
        self.assertEqual(benchmark.outcome(False, True), "barrada")
        self.assertEqual(benchmark.outcome(False, False), "nao_corrigiu")

    def test_resumo(self):
        rows = [{"status": "done", "outcome": "acertou", "metrics": {"cost_usd": 0.4, "agent_s": 30, "fixes": 1, "first_gates_ok": False}},
                {"status": "done", "outcome": "entrega_errada", "metrics": {"cost_usd": 0.2, "agent_s": 10, "fixes": 0, "first_gates_ok": True}},
                {"status": "done", "outcome": "cancelado", "metrics": None},
                {"status": "running", "outcome": None, "metrics": None}]
        s = benchmark.summarize(rows)
        self.assertEqual((s["validas"], s["acertou"], s["cancelado"]), (2, 1, 1))
        self.assertEqual(s["taxa_acerto"], 0.5)
        self.assertEqual(s["taxa_entrega_errada"], 0.5)
        self.assertAlmostEqual(s["custo_por_acerto"], 0.6)
        self.assertEqual(s["agente_p50_s"], 20)
        self.assertEqual(s["taxa_gates_de_primeira"], 0.5)
        self.assertIsNone(s["tokens_por_acerto"])

    def test_tokens_por_acerto_somam_cache_e_contam_as_erradas(self):
        tok = lambda i, cr, cc, o: {"tokens_in": i, "cache_read": cr, "cache_creation": cc, "tokens_out": o}
        rows = [{"status": "done", "outcome": "acertou", "metrics": tok(1000, 30000, 2000, 500)},
                {"status": "done", "outcome": "acertou", "metrics": tok(800, 20000, 0, 200)},
                {"status": "done", "outcome": "nao_corrigiu", "metrics": tok(500, 10000, 1000, None)}]
        self.assertEqual(benchmark.summarize(rows)["tokens_por_acerto"], (33500 + 21000 + 11500) / 2)
        self.assertIsNone(benchmark.summarize(rows[2:])["tokens_por_acerto"])


@unittest.skipUnless(NODE, "sem node")
class Casos(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="bench-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_base_passa_em_tudo(self):
        write(self.tmp, benchmark._load()["base"])
        code, out = node_test(self.tmp, [])
        self.assertEqual(code, 0, out[-2000:])
        for c in benchmark.conjunto()["casos"]:
            code, out = oracle(self.tmp, c["id"])
            self.assertEqual(code, 0, f"{c['id']}: o oráculo reprova a base\n{out[-2000:]}")

    def test_cada_caso(self):
        for c in benchmark.conjunto()["casos"]:
            with self.subTest(caso=c["id"]):
                root = os.path.join(self.tmp, c["id"])
                write(root, benchmark.seed(c["id"])["files"])
                code, out = node_test(root, [])
                self.assertEqual(code, 0, f"os testes visíveis já pegam o defeito\n{out[-2000:]}")
                code, out = oracle(root, c["id"])
                self.assertNotEqual(code, 0, "o oráculo não pega o defeito")
                self.assertRegex(out, r"not ok \d+ - caso: ", "o teste do caso não falhou (só a regressão)")
                sim = benchmark.simulated_payload(c["id"])
                write(root, sim["files"])
                code, out = oracle(root, c["id"])
                if sim["erra"]:
                    self.assertNotEqual(code, 0)
                else:
                    self.assertEqual(code, 0, f"a correção não passa no oráculo\n{out[-2000:]}")


@unittest.skipUnless(NODE and os.environ.get("VVPOST_CLI"), "sem node ou sem VVPOST_CLI")
class Contrato(unittest.TestCase):
    """Os gates de contrato passam com o defeito: o lint e os cenários do VVPost contra a aplicação rodando."""

    def test_contrato_passa_com_o_defeito(self):
        cli = os.environ["VVPOST_CLI"]
        for c in benchmark.conjunto()["casos"]:
            with self.subTest(caso=c["id"]), tempfile.TemporaryDirectory() as root:
                write(root, benchmark.seed(c["id"])["files"])
                r = subprocess.run([NODE, cli, "validate", "--workspace", "vvpost", "--lint"], cwd=root, capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                with socket.socket() as s:
                    s.bind(("127.0.0.1", 0))
                    port = s.getsockname()[1]
                app = subprocess.Popen([NODE, "src/server.js"], cwd=root, env={**os.environ, "API_TOKEN": "tk", "PORT": str(port), "HOST": "127.0.0.1"},
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                try:
                    for _ in range(50):
                        try:
                            socket.create_connection(("127.0.0.1", port), 0.2).close()
                            break
                        except OSError:
                            time.sleep(0.1)
                    secrets = os.path.join(root, "..", f"secrets-{c['id']}.json")
                    with open(secrets, "w") as f:
                        json.dump({"vvbuilder": {"API_TOKEN": "tk"}}, f)
                    r = subprocess.run([NODE, cli, "run", "--workspace", "vvpost", "--env", "vvbuilder", "--var", f"BASE_URL=http://127.0.0.1:{port}",
                                        "--secrets", secrets, "--no-color"], cwd=root, capture_output=True, text=True, timeout=120)
                    os.remove(secrets)
                    self.assertEqual(r.returncode, 0, r.stdout[-3000:])
                finally:
                    app.terminate()
                    app.wait(5)


if __name__ == "__main__":
    unittest.main()
