"""A passagem entre etapas (passagem.py): o que o agente anota, os comandos que funcionaram, o bloco do Fixer e a medida:

    cd worker && python3 -m unittest discover tests
"""

import json
import unittest

from vvbuilder_worker import passagem


def uso(i, nome, entrada, t):
    return {"kind": "tool_use", "id": i, "name": nome, "input": json.dumps(entrada), "t": t}


def res(i, erro=False):
    return {"kind": "tool_result", "id": i, "error": erro, "output": ""}


class Passagem(unittest.TestCase):
    def test_extrai_a_ultima_secao(self):
        saida = "feito.\n\n## Passagem\n- Arquivos: src/a.c (corrige o ponteiro)\n- Becos: o -O2 quebra o teste"
        self.assertTrue(passagem.extrair(saida).startswith("- Arquivos: src/a.c"))
        self.assertEqual(passagem.extrair("sem seção"), "")
        self.assertEqual(passagem.extrair(f"eco\n{passagem.MARCA}\nx"), "")

    def test_comandos_que_funcionaram(self):
        ev = [uso("1", "Bash", {"command": "make -j4"}, 1), res("1"),
              uso("2", "Bash", {"command": "pytest tests/test_m1.py"}, 2), res("2", erro=True),
              uso("3", "Bash", {"command": "python3 -m pytest tests/test_m1.py -q"}, 3), res("3"),
              uso("4", "Bash", {"command": "make -j4"}, 4), res("4"),
              uso("5", "Bash", {"command": "cat src/a.c"}, 5), res("5")]
        self.assertEqual(passagem.comandos_ok(ev), ["make -j4", "python3 -m pytest tests/test_m1.py -q"])

    def test_bloco_do_fixer_leva_o_diff_e_o_do_revisor_nao(self):
        nota = passagem.montar("Coder", "- Arquivos: a.c", " a.c | 2 +-", ["make"])
        fixer = passagem.bloco(nota, "diff --git a/a.c b/a.c", "abc123def4567")
        self.assertIn(passagem.MARCA, fixer)
        self.assertIn("```diff", fixer)
        self.assertIn("`make`", fixer)
        self.assertNotIn("```diff", passagem.bloco(nota))
        self.assertEqual(passagem.bloco(""), "")
        self.assertEqual(passagem.montar("Coder", "", "", []), "")

    def test_mede_o_tempo_ate_a_primeira_edicao_e_as_leituras(self):
        ev = [uso("1", "Read", {"file_path": "a.c"}, 102), uso("2", "Bash", {"command": "grep -rn foo src"}, 105),
              uso("3", "Grep", {"pattern": "x"}, 110), uso("4", "Edit", {"file_path": "a.c"}, 130),
              uso("5", "Read", {"file_path": "b.c"}, 140)]
        m = passagem.medir(ev, 100.0)
        self.assertEqual((m["ate_primeira_edicao_s"], m["leituras"], m["chamadas"]), (30.0, 4, 5))
        self.assertIsNone(passagem.medir([uso("1", "Read", {}, 1)], 0.0)["ate_primeira_edicao_s"])


if __name__ == "__main__":
    unittest.main()


class PassagemLiteral(unittest.TestCase):
    """O mecanismo passagem_literal (orchestrator passagem_literal.py): o Fixer em sessão nova recebe as trocas literais."""

    def test_bloco_literal(self):
        b = passagem.literal("[fix-1] agente: li\n```\nx\n```")
        self.assertIn(passagem.MARCA_LITERAL, b)
        self.assertEqual(b.count("```\n"), 2)  # a cerca do bloco não fecha no meio
        self.assertEqual(passagem.literal("  "), "")

    def test_so_entra_no_fixer_que_nao_continua_a_sessao(self):
        from tests.test_rodada import Rodada
        r = Rodada("test_rodada_sem_mudanca_continua_vazia")
        r.setUp()
        try:
            prompts = []

            def agente(agent, prompt, *a, **kw):
                prompts.append(prompt)
                return 0, "feito"
            r.passo(agente, {**r.task, "passagem_literal": "[code] agente: mudei a.c"})
            r.passo(agente, {**r.task, "passagem_literal": "[code] agente: mudei a.c", "resume": "s1"})
        finally:
            r.doCleanups()
        self.assertIn(passagem.MARCA_LITERAL, prompts[0])
        self.assertNotIn(passagem.MARCA_LITERAL, prompts[1])
