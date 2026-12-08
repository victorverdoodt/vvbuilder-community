"""Os fatos do projeto (esteira nova fatos_projeto; DW3, 06/11: o 427 voltou ao fix pela batalha que trava o Item, que o
mapa e a nota 198 já davam como caída, e 0x8009EA74 foi consultado no oráculo em 3 passos do 425). Sem banco, a leitura
da seção "## Fatos" do caderno e a chave; com VVBUILDER_TEST_DB, o registro que se alimenta do caderno, o selo que não
volta sozinho, o bloco no prompt de todos os passos e a API:

    cd orchestrator && python3 -m unittest tests.test_fatos
"""

import os
import unittest
from unittest import mock

from app import graph  # noqa: I001 - o graph primeiro: ele importa os grafo_*
from app import fatos

DB = os.environ.get("VVBUILDER_TEST_DB")

CADERNO = """# Item 65

Tentei a flag 0x800A32BE no menu.

## Fatos
- MEDIDO (oráculo, f_WFIGHTMN_800A7DB0): o inventário fica em 0x80048564, 1 byte por item
- NÃO MEDIDO: o byte +6 da técnica é a precisão
- CAIU: o jogo tem uma batalha que trava o Item (nenhuma flag encontrada no Ghidra)
- uma linha sem selo não vale

## Próximo passo
- MEDIDO (x): fora da seção não vale
"""

I65 = {"id": "65", "titulo": "Item bloqueado no duelo", "criterio": "No duelo, o comando Item fica sem efeito nas duas telas: a lista de itens vazia."}
I63 = {"id": "63", "titulo": "Dano pela fórmula do jogo", "criterio": "O dano do duelo segue a fórmula do jogo, lido de 0x800A31A4."}


