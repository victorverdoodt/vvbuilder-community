"""O que o worker passa a cada CLI além do prompt: o arquivo de regras do repositório (o Codex e o Gemini leem o
CLAUDE.md quando falta o AGENTS.md) e o JSON Schema da resposta final (esquemas.py), com CLIs de mentira no PATH.

    cd worker && python3 -m unittest discover tests
"""

import json
import os
import stat
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import adaptadores, agents, esquemas, observe

# Uma CLI que grava os argumentos e responde como o Codex (--json) ou o Claude Code (stream-json).
CODEX = """#!/usr/bin/env python3
import json, os, sys
open(os.environ["ARGS_OUT"], "w").write(json.dumps(sys.argv[1:]))
print(json.dumps({"type": "thread.started", "thread_id": "t1"}), flush=True)
print(json.dumps({"type": "item.completed", "item": {"id": "m", "type": "agent_message", "text": '{"veredito": "aprovar", "resumo": "ok", "achados": []}'}}), flush=True)
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1, "cached_input_tokens": 0, "output_tokens": 1}}), flush=True)
"""

CLAUDE = """#!/usr/bin/env python3
import json, os, sys
open(os.environ["ARGS_OUT"], "w").write(json.dumps(sys.argv[1:]))
print(json.dumps({"type": "result", "subtype": "success", "num_turns": 2, "usage": {}, "total_cost_usd": 0.01,
                  "result": '{"veredito": "aprovar", "resumo": "ok", "achados": []}'}), flush=True)
"""

GEMINI = """#!/usr/bin/env python3
import json, os, sys
open(os.environ["ARGS_OUT"], "w").write(json.dumps(sys.argv[1:]))
"""


class Regras(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.bin = os.path.join(self.dir.name, "bin")
        os.makedirs(self.bin)
        self.repo = os.path.join(self.dir.name, "repo")
        os.makedirs(self.repo)
        self.out = os.path.join(self.dir.name, "args.json")
        self.env = mock.patch.dict(os.environ, {"PATH": self.bin + os.pathsep + os.environ["PATH"], "ARGS_OUT": self.out})
        self.env.start()
        observe.use_observer(lambda _: None)

    def tearDown(self):
        self.env.stop()
        observe.use_observer(None)
        self.dir.cleanup()

    def cli(self, name, text):
        path = os.path.join(self.bin, name)
        open(path, "w").write(text)
        os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)

    def args(self):
        return json.load(open(self.out))

    def test_codex_le_o_claude_md_e_segue_o_schema(self):
        self.cli("codex", CODEX)
        code, out = agents.run_agent("codex", "revise", self.repo, None, lambda _: None, timeout=30, model="gpt-5", step="critique",
                                     schema=esquemas.CRITIQUE)
        self.assertEqual(code, 0)
        args = self.args()
        self.assertEqual(args[args.index("-c") + 1], 'project_doc_fallback_filenames=["CLAUDE.md"]')
        path = args[args.index("--output-schema") + 1]
        # Fora do repositório, para não entrar no diff.
        self.assertFalse(os.path.abspath(path).startswith(os.path.abspath(self.repo) + os.sep))
        self.assertEqual(json.load(open(path)), esquemas.CRITIQUE)
        self.assertIn('"veredito": "aprovar"', out)

    def test_codex_sem_schema_nao_recebe_output_schema(self):
        self.cli("codex", CODEX)
        agents.run_agent("codex", "faça", self.repo, None, lambda _: None, timeout=30, model="gpt-5", step="code")
        self.assertNotIn("--output-schema", self.args())
        self.assertIn('project_doc_fallback_filenames=["CLAUDE.md"]', self.args())

    def test_claude_recebe_o_schema_inline(self):
        self.cli("claude", CLAUDE)
        agents.run_agent("claude-code", "analise", self.repo, None, lambda _: None, timeout=30, step="analyze", schema=esquemas.ANALYZE)
        args = self.args()
        self.assertEqual(json.loads(args[args.index("--json-schema") + 1]), esquemas.ANALYZE)

    def test_gemini_le_agents_claude_e_gemini_md(self):
        self.cli("gemini", GEMINI)
        home = os.path.join(self.dir.name, "home")
        with mock.patch.object(adaptadores, "HOME", home):
            agents.run_agent("gemini", "faça", self.repo, None, lambda _: None, timeout=30)
            settings = json.load(open(os.path.join(home, ".gemini", "settings.json")))
        self.assertEqual(settings["context"]["fileName"], ["AGENTS.md", "CLAUDE.md", "GEMINI.md"])

    def test_schemas_no_modo_estrito(self):
        # O modo estrito da OpenAI (o do --output-schema do Codex): todo campo em required e nada a mais, em todo objeto.
        def objetos(s):
            if isinstance(s, dict):
                if s.get("type") == "object":
                    yield s
                for v in s.values():
                    yield from objetos(v)
        for schema in esquemas.POR_PASSO.values():
            for o in objetos(schema):
                self.assertIs(o["additionalProperties"], False)
                self.assertEqual(sorted(o["required"]), sorted(o["properties"]))


if __name__ == "__main__":
    unittest.main()
