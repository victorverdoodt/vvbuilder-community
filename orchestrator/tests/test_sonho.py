"""O sonho (sonho.py): a consolidação determinística da memória do repositório e dos fatos do projeto, em sombra. Sem
banco, as propostas; com VVBUILDER_TEST_DB, o registro em sonho_sombra e a vez de sonhar:

    cd orchestrator && python3 -m unittest tests.test_sonho
"""

import os
import unittest

from app import graph  # noqa: F401,I001 - o graph primeiro: ele importa os grafo_*
from app import sonho

DB = os.environ.get("VVBUILDER_TEST_DB")


def _m(i, kind, text, count=1, dias=1.0):
    return {"id": i, "kind": kind, "text": text, "count": count, "dias": dias, "valid_to": None}


class Mesma(unittest.TestCase):
    def test_palavras_parecidas_contam(self):
        self.assertTrue(sonho.mesma("pytest falha aqui; use python3 -m pytest", "pytest falha aqui: use python3 -m pytest no lugar"))
        self.assertFalse(sonho.mesma("o build do recomp estoura a memória", "a tela de duelo some no menu de itens"))

    def test_numeros_diferentes_nunca_se_juntam(self):
        self.assertFalse(sonho.mesma("o inventário fica em 0x80048564, 1 byte por item", "o inventário fica em 0x80048565, 1 byte por item"))
        self.assertTrue(sonho.mesma("o inventário fica em 0x80048564, 1 byte por item", "o inventário fica em 0x80048564 com 1 byte por item"))
        self.assertFalse(sonho.mesma("o build precisa da versão 10 do dotnet instalada", "o build precisa da versão 11 do dotnet instalada"))
        self.assertFalse(sonho.mesma("rode os testes com o runner v2 do projeto", "rode os testes com o runner v3 do projeto"))

    def test_estrela_sem_cadeia(self):
        a = "alpha beta gamma delta epsilon zeta"
        b = "alpha beta gamma delta epsilon theta"   # casa com a
        c = "alpha beta gamma delta iota theta"      # casa com b, não com a
        self.assertTrue(sonho.mesma(a, b) and sonho.mesma(b, c) and not sonho.mesma(a, c))
        rows = [_m(1, "revisor", a, 3), _m(2, "revisor", b, 2), _m(3, "revisor", c, 1)]
        f = [x for x in sonho.propostas_memoria(rows) if x["acao"] == "fundir"]
        self.assertEqual([(x["fica"], x["saem"]) for x in f], [(1, [2])])


class Memoria(unittest.TestCase):
    def test_funde_achados_do_revisor_e_fica_o_de_mais_jobs(self):
        rows = [_m(1, "revisor", "falta teste para o caminho de erro da rota de medições", 2),
                _m(2, "revisor", "falta teste para o caminho de erro da rota de medições nova", 5),
                _m(3, "revisor", "a migração não tem índice no campo usado no filtro", 3),
                _m(4, "convencao", "falta teste para o caminho de erro da rota de medições")]
        p = sonho.propostas_memoria(rows)
        fundir = [x for x in p if x["acao"] == "fundir"]
        self.assertEqual(len(fundir), 1)
        self.assertEqual((fundir[0]["fica"], fundir[0]["saem"], fundir[0]["count"]), (2, [1], 7))

    def test_gates_nao_se_fundem_e_os_velhos_de_uma_vez_saem(self):
        rows = [_m(1, "gate", "tests falhou: timeout no grupo recomp", 1, dias=45),
                _m(2, "gate", "tests falhou: timeout no grupo recomp lento", 1, dias=2),
                _m(3, "revisor", "nome de variável em inglês", 1, dias=60),
                _m(4, "revisor", "outro achado visto duas vezes", 2, dias=60)]
        p = sonho.propostas_memoria(rows)
        self.assertFalse([x for x in p if x["acao"] == "fundir"])
        self.assertEqual(sorted(x["id"] for x in p if x["acao"] == "encerrar"), [1, 3])

    def test_chars_antes_e_depois(self):
        rows = [_m(1, "revisor", "a" * 100), _m(2, "revisor", "b" * 50)]
        self.assertEqual(sonho.chars(rows, [{"acao": "fundir", "saem": [2]}]), (150, 100))