class Caderno(unittest.TestCase):
    def test_so_a_secao_fatos_e_com_selo(self):
        fs = fatos.do_caderno(CADERNO)
        self.assertEqual([(f["medido"], f["caiu"]) for f in fs], [(True, False), (False, False), (False, True)])
        self.assertEqual(fs[0]["fonte"], "oráculo, f_WFIGHTMN_800A7DB0")
        self.assertEqual(fs[0]["texto"], "o inventário fica em 0x80048564, 1 byte por item")
        self.assertEqual(fs[2]["texto"], "o jogo tem uma batalha que trava o Item")
        self.assertEqual(fs[2]["motivo"], "nenhuma flag encontrada no Ghidra")

    def test_sem_secao_nada(self):
        self.assertEqual(fatos.do_caderno("- MEDIDO (x): solto no texto"), [])

    def test_a_chave_ignora_caixa_e_pontuacao(self):
        self.assertEqual(fatos.chave("O inventário fica em 0x80048564."), fatos.chave("o  inventário fica em 0x80048564"))
        self.assertNotEqual(fatos.chave("o inventário fica em 0x80048564"), fatos.chave("o inventário fica em 0x80048565"))


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class NoBanco(unittest.TestCase):
    def setUp(self):
        from tests.test_ficha import NoBanco as Base
        Base.setUp(self)  # o banco limpo, com o projeto do teste da ficha
        fatos.init()
        self.db.q("UPDATE projetos SET itens = %s, esteira_nova = '[\"fatos_projeto\"]' WHERE id = %s", self.db.j([I65, I63]), self.pid)
        self.job = self.db.one("INSERT INTO jobs (title, issue, repo, agent, status, ticket) VALUES ('t', 'i', 'd/r', 'opencode', 'running', %s) "
                               "RETURNING id", self.db.j({"kind": "projeto", "projeto": self.pid, "item": "65"}))["id"]
        sem = mock.patch.object(fatos.embedding, "embed", return_value=None)  # só as palavras: o teste não baixa o modelo
        sem.start()
        self.addCleanup(sem.stop)

    def test_o_caderno_alimenta_o_registro(self):
        self.assertEqual(fatos.do_artefato(self.job, "caderno", CADERNO), 3)
        self.assertEqual(fatos.do_artefato(self.job, "evidence", CADERNO), 0)
        self.assertEqual(fatos.do_artefato(self.job, "caderno", CADERNO), 3)  # a mesma rodada de novo não duplica
        self.assertEqual(len(fatos.listar(self.pid)), 3)

    def test_sem_a_flag_nada_entra(self):
        self.db.q("UPDATE projetos SET esteira_nova = '[]' WHERE id = %s", self.pid)
        self.assertEqual(fatos.do_artefato(self.job, "caderno", CADERNO), 0)

    def test_o_que_caiu_so_volta_medido(self):
        fatos.gravar(self.pid, "65", {"texto": "a flag 0x800A32BE trava o Item", "caiu": True, "motivo": "lida só no estado 0"}, "api")
        r = fatos.gravar(self.pid, "65", {"texto": "a flag 0x800A32BE trava o Item"}, "caderno")
        self.assertTrue(r["caiu"])
        r = fatos.gravar(self.pid, "65", {"texto": "a flag 0x800A32BE trava o Item", "medido": True, "fonte": "RAM"}, "caderno")
        self.assertEqual((r["caiu"], r["medido"]), (False, True))

    def test_o_bloco_leva_o_do_item_e_o_parecido_do_projeto(self):
        fatos.do_artefato(self.job, "caderno", CADERNO)
        fatos.gravar(self.pid, "63", {"texto": "o dano do duelo é 60*48/11 pela fórmula em 0x8009EA74", "medido": True, "fonte": "oráculo"}, "caderno")
        fatos.gravar(self.pid, None, {"texto": "test_modo_jogavel é sensível à carga do PC: não mexer no teste", "medido": True, "fonte": "gates 425"}, "api")
        fatos.gravar(self.pid, "40", {"texto": "a música do menu é a faixa 3 do CD", "medido": True, "fonte": "oráculo"}, "caderno")
        texto, n = fatos.bloco(self.pid, I63)
        self.assertIn("## Fatos do projeto", texto)
        self.assertIn("- MEDIDO (oráculo): o dano do duelo é 60*48/11", texto)  # o do próprio item
        self.assertIn("test_modo_jogavel", texto)  # o do projeto inteiro
        self.assertNotIn("faixa 3", texto)  # o que não tem a ver com o item fica de fora
        self.assertLessEqual(len(texto), fatos.BLOCO_MAX)
        self.assertGreaterEqual(n, 2)

    def test_o_caido_aparece_como_caido(self):
        fatos.do_artefato(self.job, "caderno", CADERNO)
        texto, _ = fatos.bloco(self.pid, I65)
        self.assertIn("- CAIU: o jogo tem uma batalha que trava o Item (nenhuma flag encontrada no Ghidra)", texto)
        self.assertLess(texto.index("- MEDIDO (oráculo"), texto.index("- CAIU: o jogo"))

    def test_o_prompt_de_todo_passo(self):
        fatos.do_artefato(self.job, "caderno", CADERNO)
        ticket = {"kind": "projeto", "projeto": self.pid, "item": "65"}
        prompt = f"Corrija.\n\n{graph.JOB_MARKER}\nO job."
        with mock.patch("app.regua.item_do_job", return_value=I65), mock.patch.object(graph.db, "event") as ev:
            out = fatos.com_fatos({"id": self.job}, ticket, "fix-2", {"prompt": prompt})
        self.assertLess(out["prompt"].index("## Fatos do projeto"), out["prompt"].index(graph.JOB_MARKER))
        self.assertIn("fato(s) do projeto no prompt", ev.call_args.args[2])

    def test_a_api(self):
        from fastapi import HTTPException
        with self.assertRaises(HTTPException):
            fatos.novo(self.pid, fatos.Fato(texto="x", medido=True))  # medido sem fonte
        with self.assertRaises(HTTPException):
            fatos.novo(self.pid, fatos.Fato(texto="x", medido=True, caiu=True, fonte="f"))
        r = fatos.novo(self.pid, fatos.Fato(texto="o pin do volk é aa76c86", medido=True, fonte="PR #86", by="gerente"))
        self.assertTrue(r["ok"])
        self.assertEqual(fatos.listar(self.pid, item="65")[0]["autor"], "gerente")  # sem item vale para todos os itens


if __name__ == "__main__":
    unittest.main()
