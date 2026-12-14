"""O passo do Revisor (steps.step_critique) com um agente de mentira: o diff vai no prompt, o que o Revisor mexe é
desfeito e a resposta vira o resultado do passo.

    cd worker && python3 -m unittest discover tests
"""

import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import mcps, steps


def sh(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True,
                          env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}).stdout


class Revisor(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.repo = self.dir.name
        sh(self.repo, "init", "-q", "-b", "main")
        with open(os.path.join(self.repo, "a.js"), "w") as f:
            f.write("um\n")
        sh(self.repo, "add", "-A")
        sh(self.repo, "commit", "-q", "-m", "base")
        self.base = sh(self.repo, "rev-parse", "HEAD").strip()
        # a mudança do implementador, ainda sem commit
        with open(os.path.join(self.repo, "a.js"), "w") as f:
            f.write("um\ndois\n")
        with open(os.path.join(self.repo, "b.js"), "w") as f:
            f.write("novo\n")
        self.task = {"key": "critique", "step": "critique", "prompt": "Revise:\n{{diff}}", "diff_max": 60000, "limits": {"max_turns": 10},
                     "reviewer": {"agent": "codex", "model": "gpt-5"}, "job": {"id": 7, "agent": "claude-code", "issue": "x"}}

    def tearDown(self):
        self.dir.cleanup()

    def run_step(self, agent):
        with mock.patch.object(steps, "workdir", return_value=self.repo), mock.patch.object(steps, "base_ref", return_value=self.base), \
                mock.patch.object(steps, "audit"), mock.patch.object(steps, "run_agent", side_effect=agent):
            return steps.step_critique(self.task, lambda _: None)

    def test_revisor_le_o_diff_e_nao_muda_nada(self):
        seen = {}

        def agent(agent_id, prompt, repo, mcp, log, timeout=0, model=None, limits=None, step=None, envelope=None, schema=None, externos=None):
            seen.update(agent=agent_id, model=model, prompt=prompt, mcp=mcp, limits=limits, step=step, schema=schema, externos=externos)
            # um Revisor desobediente: mexe no código e cria arquivo
            with open(os.path.join(repo, "a.js"), "w") as f:
                f.write("estragado\n")
            with open(os.path.join(repo, "c.js"), "w") as f:
                f.write("lixo\n")
            return 0, 'Li tudo.\n```json\n{"veredito": "mudar", "resumo": "falta teste", "achados": [{"gravidade": "bloqueante", "arquivo": "a.js", "linha": 2, "texto": "sem teste"}]}\n```'

        out = self.run_step(agent)
        self.assertEqual((seen["agent"], seen["model"], seen["mcp"]), ("codex", "gpt-5", None))
        # A resposta final vai pelo schema do Revisor (o Codex e o Claude Code o obrigam).
        self.assertEqual(seen["schema"]["required"], ["veredito", "resumo", "achados", "criterio_provado", "visual"])
        # O Revisor só lê: carrega as ferramentas do papel de leitura (ferramentas.py).
        self.assertEqual(seen["step"], "critique")
        self.assertIn("+dois", seen["prompt"])
        self.assertIn("+novo", seen["prompt"])
        self.assertEqual(seen["limits"], {"max_turns": 10})
        self.assertEqual(out["veredito"], "mudar")
        self.assertEqual(out["achados"][0]["arquivo"], "a.js")
        self.assertEqual(open(os.path.join(self.repo, "a.js")).read(), "um\ndois\n")
        self.assertTrue(os.path.exists(os.path.join(self.repo, "b.js")))
        self.assertFalse(os.path.exists(os.path.join(self.repo, "c.js")))

    def test_revisor_recebe_o_oraculo_do_projeto(self):
        # DW3: os critiques não tinham o MCP oraculo (o Revisor não podia rodar o jogo para conferir a tela).
        seen = {}

        def agent(agent_id, prompt, repo, mcp, log, **kw):
            seen.update(kw)
            return 0, '```json\n{"veredito": "aprovar", "resumo": "ok", "achados": []}\n```'
        self.task["_mcps"] = {"oraculo": {"command": "python3", "lugar": "ferramentas", "todos": True, "nota": "MCP oraculo."}}
        self.run_step(agent)
        self.assertEqual(list(seen["externos"]), ["oraculo"])

    def test_resposta_fora_do_formato_falha_o_passo(self):
        with self.assertRaises(RuntimeError):
            self.run_step(lambda *a, **k: (0, '{"veredito": "talvez", "achados": []}'))
        with self.assertRaises(RuntimeError):
            self.run_step(lambda *a, **k: (0, "não sei"))

    def test_diff_grande_e_cortado(self):
        self.task["diff_max"] = 20
        seen = {}

        def agent(agent_id, prompt, *a, **k):
            seen["prompt"] = prompt
            return 0, '{"veredito": "aprovar", "resumo": "ok", "achados": []}'

        self.assertEqual(self.run_step(agent)["veredito"], "aprovar")
        self.assertIn("diff cortado em 20 caracteres", seen["prompt"])

    def test_duas_passadas_somam_sem_repetir_e_a_verificacao_rebaixa_seguranca(self):
        self.task.update(prompt="Revise:\n{{diff}}\n{{foco}}Responda.", passadas=2, verificar_seguranca=True)
        prompts, schemas = [], []

        def agent(agent_id, prompt, repo, mcp, log, timeout=0, model=None, limits=None, step=None, envelope=None, schema=None, externos=None):
            prompts.append(prompt)
            schemas.append(schema)
            if "primeira de duas passadas" in prompt:
                return 0, json.dumps({"veredito": "mudar", "resumo": "injeção.", "achados": [
                    {"gravidade": "bloqueante", "categoria": "seguranca", "arquivo": "a.js", "linha": 2, "texto": "sql montado com a entrada", "confianca": 0.9},
                    {"gravidade": "bloqueante", "categoria": "seguranca", "arquivo": "b.js", "linha": 1, "texto": "rota sem checagem", "confianca": 0.9},
                    {"gravidade": "importante", "categoria": "defeito", "arquivo": "a.js", "linha": 9, "texto": "nulo", "confianca": 0.8}]})
            if "segunda passada" in prompt:
                return 0, json.dumps({"veredito": "aprovar", "resumo": "falta teste.", "achados": [
                    {"gravidade": "menor", "categoria": "manutencao", "arquivo": "a.js", "linha": 3, "texto": "o mesmo sql, reescrito", "confianca": 0.8},
                    {"gravidade": "menor", "categoria": "testes", "arquivo": "b.js", "linha": 20, "texto": "sem teste", "confianca": 0.8}]})
            return 0, json.dumps({"vereditos": [{"id": 1, "veredito": "rejeitado", "motivo": "a entrada é um enum validado"},
                                                {"id": 2, "veredito": "confirmado", "motivo": "a rota vizinha checa"}]})

        out = self.run_step(agent)
        self.assertEqual(len(prompts), 3)
        self.assertIn("a.js:2: sql montado", prompts[1])
        self.assertNotIn("{{foco}}", prompts[0] + prompts[1])
        self.assertEqual(schemas[2]["required"], ["vereditos"])
        # A verificação só recebe os de segurança, não o defeito.
        self.assertIn("1. [seguranca] a.js:2", prompts[2])
        self.assertNotIn("nulo", prompts[2])
        self.assertEqual(out["veredito"], "mudar")
        self.assertEqual([(f["arquivo"], f["linha"], f["gravidade"]) for f in out["achados"]],
                         [("a.js", 2, "menor"), ("b.js", 1, "bloqueante"), ("a.js", 9, "importante"), ("b.js", 20, "menor")])
        self.assertIn("enum validado", out["achados"][0]["rebaixado"])

    def test_bloqueante_verificado_pelo_modelo_barato(self):
        # A proposta do post de code review do Claude Code: todo bloqueante passa por outro modelo antes do Fixer.
        self.task.update(prompt="Revise:\n{{diff}}\n{{foco}}Responda.", verificar_bloqueantes=True,
                         verificador={"agent": "opencode", "model": "deepseek/deepseek-v4-flash"})
        chamadas = []

        def agent(agent_id, prompt, repo, mcp, log, timeout=0, model=None, limits=None, step=None, envelope=None, schema=None, externos=None):
            chamadas.append((agent_id, model, prompt))
            if schema and schema.get("required") == ["vereditos"]:
                return 0, json.dumps({"vereditos": [{"id": 1, "veredito": "rejeitado", "motivo": "o nulo é tratado em c.js:4"},
                                                    {"id": 2, "veredito": "confirmado", "motivo": "o teste não chama a função"}]})
            return 0, json.dumps({"veredito": "mudar", "resumo": "dois.", "achados": [
                {"gravidade": "bloqueante", "categoria": "defeito", "classe": "nulo", "arquivo": "a.js", "linha": 2, "texto": "nulo", "confianca": 0.9},
                {"gravidade": "bloqueante", "categoria": "testes", "arquivo": "b.js", "linha": 1, "texto": "teste fraco", "confianca": 0.9},
                {"gravidade": "importante", "categoria": "defeito", "arquivo": "a.js", "linha": 9, "texto": "limite", "confianca": 0.8}]})

        out = self.run_step(agent)
        self.assertEqual(chamadas[-1][:2], ("opencode", "deepseek/deepseek-v4-flash"))
        self.assertNotIn("limite", chamadas[-1][2])  # só os bloqueantes
        self.assertEqual([(f["gravidade"], f.get("verificado")) for f in out["achados"]],
                         [("importante", False), ("bloqueante", True), ("importante", None)])
        self.assertIn("c.js:4", out["achados"][0]["rebaixado"])
        self.assertEqual(out["achados"][0]["classe"], "nulo")

    def test_uma_passada_tira_o_foco_e_nao_verifica(self):
        self.task["prompt"] = "Revise:\n{{diff}}\n{{foco}}Responda."
        prompts = []

        def agent(agent_id, prompt, *a, **k):
            prompts.append(prompt)
            return 0, '{"veredito": "aprovar", "resumo": "ok", "achados": []}'

        self.run_step(agent)
        self.assertEqual(len(prompts), 1)
        self.assertNotIn("{{foco}}", prompts[0])
        self.assertNotIn("passada", prompts[0])


if __name__ == "__main__":
    unittest.main()


class RevisorLeve(unittest.TestCase):
    """Item pequeno: o Revisor leve lê só o diff, com as ferramentas de leitura de arquivo e poucos turnos, e sem
    continuação; se não couber, cai para a revisão inteira."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.repo = self.dir.name
        sh(self.repo, "init", "-q", "-b", "main")
        with open(os.path.join(self.repo, "a.js"), "w") as f:
            f.write("um\n")
        sh(self.repo, "add", "-A")
        sh(self.repo, "commit", "-q", "-m", "base")
        self.base = sh(self.repo, "rev-parse", "HEAD").strip()
        with open(os.path.join(self.repo, "a.js"), "w") as f:
            f.write("um\ndois\n")
        self.task = {"key": "critique", "step": "critique", "prompt": "Revise:\n{{foco}}{{diff}}", "limits": {"max_turns": 80},
                     "passadas": 2, "passadas_auto": {"linhas": 300, "arquivos": 8}, "revisor_leve": True, "revisor_leve_turnos": 12,
                     "reviewer": {"agent": "codex"}, "job": {"id": 7, "agent": "claude-code", "issue": "x"}, "mecanismos": {"ferramentas": True}}

    def tearDown(self):
        self.dir.cleanup()

    def run_step(self, agent, **task):
        with mock.patch.object(steps, "workdir", return_value=self.repo), mock.patch.object(steps, "base_ref", return_value=self.base), \
                mock.patch.object(steps, "audit"), mock.patch.object(steps, "run_agent", side_effect=agent):
            return steps.step_critique({**self.task, **task}, lambda _: None)

    def test_item_pequeno_usa_o_leve(self):
        chamadas = []

        def agent(agent_id, prompt, repo, mcp, log, **kw):
            chamadas.append({"prompt": prompt, **kw})
            return 0, '{"veredito": "aprovar", "resumo": "ok", "achados": []}'

        out = self.run_step(agent)
        self.assertEqual(out["veredito"], "aprovar")
        self.assertEqual(len(chamadas), 1)
        self.assertIn("Revisão leve", chamadas[0]["prompt"])
        self.assertEqual(chamadas[0]["limits"]["max_turns"], 12)
        self.assertFalse(chamadas[0]["continuar"])

    def test_leve_que_nao_cabe_cai_para_a_inteira(self):
        chamadas = []

        def agent(agent_id, prompt, repo, mcp, log, **kw):
            chamadas.append({"prompt": prompt, **kw})
            if len(chamadas) == 1:
                raise steps.LimitReached("limite: 13 turnos, acima do teto de 12 por execução")
            return 0, '{"veredito": "mudar", "resumo": "x", "achados": []}'

        out = self.run_step(agent)
        self.assertEqual(out["veredito"], "mudar")
        self.assertEqual(len(chamadas), 2)
        self.assertNotIn("Revisão leve", chamadas[1]["prompt"])
        self.assertEqual(chamadas[1]["limits"]["max_turns"], 80)
        self.assertNotIn("continuar", chamadas[1])

    def test_desligado_ou_diff_grande_nao_usa(self):
        def agent(agent_id, prompt, repo, mcp, log, **kw):
            self.assertNotIn("Revisão leve", prompt)
            return 0, '{"veredito": "aprovar", "resumo": "ok", "achados": []}'

        self.run_step(agent, revisor_leve=False)
        self.run_step(agent, passadas_auto={"linhas": 1, "arquivos": 8})

    def test_forcado_usa_o_leve_mesmo_no_diff_grande_e_nao_cai_para_a_inteira(self):
        # Depois de um Revisor parado por tempo (vídeo, job 530), o orquestrador pede a leve: nada de outra hora inteira.
        chamadas = []

        def agent(agent_id, prompt, repo, mcp, log, **kw):
            chamadas.append(prompt)
            return 0, '{"veredito": "aprovar", "resumo": "ok", "achados": []}'

        tarefa = {"passadas": 1, "passadas_auto": None, "leve_forcado": True, "sem_visual": True}
        self.run_step(agent, **tarefa)
        self.assertEqual(len(chamadas), 1)
        self.assertIn("Revisão leve", chamadas[0])

        def estoura(agent_id, prompt, repo, mcp, log, **kw):
            raise steps.LimitReached("limite: 13 turnos, acima do teto de 12 por execução")
        with self.assertRaises(steps.LimitReached):
            self.run_step(estoura, **tarefa)


class LeveDoTamanho(unittest.TestCase):
    """Vídeo, job 648: a revisão leve forçada pelo diff grande (3.025 linhas) parava no teto fixo de 12 turnos."""

    def test_teto_cresce_com_os_arquivos_do_diff(self):
        from vvbuilder_worker import passo_agente
        diff = "".join(f"diff --git a/f{i} b/f{i}\n+x\n" for i in range(30))
        t = passo_agente.leve_do_tamanho({"revisor_leve_turnos": 12}, diff)
        self.assertEqual(t["revisor_leve_turnos"], 30 + passo_agente.LEVE_FOLGA)
        self.assertEqual(passo_agente.leve_do_tamanho({"revisor_leve_turnos": 48}, diff)["revisor_leve_turnos"], 48)
        self.assertEqual(passo_agente.leve_do_tamanho({}, "")["revisor_leve_turnos"], 12)