class Fatos(unittest.TestCase):
    def test_fica_o_medido_e_aponta_o_conflito_com_o_que_caiu(self):
        rows = [{"id": 1, "texto": "a flag 0x800A32BE trava o Item no duelo", "medido": False, "caiu": False, "fonte": ""},
                {"id": 2, "texto": "a flag 0x800A32BE trava o Item no duelo do jogo", "medido": True, "caiu": False, "fonte": "RAM"},
                {"id": 3, "texto": "a flag 0x800A32BE trava o Item no duelo", "medido": False, "caiu": True, "fonte": ""},
                {"id": 4, "texto": "a flag 0x800A32BE trava o Item no duelo de novo", "medido": True, "caiu": False, "fonte": "RAM"}]
        p = sonho.propostas_fatos(rows)
        f = [x for x in p if x["acao"] == "fundir"][0]
        self.assertEqual((f["fica"], f["saem"], f["medido"]), (2, [1, 4], True))
        # o 4 é mais novo que o caído (a remedição): não é conflito
        self.assertEqual(sorted(x["id"] for x in p if x["acao"] == "conflito"), [1, 2])

    def test_o_que_se_funde_nao_se_encerra(self):
        rows = [_m(1, "revisor", "falta teste para o erro da rota de medições", 1, dias=60),
                _m(2, "revisor", "falta teste para o erro da rota de medições nova", 1, dias=60)]
        p = sonho.propostas_memoria(rows)
        self.assertEqual([x["acao"] for x in p], ["fundir"])


class Vez(unittest.TestCase):
    def test_jobs_ou_horas(self):
        self.assertTrue(sonho.vez(sonho.JOBS_MIN, 1.0))
        self.assertTrue(sonho.vez(1, None))  # o primeiro
        self.assertTrue(sonho.vez(1, sonho.HORAS_MIN + 1))
        self.assertFalse(sonho.vez(1, 2.0))
        self.assertFalse(sonho.vez(0, 500.0))


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class NoBanco(unittest.TestCase):
    def setUp(self):
        from tests.test_ficha import NoBanco as Base
        Base.setUp(self)
        from app import fatos, memory
        memory.init()
        fatos.init()
        sonho.db.script(sonho.SCHEMA)  # sem o init: ele registra o laço no tique
        self.memory = memory

    def test_tick_sonha_em_sombra_e_nao_muda_o_registro(self):
        db = sonho.db
        for i, t in enumerate(("falta teste para o erro da rota de medições", "falta teste para o erro da rota de medições nova")):
            db.q("INSERT INTO repo_memory (repo, kind, key, text, count) VALUES ('d/r', 'revisor', %s, %s, %s)", f"k{i}", t, i + 2)
        db.q("INSERT INTO jobs (title, issue, repo, agent, status) VALUES ('t', 'i', 'd/r', 'opencode', 'delivered')")
        sonho.tick()
        r = sonho.api_sonho()["sonhos"]
        self.assertEqual(len(r), 1)
        self.assertEqual(r[0]["escopo"], "repo:d/r")
        self.assertEqual([p["acao"] for p in r[0]["propostas"]], ["fundir"])
        self.assertLess(r[0]["chars_depois"], r[0]["chars_antes"])
        self.assertEqual(db.one("SELECT count(*) AS n FROM repo_memory WHERE valid_to IS NULL")["n"], 2)
        sonho.tick()  # sem job novo: não sonha de novo
        self.assertEqual(len(sonho.api_sonho("repo:d/r")["sonhos"]), 1)


if __name__ == "__main__":
    unittest.main()
