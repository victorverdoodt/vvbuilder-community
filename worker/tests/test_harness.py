"""O harness dos agentes: a nova tentativa em erro passageiro do provedor (agents.run_agent) e os gates no prompt do
Coder e do Fixer (steps.with_gates, manifest.describe), com CLIs de mentira no PATH.

    cd worker && python3 -m unittest discover tests
"""

import json
import os
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import agents, observe, steps

# Um Claude Code que cai com 529 na primeira vez e termina bem na segunda; grava o prompt de cada vez.
CLAUDE = """#!/usr/bin/env python3
import json, os, sys
calls = os.environ["CALLS"]
n = len(open(calls).read().splitlines()) if os.path.exists(calls) else 0
open(calls, "a").write(json.dumps(sys.argv[2]) + "\\n")
if n < int(os.environ.get("FAILS", "1")):
    print(os.environ.get("ERRO", "API Error: 529 Overloaded"), flush=True)
    sys.exit(int(os.environ.get("SAI", "1")))
print(json.dumps({"type": "result", "subtype": "success", "result": "feito", "num_turns": 1, "usage": {}, "total_cost_usd": 0.01}), flush=True)
"""


class ClaudeDeMentira(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.bin = os.path.join(self.dir.name, "bin")
        os.makedirs(self.bin)
        self.repo = os.path.join(self.dir.name, "repo")
        os.makedirs(self.repo)
        path = os.path.join(self.bin, "claude")
        open(path, "w").write(CLAUDE)
        os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
        self.calls = os.path.join(self.dir.name, "calls")
        self.env = {"PATH": self.bin + os.pathsep + os.environ["PATH"], "CALLS": self.calls}
        self.old = {k: os.environ.get(k) for k in (*self.env, "FAILS", "ERRO", "SAI")}
        os.environ.update(self.env)
        self.wait, agents.RETRY_WAIT_S = agents.RETRY_WAIT_S, 0
        self.runs = []
        observe.use_observer(self.runs.append)

    def tearDown(self):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        agents.RETRY_WAIT_S = self.wait
        observe.use_observer(None)
        self.dir.cleanup()



class NovaTentativa(ClaudeDeMentira):
    def prompts(self):
        return [json.loads(l) for l in open(self.calls).read().splitlines()]

    def test_529_roda_de_novo_e_diz_que_continua(self):
        code, out = agents.run_agent("claude-code", "faça", self.repo, None, lambda _: None, timeout=600)
        self.assertEqual((code, out), (0, "feito"))
        first, second = self.prompts()
        self.assertEqual(first, "faça")
        self.assertIn("erro passageiro do provedor", second)
        self.assertEqual([r.get("outcome") for r in self.runs], ["erro passageiro do provedor", "success"])

    def test_uma_tentativa_so(self):
        os.environ["FAILS"] = "5"
        code, _ = agents.run_agent("claude-code", "faça", self.repo, None, lambda _: None, timeout=600)
        self.assertEqual(code, 1)
        self.assertEqual(len(self.prompts()), 1 + agents.RETRIES)

    def test_cota_acabou_nao_repete_e_avisa_o_roteador(self):
        os.environ["ERRO"] = "429 You exceeded your current quota, please check your plan and billing details"
        with self.assertRaises(agents.ProviderRefused) as e:
            agents.run_agent("claude-code", "faça", self.repo, None, lambda _: None, timeout=600, model="claude-haiku-5-5")
        self.assertTrue(str(e.exception).startswith("provedor: claude-code (claude-haiku-5-5)"))
        self.assertEqual(len(self.prompts()), 1)

    def test_cota_com_saida_0_sem_ferramenta_e_cota(self):
        # DW3, 03/11: o OpenCode na API do DeepSeek sem saldo imprime a recusa e sai com 0; o passo caía como falha do item.
        os.environ.update(ERRO="Error: Insufficient Balance", SAI="0", FAILS="5")
        with self.assertRaisesRegex(agents.ProviderRefused, "recusou: cota esgotada"):
            agents.run_agent("claude-code", "faça", self.repo, None, lambda _: None, timeout=600, model="m")
        self.assertEqual(len(self.prompts()), 1)

    def test_erro_do_proprio_trabalho_nao_repete(self):
        os.environ["ERRO"] = "Error: o agente não conseguiu terminar"
        code, _ = agents.run_agent("claude-code", "faça", self.repo, None, lambda _: None, timeout=600)
        self.assertEqual(code, 1)
        self.assertEqual(len(self.prompts()), 1)


# Um Claude Code que grava os argumentos; com --resume de uma sessão que não existe, sai sem fazer nada (como o de verdade).
CLAUDE_SESSAO = """#!/usr/bin/env python3
import json, os, sys
open(os.environ["CALLS"], "a").write(json.dumps(sys.argv[1:]) + "\\n")
if "--resume" in sys.argv and sys.argv[sys.argv.index("--resume") + 1] != "s-coder":
    print("No conversation found with session ID", flush=True)
    sys.exit(1)
print(json.dumps({"type": "system", "subtype": "init", "session_id": "s-nova", "model": "m"}), flush=True)
print(json.dumps({"type": "result", "subtype": "success", "result": "feito", "num_turns": 2, "usage": {}, "total_cost_usd": 0.01}), flush=True)
"""


class ContinuaSessao(ClaudeDeMentira):
    def setUp(self):
        super().setUp()
        open(os.path.join(self.bin, "claude"), "w").write(CLAUDE_SESSAO)

    def args(self):
        return [json.loads(l) for l in open(self.calls).read().splitlines()]

    def test_fixer_continua_a_sessao_e_devolve_a_nova(self):
        info = {}
        code, _ = agents.run_agent("claude-code", "corrija", self.repo, None, lambda _: None, timeout=600, resume="s-coder", info=info)
        self.assertEqual(code, 0)
        (args,) = self.args()
        self.assertEqual(args[args.index("--resume") + 1], "s-coder")
        self.assertEqual(info["session"], "s-nova")
        self.assertEqual(self.runs[-1]["resumed"], "s-coder")

    def test_sessao_que_nao_abre_vira_sessao_nova(self):
        logs = []
        code, out = agents.run_agent("claude-code", "corrija", self.repo, None, logs.append, timeout=600, resume="s-outra-maquina")
        self.assertEqual((code, out), (0, "feito"))
        first, second = self.args()
        self.assertIn("--resume", first)
        self.assertNotIn("--resume", second)
        self.assertTrue(any("não abriu" in l for l in logs))


class GatesNoPrompt(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.repo = self.dir.name
        self.task = {"job": {"id": 1, "repo": "loja"}, "repo": {"name": "loja"}, "_project": {"key": "loja", "workspace": "vvpost"}}

    def tearDown(self):
        self.dir.cleanup()

    def test_padrao_node_com_o_recuo_do_marcador(self):
        json.dump({"scripts": {"test": "node --test"}}, open(os.path.join(self.repo, "package.json"), "w"))
        out = steps.with_gates("- Gates:\n  {{gates}}\n  Rode antes.", self.task, self.repo)
        self.assertNotIn("{{gates}}", out)
        self.assertIn("\n  - Contrato: `vvpost validate --workspace vvpost --lint`", out)
        self.assertIn('vvpost_cli { args: ["validate", "--lint"] }', out)
        self.assertIn("execute_flow { flowId, startApi: true }", out)
        self.assertIn("\n  - Testes do projeto: `npm test --silent`", out)
        self.assertIn("saúde em `/health`", out)
        self.assertNotIn("API_TOKEN", out)

    def test_vvbuilder_json_com_preparacao_e_postgres(self):
        json.dump({"setup": [{"command": ["dotnet", "restore"]}],
                   "test": {"command": ["dotnet", "test"], "env": {"ACME_TEST_DB": "{{postgres.npgsql}}"}},
                   "app": {"command": ["dotnet", "run"], "health": "/saude"}, "services": {"postgres": {"database": "acme"}}},
                  open(os.path.join(self.repo, "vvbuilder.json"), "w"))
        out = steps.with_gates("{{gates}}", self.task, self.repo)
        self.assertIn("- Preparação 1: `dotnet restore`", out)
        self.assertIn("- Testes do projeto: `ACME_TEST_DB={{postgres.npgsql}} dotnet test`", out)
        self.assertIn("saúde em `/saude`", out)
        self.assertIn("postgres", out.splitlines()[-1])
        # A aplicação do vvbuilder.json não é o npm start do startApi: o gate roda os cenários contra ela.
        self.assertNotIn("startApi", out)

    def test_prompt_sem_marcador_fica_igual(self):
        self.assertEqual(steps.with_gates("faça", self.task, self.repo), "faça")


if __name__ == "__main__":
    unittest.main()


class ChavesNaCapacidade(unittest.TestCase):
    def test_diz_o_nome_das_chaves_e_nunca_o_valor(self):
        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "sk-segredo"}, clear=False):
            os.environ.pop("OPENROUTER_API_KEY", None)
            cap = agents.AGENTS["opencode"].capability()
        self.assertIn("DEEPSEEK_API_KEY", cap["keys"])
        self.assertNotIn("OPENROUTER_API_KEY", cap["keys"])
        self.assertNotIn("sk-segredo", json.dumps(cap))


