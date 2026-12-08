"""Os cortes de leitura do levantamento de 07/11 (1.817 execuções do agente em 7 dias):

- o prompt de ~100 mil caracteres do Fixer ia para .vvbuilder-prompt.md e o agente o relia em 5 páginas a cada fix:
  agora cabe no argumento (argumento.MAX_BYTES, abaixo dos 128 KiB do Linux);
- o Fixer que continua a sessão recebia o prompt inteiro de novo: com fix_delta, só as regras e o que é novo, e o
  inteiro volta se a sessão não abrir;
- o Fixer navegava o tests.log com grep e sed (5 a 7 leituras) atrás das linhas que falharam: o gate manda o índice.

    cd worker && python3 -m unittest tests.test_cortes_leitura
"""

import os
import signal
import subprocess
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import steps  # noqa: I001 - o steps primeiro: ele importa os passo_*
from vvbuilder_worker import agents, argumento, passo_codigo, passo_gates


class PromptNoArgumento(unittest.TestCase):
    def test_prompt_de_100_mil_caracteres_vai_no_argumento(self):
        prompt = "Corrija o item 28. " + "critério, notas e mapa do DW3 " * 3300  # ~100 KB, com acento
        self.assertGreater(len(prompt.encode()), 64 * 1024)
        with tempfile.TemporaryDirectory() as repo:
            self.assertEqual(argumento.preparar(prompt, repo, lambda _: None), prompt)
            self.assertFalse(os.path.exists(os.path.join(repo, argumento.ARQUIVO)))
        self.assertEqual(subprocess.run(["true", prompt]).returncode, 0)  # o execve aceita


class IndiceDoLog(unittest.TestCase):
    LOG = "\n".join(["== grupo unit"] + [f"test_ok_{i} ... ok" for i in range(400)]
                    + ["FAIL: test_m6_duelo (tests.test_m6_duelo.Duelo)", "Traceback (most recent call last):",
                       "AssertionError: 3 != 4", "== grupo recomp saiu com 1", "Ran 401 tests in 12.3s", "FAILED (failures=1)",
                       "== grupo lento saiu com 0", "0 failed"]
                    + [f"linha {i}" for i in range(800)])

    def test_o_gate_longo_manda_as_linhas_da_falha_com_o_numero(self):
        with tempfile.TemporaryDirectory() as repo:
            g = steps.saida_gate(repo, "tests", self.LOG)
        self.assertEqual(g["log"], ".vvbuilder/gates/tests.log")
        self.assertIn("402: FAIL: test_m6_duelo (tests.test_m6_duelo.Duelo)", g["indice"])
        self.assertIn("404: AssertionError: 3 != 4", g["indice"])
        self.assertIn("405: == grupo recomp saiu com 1", g["indice"])
        self.assertFalse(any("saiu com 0" in l or "0 failed" in l or "... ok" in l for l in g["indice"]))

    def test_repetidas_contam_uma_vez_e_o_teto_guarda_comeco_e_fim(self):
        log = "\n".join(["FAIL: test_x"] * 5 + [f"FAIL: test_m{i}_duelo" for i in range(60)] + ["FAILED (failures=61)"])
        ind = passo_gates.indice_log(log)
        self.assertEqual(sum(1 for l in ind if l.endswith("FAIL: test_x")), 1)
        self.assertIn("6: FAIL: test_m0_duelo", ind)  # test_m6 e test_m7 são falhas distintas: não se juntam pela forma
        self.assertIn("7: FAIL: test_m1_duelo", ind)
        self.assertEqual(len(ind), passo_gates.INDICE_MAX)
        self.assertTrue(ind[-1].endswith("FAILED (failures=61)"))  # o resumo do fim chega ao Fixer

    def test_forma_junta_o_que_nao_e_falha(self):
        ind = passo_gates.indice_log("\n".join(f"  timeout esperando a porta {9000 + i}" for i in range(5)))
        self.assertEqual(len(ind), 1)

    def test_grupo_que_falhou_leva_o_indice_e_a_cauda(self):
        out = "\n".join([f"test_ok_{i} ... ok" for i in range(300)]
                        + ["AssertionError: a evidência versionada (available) e a coleta (nao_alcancado) divergiram"]
                        + [f"linha {i}" for i in range(300)] + ["FAILED (failures=9)"])
        f = passo_gates.falha_do_grupo(out)
        self.assertTrue(any("nao_alcancado" in l for l in f["indice"]))
        self.assertTrue(f["cauda"].endswith("FAILED (failures=9)"))
        self.assertLessEqual(len(f["cauda"]), passo_gates.CAUDA_GRUPO)

    def test_saida_curta_sem_indice(self):
        with tempfile.TemporaryDirectory() as repo:
            self.assertNotIn("indice", steps.saida_gate(repo, "tests", "FAIL: x"))


