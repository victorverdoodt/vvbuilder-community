"""O prompt grande vai num arquivo, não no argumento da CLI (argumento.py). DW3, 05/11: o fix-11 do 423 falhou com
"[Errno 7] Argument list too long: 'opencode'". Sem rede:

    cd worker && python3 -m unittest discover tests
"""

import os
import subprocess
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import agents, argumento, observe


class Argumento(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.repo = os.path.join(self.dir.name, "repo")
        os.makedirs(self.repo)
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        self.prompt = "Corrija o item 28.\n" + "critério e mapa " * 13000  # ~200 KB

    def tearDown(self):
        self.dir.cleanup()

    def test_prompt_de_200_kb_vai_no_arquivo(self):
        self.assertGreater(len(self.prompt.encode()), 200_000)
        arg = argumento.preparar(self.prompt, self.repo, lambda _: None)
        self.assertLess(len(arg.encode()), 1000)
        self.assertIn(argumento.ARQUIVO, arg)
        self.assertEqual(open(os.path.join(self.repo, argumento.ARQUIVO)).read(), self.prompt)
        # Fora do git: o "add -A" do worker não o leva para o commit.
        st = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=self.repo, capture_output=True, text=True).stdout
        self.assertNotIn(argumento.ARQUIVO, st)
        # O argumento curto passa no execve; o prompt inteiro não passaria.
        self.assertEqual(subprocess.run(["true", arg]).returncode, 0)
        with self.assertRaises(OSError):
            subprocess.run(["true", self.prompt])
        argumento.preparar(self.prompt, self.repo, lambda _: None)  # a segunda vez não repete a linha no exclude
        self.assertEqual(open(os.path.join(self.repo, ".git", "info", "exclude")).read().count(argumento.ARQUIVO), 1)

    def test_prompt_pequeno_fica_e_tira_o_arquivo_velho(self):
        argumento.preparar(self.prompt, self.repo, lambda _: None)
        self.assertEqual(argumento.preparar("faça X", self.repo, lambda _: None), "faça X")
        self.assertFalse(os.path.exists(os.path.join(self.repo, argumento.ARQUIVO)))

    def test_cada_cli_recebe_o_argumento_curto(self):
        for agente in ("opencode", "claude-code", "codex", "gemini"):
            with mock.patch.object(agents, "run", return_value=(0, "")) as run, \
                 mock.patch.object(agents, "HOME", self.dir.name, create=True):
                agents._run_cli(agente, self.prompt, self.repo, None, lambda _: None, 60, None, observe.stream_for(agente, None), {})
            cmd = run.call_args.args[0]
            self.assertTrue(all(len(str(a).encode()) < 64 * 1024 for a in cmd), agente)
            self.assertTrue(any(argumento.ARQUIVO in str(a) for a in cmd), agente)


if __name__ == "__main__":
    unittest.main()
