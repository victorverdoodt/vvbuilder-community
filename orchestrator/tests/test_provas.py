"""A memória entre itens (esteira nova memoria_itens; DW3, 04/11: o item 35 já comparava as telas das duas instâncias, e o
62 não reaproveitou). Sem banco, a prova montada do job e o texto; com VVBUILDER_TEST_DB, o índice que se completa com os
itens já feitos, o item 62 achando a prova do 35, e o prompt do Planner com ela.

    cd orchestrator && python3 -m unittest tests.test_provas
"""

import os
import unittest
from unittest import mock

from app import graph  # noqa: I001 - o graph primeiro: ele importa os grafo_*
from app import provas

DB = os.environ.get("VVBUILDER_TEST_DB")
R35 = {"evidence": {"files": ["src/rede/sessao.c", "tools/m5_telas.py", "evidencias/m5.json", "tests/test_m5.py", "README.md"]},
       "auditoria": {"summary": "frase 1 → evidencias/m5.json:tela_a, tela_b → tools/m5_telas.py:30 (captura de cada instância)"},
       "critique": {"summary": "A prova compara as telas das duas instâncias."}, "delivery": {"pr_url": "https://github.com/d/r/pull/35"}}
I35 = {"id": "35", "titulo": "Duas instâncias na mesma tela de batalha", "status": "feito",
       "criterio": "As duas instâncias mostram a mesma tela de batalha, capturada em cada uma."}
I40 = {"id": "40", "titulo": "Música do menu", "status": "feito", "criterio": "O menu toca a faixa 3 do CD."}
I62 = {"id": "62", "titulo": "Jogada de cartas em rede", "status": "pendente",
       "criterio": "As duas instâncias terminam a rodada de cartas com o mesmo resultado na tela de cada uma."}


class Montar(unittest.TestCase):
    def test_a_prova_do_job(self):
        p = provas.montar(I35, {"id": 135, "title": "t", "result": R35})
        self.assertEqual(p["arquivos"], ["tools/m5_telas.py", "evidencias/m5.json", "tests/test_m5.py"])
        self.assertIn("Auditoria: frase 1", p["como"])
        self.assertIn("Revisor: A prova compara as telas", p["como"])
        self.assertEqual(p["pr"], "https://github.com/d/r/pull/35")

    def test_sem_auditoria_nem_revisor_fica_o_coder(self):
        p = provas.montar(I40, {"id": 140, "title": "t", "result": {"code": {"summary": "toca a faixa"}}})
        self.assertEqual((p["arquivos"], p["como"]), ([], "Coder: toca a faixa"))


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class NoBanco(unittest.TestCase):
    def setUp(self):
        from tests.test_ficha import NoBanco as Base
        Base.setUp(self)  # o banco limpo, com os jobs e o projeto do teste da ficha
        db = self.db
        provas.init()
        j35 = db.one("INSERT INTO jobs (title, issue, repo, agent, status, result) VALUES ('t35', 'i', 'd/r', 'opencode', 'done', %s) "
                     "RETURNING id", db.j(R35))["id"]
        j40 = db.one("INSERT INTO jobs (title, issue, repo, agent, status, result) VALUES ('t40', 'i', 'd/r', 'opencode', 'done', %s) "
                     "RETURNING id", db.j({"critique": {"summary": "A faixa 3 toca."}}))["id"]
        self.itens = [{**I35, "job_id": j35}, {**I40, "job_id": j40}, I62]
        db.q("UPDATE projetos SET itens = %s, esteira_nova = '[\"memoria_itens\"]' WHERE id = %s", db.j(self.itens), self.pid)
        sem = mock.patch.object(provas.embedding, "embed", return_value=None)  # só as palavras: o teste não baixa o modelo
        sem.start()
        self.addCleanup(sem.stop)

    def test_o_62_acha_a_prova_do_35(self):
        texto, itens = provas.bloco(self.pid, I62)
        self.assertEqual(itens, ["35"])  # o índice se completou com os itens já feitos; a música não é parecida
        self.assertIn("tools/m5_telas.py", texto)
        self.assertIn("compara as telas das duas instâncias", texto)
        self.assertEqual(len(provas.listar(self.pid)), 2)

    def test_o_item_que_entra_grava_a_prova(self):
        self.db.q("DELETE FROM provas")
        p = self.db.one("SELECT * FROM projetos WHERE id = %s", self.pid)
        self.projetos.documentar(p, self.itens[0])
        self.assertEqual([r["item"] for r in self.db.q("SELECT item FROM provas")], ["35"])

    def test_o_prompt_do_planner(self):
        ticket = {"kind": "projeto", "projeto": self.pid, "item": "62"}
        with mock.patch("app.regua.item_do_job", return_value=I62), mock.patch.object(graph.db, "event") as ev:
            out = graph.com_provas({"id": 1}, ticket, "plan", {"prompt": "Planeje."})
        self.assertTrue(out["prompt"].startswith("Planeje."))
        self.assertIn("## Como o projeto já provou critérios parecidos", out["prompt"])
        self.assertIn("itens 35", ev.call_args.args[2])


if __name__ == "__main__":
    unittest.main()