# Um OpenCode que só conhece deepseek-flash e deepseek-v4-pro: `opencode models` lista os dois e `opencode run` com
# outro modelo sai em seguida com "Unexpected server error", sem fazer nada (como o do worker no job #180).
OPENCODE_MODELOS = """#!/usr/bin/env python3
import json, sys
if sys.argv[1:] == ["models"]:
    print("deepseek/deepseek-flash\\ndeepseek/deepseek-v4-pro")
    sys.exit(0)
if "--version" in sys.argv:
    print("1.0.0")
    sys.exit(0)
model = sys.argv[sys.argv.index("--model") + 1]
if model not in ("deepseek/deepseek-flash", "deepseek/deepseek-v4-pro"):
    print("Error: Unexpected server error. Check server logs for details.", flush=True)
    sys.exit(1)
print(json.dumps({"type": "text", "sessionID": "s1", "part": {"text": "feito"}}), flush=True)
print(json.dumps({"type": "step_finish", "sessionID": "s1", "part": {"tokens": {"input": 1, "output": 1}, "cost": 0.0}}), flush=True)
"""


class ModeloDoOpenCode(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        bin_ = os.path.join(self.dir.name, "bin")
        os.makedirs(bin_)
        self.repo = os.path.join(self.dir.name, "repo")
        os.makedirs(self.repo)
        path = os.path.join(bin_, "opencode")
        open(path, "w").write(OPENCODE_MODELOS)
        os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
        self.env = mock.patch.dict(os.environ, {"PATH": bin_ + os.pathsep + os.environ["PATH"], "DEEPSEEK_API_KEY": "sk-x"})
        self.env.start()
        observe.use_observer(lambda _: None)

    def tearDown(self):
        self.env.stop()
        observe.use_observer(None)
        self.dir.cleanup()

    def test_capacidade_lista_os_modelos_que_o_opencode_conhece(self):
        cap = agents.AGENTS["opencode"].capability()
        self.assertEqual(cap["models"], ["deepseek/deepseek-flash", "deepseek/deepseek-v4-pro"])

    def test_modelo_que_nao_existe_avisa_o_roteador_sem_repetir(self):
        # Regressão do job #180: o Revisor com deepseek/deepseek-reasoner caía em 4 s e não tentava outro candidato.
        with self.assertRaises(agents.ProviderRefused) as e:
            agents.run_agent("opencode", "revise", self.repo, None, lambda _: None, timeout=30, model="deepseek/deepseek-reasoner")
        self.assertTrue(str(e.exception).startswith("provedor: opencode (deepseek/deepseek-reasoner) recusou o modelo: "), e.exception)
        self.assertIn("Unexpected server error", str(e.exception))

    def test_modelo_que_existe_roda(self):
        code, _ = agents.run_agent("opencode", "revise", self.repo, None, lambda _: None, timeout=30, model="deepseek/deepseek-flash")
        self.assertEqual(code, 0)


class GateQueFalhaPeloAmbiente(unittest.TestCase):
    # Regressão do job #184: o gate falhava por "EROFS" no worker e o Fixer gastava duas correções no código.
    TASK = {"job": {"id": 184, "agent": "auto"}, "iteration": 0}

    def test_falha_de_ambiente_para_o_passo_sem_chamar_o_fixer(self):
        gates = {"contract_lint": {"ok": True, "output": ""},
                 "tests": {"ok": False, "exitCode": 1, "output": "Error: EROFS: read-only file system, mkdir '/opt/pw-browsers/__dirlock'\n"
                                                                  "Failed to install browsers"}}
        with mock.patch.object(steps, "audit"), self.assertRaises(steps.InfraFailed) as e:
            steps.finish_gates(self.TASK, gates)
        self.assertTrue(str(e.exception).startswith("infraestrutura: "), e.exception)
        self.assertIn("tests: Failed to install browsers", str(e.exception))

    def test_falha_do_codigo_segue_para_o_fixer(self):
        gates = {"tests": {"ok": False, "exitCode": 1, "output": "FAIL src/total.test.ts\nexpected 10 to be 12"}}
        with mock.patch.object(steps, "audit"):
            self.assertEqual(steps.finish_gates(self.TASK, gates)["ok"], False)

    def test_imagem_com_crlf_ou_sem_binario_e_infraestrutura(self):
        # DW3, 05/11: os gates-10 do 421 caíram pela imagem do worker (CRLF e sem o pcsx-redux), e o fix_exige_diff
        # mandou replanejar um item que já passava.
        repo = tempfile.mkdtemp()
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        with open(os.path.join(repo, "run.py"), "wb") as f:
            f.write(b"#!/usr/bin/env python3\nprint(1)\n")
        for saida in ("/usr/bin/env: 'python3\r': No such file or directory",
                      "FileNotFoundError: [Errno 2] No such file or directory: '/usr/local/bin/pcsx-redux'"):
            gates = {"tests": {"ok": False, "exitCode": 1, "output": "Ran 3 tests\n" + saida + "\nFAILED (errors=1)"}}
            with mock.patch.object(steps, "audit"), mock.patch.object(steps, "workdir", return_value=repo), \
                    self.assertRaises(steps.InfraFailed, msg=saida):
                steps.finish_gates(self.TASK, gates)

    def test_crlf_que_vem_do_repositorio_segue_para_o_fixer(self):
        repo = tempfile.mkdtemp()
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        with open(os.path.join(repo, "tool.py"), "wb") as f:
            f.write(b"#!/usr/bin/env python3\r\nprint(1)\r\n")  # o agente gravou o script em CRLF
        gates = {"tests": {"ok": False, "exitCode": 1, "output": "/usr/bin/env: 'python3\r': No such file or directory"}}
        with mock.patch.object(steps, "audit"), mock.patch.object(steps, "workdir", return_value=repo):
            self.assertEqual(steps.finish_gates(self.TASK, gates)["ok"], False)
        # Arquivo do repositório que falta não é a imagem.
        gates = {"tests": {"ok": False, "output": "No such file or directory: 'tools/gerar.py'"}}
        with mock.patch.object(steps, "audit"), mock.patch.object(steps, "workdir", return_value=repo):
            self.assertEqual(steps.finish_gates(self.TASK, gates)["ok"], False)

    def test_texto_de_ambiente_num_gate_que_passou_nao_conta(self):
        gates = {"tests": {"ok": True, "output": "teste: trata EROFS ao gravar o cache"}}
        with mock.patch.object(steps, "audit"):
            self.assertEqual(steps.finish_gates(self.TASK, gates)["ok"], True)



class AuditoriaDoRevisor(unittest.TestCase):
    def test_agente_do_revisor_nao_derruba_o_passo(self):
        # Regressão do job #186: audit(..., agent=...) passava agent duas vezes ao tenant e o Revisor "não rodava".
        seen = []

        class Tenant:
            def audit(self, project, action, **data):
                seen.append((action, data))

        task = {"job": {"id": 186, "agent": "auto"}}
        with mock.patch.object(steps, "tenant", return_value=Tenant()), mock.patch.object(steps, "project_of", return_value={"key": "p"}):
            steps.audit(task, "critique.done", reviewer="opencode", verdict="mudar")
            steps.audit(task, "x", agent="opencode")
        self.assertEqual(seen[0], ("critique.done", {"jobId": 186, "agent": "auto", "reviewer": "opencode", "verdict": "mudar"}))
        self.assertEqual(seen[1][1]["agent"], "opencode")
