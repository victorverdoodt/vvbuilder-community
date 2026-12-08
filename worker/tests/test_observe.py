"""Os leitores da saída JSON das CLIs (observe.py) contra saídas reais: fixtures/ tem o que o Codex 0.164, o Gemini 0.65
e o OpenCode 1.19 imprimiram numa execução contra um modelo falso (uma chamada de shell e a resposta).

    cd worker && python3 -m unittest discover tests
"""

import json
import unittest
from pathlib import Path

from vvbuilder_worker import observe

FIXTURES = Path(__file__).parent / "fixtures"


def read(agent: str, model: str | None = None, extra: list[dict] | None = None) -> tuple[observe.CliStream, list[str]]:
    stream = observe.stream_for(agent, model)
    assert isinstance(stream, observe.CliStream)
    shown: list[str] = []
    lines = (FIXTURES / f"{agent}.jsonl").read_text().splitlines()
    for line in [*lines, *(json.dumps(e) for e in extra or [])]:
        shown.extend(stream.feed(line + "\n"))
    return stream, shown


class Codex(unittest.TestCase):
    def test_tokens_sem_o_cache_e_sem_custo(self):
        s, shown = read("codex", "gpt-fake")
        r = s.summary()
        # input_tokens 2400 com 2000 do cache: a entrada fica com o que não veio do cache, como no Claude Code.
        self.assertEqual(r["usage"], {"input": 400, "output": 100, "cache_read": 2000, "cache_creation": 0})
        self.assertEqual(r["models"]["gpt-fake"]["cost_usd"], None)
        self.assertEqual((r["turns"], r["outcome"]), (1, "success"))
        self.assertEqual(s.text(), "Pronto: rodei o comando.")
        self.assertIn("→ shell /bin/bash -lc 'echo oi'", shown)

    def test_ferramentas_viram_eventos_com_resultado(self):
        s, _ = read("codex", "gpt-fake")
        kinds = [(e["kind"], e.get("name")) for e in s.events]
        self.assertIn(("tool_use", "shell"), kinds)
        result = next(e for e in s.events if e["kind"] == "tool_result")
        self.assertEqual((result["output"], result["error"]), ("oi\n", False))

    def test_comando_que_falha_e_turno_que_falha(self):
        fail = {"id": "item_9", "type": "command_execution", "command": "npm test", "aggregated_output": "1 falhou", "exit_code": 1, "status": "failed"}
        s, shown = read("codex", None, [{"type": "item.started", "item": {**fail, "exit_code": None, "status": "in_progress"}},
                                        {"type": "item.completed", "item": fail}, {"type": "turn.failed", "error": {"message": "limite de uso"}}])
        self.assertTrue(any(line.startswith("← erro (saiu com 1)") for line in shown))
        self.assertEqual(s.summary()["outcome"], "error")
        self.assertEqual(s.summary()["models"], {})  # sem modelo conhecido, os tokens ficam só no total


class Gemini(unittest.TestCase):
    def test_tokens_por_modelo_com_raciocinio_na_saida(self):
        s, shown = read("gemini")
        r = s.summary()
        # total 2540 = prompt 2400 + resposta 100 + raciocínio 40: a saída cobrada é 140.
        self.assertEqual(r["models"], {"gemini-2.5-pro": {"input": 400, "output": 140, "cache_read": 2000, "cache_creation": 0, "cost_usd": None}})
        self.assertEqual(r["model"], "gemini-2.5-pro")
        self.assertEqual(s.text(), "Pronto: rodei o comando.")
        self.assertIn("→ run_shell_command echo oi", shown)
        self.assertIn("Vou rodar.", shown)

    def test_resultado_com_erro(self):
        s, _ = read("gemini", None, [{"type": "tool_use", "tool_name": "x", "tool_id": "t9", "parameters": {}},
                                     {"type": "tool_result", "tool_id": "t9", "status": "error", "error": {"type": "X", "message": "sem permissão"}}])
        self.assertTrue(next(e for e in s.events if e["kind"] == "tool_result" and e["id"] == "t9")["error"])


