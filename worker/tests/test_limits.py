"""O teto do passo nas CLIs (agents.limit_guard e o --max-turns/--max-budget-usd do Claude Code), com CLIs de mentira no PATH.

    cd worker && python3 -m unittest discover tests
"""

import json
import os
import stat
import tempfile
import unittest

from vvbuilder_worker import agents, observe
from vvbuilder_worker.util import LimitReached

# Um Codex que nunca para: um comando por linha, para sempre.
CODEX = """#!/usr/bin/env python3
import json, sys, time
print(json.dumps({"type": "thread.started", "thread_id": "t1"}), flush=True)
i = 0
while True:
    i += 1
    print(json.dumps({"type": "item.started", "item": {"id": f"c{i}", "type": "command_execution", "command": "ls"}}), flush=True)
    print(json.dumps({"type": "item.completed", "item": {"id": f"c{i}", "type": "command_execution", "command": "ls", "aggregated_output": "", "exit_code": 0}}), flush=True)
    time.sleep(0.05)
"""

# Um OpenCode que gasta US$ 0,30 por passo do modelo.
OPENCODE = """#!/usr/bin/env python3
import json, time
while True:
    print(json.dumps({"type": "step_finish", "sessionID": "s1", "part": {"tokens": {"input": 10, "output": 5}, "cost": 0.3}}), flush=True)
    time.sleep(0.05)
"""

# Um Claude Code que grava os argumentos e termina como no teto de turnos.
CLAUDE = """#!/usr/bin/env python3
import json, os, sys
open(os.environ["ARGS_OUT"], "w").write(json.dumps(sys.argv[1:]))
print(json.dumps({"type": "result", "subtype": "error_max_turns", "num_turns": 5, "usage": {}, "total_cost_usd": 0.1}), flush=True)
sys.exit(1)
"""


class Teto(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.bin = os.path.join(self.dir.name, "bin")
        os.makedirs(self.bin)
        self.repo = os.path.join(self.dir.name, "repo")
        os.makedirs(self.repo)
        self.old_path = os.environ["PATH"]
        os.environ["PATH"] = self.bin + os.pathsep + self.old_path
        self.runs = []
        observe.use_observer(self.runs.append)

    def tearDown(self):
        os.environ["PATH"] = self.old_path
        observe.use_observer(None)
        self.dir.cleanup()

    def cli(self, name, text):
        path = os.path.join(self.bin, name)
        open(path, "w").write(text)
        os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)

    def test_codex_para_no_teto_de_turnos(self):
        self.cli("codex", CODEX)
        with self.assertRaises(LimitReached) as e:
            agents.run_agent("codex", "faça", self.repo, None, lambda _: None, timeout=30, model="gpt-5", limits={"max_turns": 5})
        self.assertTrue(str(e.exception).startswith("limite: "), e.exception)
        self.assertIn("teto de 5", str(e.exception))
        self.assertEqual(self.runs[-1]["outcome"], str(e.exception))

    def test_opencode_para_no_orcamento(self):
        self.cli("opencode", OPENCODE)
        with self.assertRaises(LimitReached) as e:
            agents.run_agent("opencode", "faça", self.repo, None, lambda _: None, timeout=30, limits={"max_turns": 500, "budget_usd": 1.0})
        self.assertIn("US$ 1.00 que restavam", str(e.exception))
        self.assertGreater(self.runs[-1]["cost_usd"], 1.0)

    def test_opencode_no_sandbox_fala_com_os_provedores_pelo_portao(self):
        # Regressão do job #167: deepseek/... saía direto para api.deepseek.com e o sandbox recusava.
        self.cli("opencode", "#!/usr/bin/env python3\nimport os, shutil\nshutil.copy(os.environ['OPENCODE_CONFIG'], os.environ['ARGS_OUT'])\n")
        out = os.path.join(self.dir.name, "config.json")
        os.environ.update({"ARGS_OUT": out, "VVBUILDER_GATEWAY_BASE": "http://portao:8399"})
        try:
            agents.run_agent("opencode", "faça", self.repo, None, lambda _: None, timeout=30, model="deepseek/deepseek-flash")
        finally:
            del os.environ["ARGS_OUT"], os.environ["VVBUILDER_GATEWAY_BASE"]
        config = json.load(open(out))
        self.assertEqual(config["provider"]["deepseek"]["options"]["baseURL"], "http://portao:8399/deepseek/v1")
        self.assertEqual(config["provider"]["anthropic"]["options"]["baseURL"], "http://portao:8399/anthropic/v1")

    def test_claude_recebe_o_teto_e_diz_qual_foi(self):
        self.cli("claude", CLAUDE)
        out = os.path.join(self.dir.name, "args.json")
        os.environ["ARGS_OUT"] = out
        try:
            with self.assertRaises(LimitReached) as e:
                agents.run_agent("claude-code", "faça", self.repo, None, lambda _: None, timeout=30, limits={"max_turns": 5, "budget_usd": 2.5})
        finally:
            del os.environ["ARGS_OUT"]
        args = json.load(open(out))
        self.assertEqual(args[args.index("--max-turns") + 1], "5")
        self.assertEqual(args[args.index("--max-budget-usd") + 1], "2.50")
        self.assertIn("teto de 5 turnos", str(e.exception))

    def test_sem_limites_vale_o_padrao(self):
        self.cli("claude", CLAUDE.replace("error_max_turns", "success"))
        out = os.path.join(self.dir.name, "args.json")
        os.environ["ARGS_OUT"] = out
        try:
            agents.run_agent("claude-code", "faça", self.repo, None, lambda _: None, timeout=30)
        finally:
            del os.environ["ARGS_OUT"]
        args = json.load(open(out))
        self.assertEqual(args[args.index("--max-turns") + 1], "80")
        self.assertNotIn("--max-budget-usd", args)


if __name__ == "__main__":
    unittest.main()