PROMPT_FIX = ("Você é o Fixer do VVBuilder. Não mude os gates.\n\nTermine com o resumo.\n\n## Este job\n\nIssue: Duelo\n\n"
              + "mapa e critério " * 6000 + "\n\nFalhas dos gates:\nFAIL velho\n")


class FixDelta(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.repo = self.dir.name
        subprocess.run(["git", "init", "-q", self.repo], check=True)

    def tearDown(self):
        self.dir.cleanup()

    def test_so_as_regras_e_o_novo(self):
        task = {"failures": "### tests\nFAIL: test_m6_duelo", "step": "fix", "job": {"id": 1}}
        d = passo_codigo.delta_da_retomada(task, self.repo, PROMPT_FIX)
        self.assertTrue(d.startswith("Você é o Fixer do VVBuilder. Não mude os gates."))
        self.assertIn("FAIL: test_m6_duelo", d)
        self.assertNotIn("mapa e critério", d)
        self.assertNotIn("FAIL velho", d)
        self.assertNotIn("{{", d)
        self.assertLess(len(d), 3000)

    def test_prompt_sem_a_forma_do_fix_vai_inteiro(self):
        self.assertIsNone(passo_codigo.delta_da_retomada({"failures": "x"}, self.repo, "outro prompt"))

    def test_sessao_que_nao_abre_recebe_o_inteiro_sem_repetir(self):
        r = iter([(1, "", "erro", mock.Mock(session=None, tool_calls=0, turns=0, cost=0)),
                  (0, "feito", "", mock.Mock(session="s2", tool_calls=3, turns=3, cost=0.1))])
        with mock.patch.object(agents, "_attempt", side_effect=lambda *a, **kw: next(r)) as m:
            out = agents.run_agent("opencode", "só o novo", "/r", None, lambda _: None, resume="s1", completo="o inteiro")
        self.assertEqual(out, (0, "feito"))
        self.assertEqual(m.call_args_list[0].args[1], "só o novo")
        self.assertEqual(m.call_args_list[0].args[8], "s1")
        self.assertEqual(m.call_args_list[1].args[1], "o inteiro")
        self.assertIsNone(m.call_args_list[1].args[8])

    def test_cota_no_outro_modelo_recebe_o_inteiro(self):
        chamadas = []

        def executar(agent_id, prompt, *a, **kw):
            chamadas.append((prompt, kw.get("resume"), kw.get("completo")))
            if len(chamadas) == 1:
                raise agents.ProviderRefused("cota esgotada")
            return 0, "ok"
        with mock.patch.object(agents, "_executar", side_effect=executar), mock.patch.object(agents, "reserva", return_value="outro"):
            agents.run_agent("opencode", "só o novo", "/r", None, lambda _: None, model="m", resume="s1", completo="o inteiro")
        self.assertTrue(chamadas[1][0].startswith("o inteiro"))
        self.assertIsNone(chamadas[1][1])
        self.assertIsNone(chamadas[1][2])


if __name__ == "__main__":
    unittest.main()