class OpenCode(unittest.TestCase):
    def test_tokens_e_custo_somados_por_passo(self):
        s, shown = read("opencode", "fake/gpt-fake")
        r = s.summary()
        self.assertEqual(r["usage"], {"input": 400, "output": 100, "cache_read": 2000, "cache_creation": 0})
        self.assertAlmostEqual(r["cost_usd"], 0.00175)
        self.assertEqual(r["turns"], 2)
        self.assertEqual(s.text(), "Pronto: rodei o comando.")
        self.assertIn("→ bash echo oi", shown)

    def test_erro_da_sessao(self):
        s, shown = read("opencode", None, [{"type": "error", "sessionID": "s", "error": {"name": "APIError", "data": {"message": "chave inválida"}}}])
        self.assertEqual(s.summary()["outcome"], "error")
        self.assertIn("← erro: chave inválida", shown)


class Claude(unittest.TestCase):
    def test_continua_igual(self):
        s = observe.stream_for("claude-code")
        self.assertIsInstance(s, observe.ClaudeStream)
        s.feed(json.dumps({"type": "result", "subtype": "success", "num_turns": 3, "total_cost_usd": 0.5, "result": "ok",
                           "usage": {"input_tokens": 10, "output_tokens": 5}}))
        self.assertEqual((s.text(), s.summary()["cost_usd"]), ("ok", 0.5))


class Contexto(unittest.TestCase):
    """O contexto da sessão (o último pedido ao modelo, com o cache), para o mecanismo compactar do orquestrador."""

    def test_claude_conta_o_ultimo_pedido_da_sessao_principal(self):
        s = observe.stream_for("claude-code")
        for usage, parent in (({"input_tokens": 5, "cache_read_input_tokens": 1000}, None),
                              ({"input_tokens": 9, "cache_read_input_tokens": 50_000, "cache_creation_input_tokens": 300}, None),
                              ({"input_tokens": 1, "cache_read_input_tokens": 99_999}, "toolu_1")):  # a subtarefa fica de fora
            s.feed(json.dumps({"type": "assistant", "parent_tool_use_id": parent, "message": {"usage": usage, "content": []}}))
        self.assertEqual(s.summary()["contexto"], 50_309)

    def test_opencode_conta_o_ultimo_passo(self):
        s, _ = read("opencode", "fake/gpt-fake")
        self.assertGreater(s.summary()["contexto"], 0)
        self.assertIsNone(observe.stream_for("codex").summary()["contexto"])


class BoundTest(unittest.TestCase):
    def test_bound_envia_de_outra_thread(self):
        """O leitor do sandbox chama o report numa thread própria: o observador do passo tem de ir junto."""
        import threading
        got: list[dict] = []
        observe.use_observer(got.append)
        try:
            send = observe.bound()
            t = threading.Thread(target=lambda: (observe.report({"perdido": True}), send({"cost_usd": 0.5})))
            t.start()
            t.join()
        finally:
            observe.use_observer(None)
        self.assertEqual(got, [{"cost_usd": 0.5}])


if __name__ == "__main__":
    unittest.main()


class TokenDoJob(unittest.TestCase):
    def test_token_do_portao_nao_fica_no_registro(self):
        # DW3, 07/11: o agente chamou /oraculo/<token> à mão e o token foi para job_events e agent_runs.
        from vvbuilder_worker import gateway, util
        token = gateway.issue(999_001)
        try:
            self.assertNotIn(token, observe.clip({"cmd": f"curl http://vvbuilder-worker:8399/oraculo/{token}/ghidra"}))
            linhas = []
            log = util.TaskLog(linhas.extend)
            log(f"→ Bash curl .../visao/{token}")
            log.close()
            self.assertTrue(linhas and all(token not in l and "vvb-***" in l for l in linhas))
        finally:
            gateway.revoke(999_001)
        nome = "-".join(["vvb", "sbx", "operador", "12"])  # o nome de contêiner fica como está
        self.assertEqual(observe.sem_token(nome), nome)
