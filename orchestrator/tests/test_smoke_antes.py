"""O smoke do item no backlog (esteira nova smoke_antes): a forma é conferida na leitura do backlog; o resto, no worker.
Sem banco:

    cd orchestrator && python3 -m unittest tests.test_smoke_antes
"""

import json
import unittest
from unittest import mock

from app import esteira_nova, projetos


def backlog(**extra):
    return json.dumps({"itens": [{"id": "62", "titulo": "t", "descricao": "d", "criterio": "c", **extra}]})


class Backlog(unittest.TestCase):
    def test_o_item_traz_o_smoke(self):
        sm = {"command": ["python3", "-m", "unittest", "tests.test_m7_jogo.ProvaTest"], "env": {"X": "1"}}
        self.assertEqual(projetos.ler_backlog(backlog(smoke=sm), 10)[0]["smoke"], sm)

    def test_o_smoke_parado_passa_ao_worker(self):
        # DW3, 05/11: o smoke do 423 que fica sem jogada nova falha em parado_s, não no teto (worker passo_gates.SmokeParado).
        sm = {"command": ["python3", "-m", "unittest", "tests.test_m6_duelo.JogoTest"], "parado_s": 90, "progresso": "/moves"}
        self.assertEqual(projetos.ler_backlog(backlog(smoke=sm), 10)[0]["smoke"], sm)

    def test_sem_smoke_nada(self):
        self.assertNotIn("smoke", projetos.ler_backlog(backlog(), 10)[0])

    def test_campo_estranho_recusa(self):
        with self.assertRaises(projetos.BacklogInvalido):
            projetos.ler_backlog(backlog(smoke={"comando": ["x"]}), 10)

    def test_o_nome_existe(self):
        self.assertIn("smoke_antes", esteira_nova.MUDANCAS)


SM = {"command": ["python3", "-m", "unittest", "tests.test_m7_jogo.ProvaTest", "-v"], "evidencia": ["evidencias/m7-jogo.json"], "campo": "status"}
TICKET = {"kind": "projeto", "projeto": 3, "item": "62"}


class DoBacklogDeAgora(unittest.TestCase):
    """O 419 e o 420 do DW3 nasceram antes do smoke entrar no backlog: os gates leem o da principal de agora."""

    def ler(self, texto=None, erro=None, ticket=TICKET):
        repo = {"connection_id": 1, "full_name": "o/r", "default_branch": "main"}
        with mock.patch.object(projetos.db, "one", side_effect=[{"repo": "o/r"}, repo]), \
                mock.patch.object(projetos.db, "log") as log, \
                mock.patch.object(projetos, "backlog_do_repo", side_effect=erro, return_value=texto):
            return projetos.smoke_do_backlog(ticket), log

    def test_job_criado_antes_do_smoke_le_o_de_agora(self):
        self.assertEqual(self.ler(backlog(smoke=SM))[0], SM)

    def test_o_de_agora_vale_sobre_o_da_criacao(self):
        novo = {**SM, "campo": "resultado"}
        self.assertEqual(self.ler(backlog(smoke=novo), ticket={**TICKET, "smoke_item": SM})[0], novo)
        self.assertIsNone(self.ler(backlog(), ticket={**TICKET, "smoke_item": SM})[0])  # tirado do backlog: sem smoke

    def test_sem_ler_fica_o_da_criacao(self):
        sm, log = self.ler(erro=projetos.github.GitHubError("fora"), ticket={**TICKET, "smoke_item": SM})
        self.assertEqual(sm, SM)
        self.assertIn("não foi relido", log.call_args[0][1])
        self.assertEqual(self.ler(backlog(smoke={"comando": ["x"]}), ticket={**TICKET, "smoke_item": SM})[0], SM)  # inválido
        outro = json.dumps({"itens": [{"id": "28", "titulo": "t", "descricao": "d", "criterio": "c", "smoke": SM}]})
        self.assertIsNone(self.ler(outro)[0])  # o item saiu do arquivo e o ticket não tinha



class NosGates(unittest.TestCase):
    def test_os_gates_mandam_o_de_agora(self):
        from app import graph
        with mock.patch.object(graph.esteira, "aplicar_perfil", side_effect=lambda job, step, extra: ({}, extra)), \
                mock.patch.object(graph.mecanismos, "do_job", return_value={}), \
                mock.patch.object(graph.esteira_nova, "ligada", side_effect=lambda t, n: n == "smoke_antes"), \
                mock.patch.object(graph.db, "one", return_value={"itens": []}), mock.patch.object(graph, "modo_do_cache", return_value="ligado"), \
                mock.patch.object(graph, "vagas_da_principal", return_value=None), mock.patch.object(graph.trem, "gates_sem_lote", return_value=False), \
                mock.patch.object(graph.notas_gerente, "do_job", return_value=None), mock.patch.object(graph.esteira, "regras", return_value={}), \
                mock.patch.object(projetos, "smoke_do_backlog", return_value=SM) as lido:
            _, extra = graph.extra_do_passo({"id": 7, "repo": "dw3"}, {**TICKET, "smoke_item": {"command": ["velho"]}}, "gates-1", "gates", {},
                                            nova=False)
        lido.assert_called_once()
        self.assertEqual((extra["smoke_antes"], extra["smoke_item"]), (True, SM))

if __name__ == "__main__":
    unittest.main()
