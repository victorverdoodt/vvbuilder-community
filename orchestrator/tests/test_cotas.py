"""A cota do provedor que acabou (cotas.py): o provedor sai do erro do worker e do modelo. Sem banco.

    cd orchestrator && python3 -m unittest discover tests
"""

import unittest
from unittest import mock

from app import cotas, projetos


class DoErro(unittest.TestCase):
    def test_opencode_go(self):
        erro = "code: provedor: opencode (opencode-go/deepseek-v4) recusou: cota esgotada (Go usage limit exceeded)"
        self.assertEqual(cotas.do_erro(erro), ("opencode-go", "opencode-go/deepseek-v4", "Go usage limit exceeded"))

    def test_cli_sem_modelo_e_outros_erros(self):
        self.assertEqual(cotas.do_erro("provedor: codex recusou: cota esgotada (insufficient_quota)")[0], "codex")
        self.assertIsNone(cotas.do_erro("provedor: codex recusou: a cota acabou ou a chave foi recusada"))
        self.assertIsNone(cotas.do_erro(None))

    def test_registra_so_a_cota(self):
        with mock.patch.object(cotas.db, "one", return_value={"provedor": "opencode-go"}) as one, mock.patch.object(cotas.db, "log"):
            cotas.do_passo(358, "gates falharam")
            one.assert_not_called()
            cotas.do_passo(358, "provedor: opencode (opencode-go/deepseek-v4) recusou: cota esgotada (Go usage limit exceeded)")
        # O provedor não disse quando volta (sem leitura em limites): volta None, em None (agora).
        self.assertEqual(one.call_args.args[1:], ("opencode-go", "opencode-go/deepseek-v4", "Go usage limit exceeded", 358, None, None))

    def test_teste_da_chave_registra_e_libera(self):
        # O worker testou a OPENCODE_API_KEY: cota do Go esgotada sem um passo bater nela; depois, de volta.
        chaves = {"OPENCODE_API_KEY": {"ok": False, "cota": True, "erro": "cota esgotada (429: Go usage limit exceeded)",
                                       "em": "2026-11-03T10:10:00Z"}, "DEEPSEEK_API_KEY": {"ok": False, "erro": "inválida (401)", "em": "x"}}
        with mock.patch.object(cotas.db, "one", return_value=None) as one, mock.patch.object(cotas.db, "q") as q, \
                mock.patch.object(cotas.db, "log") as log:
            cotas.dos_testes(chaves)
            self.assertEqual(one.call_count, 1)  # só a cota: a chave inválida é do agent_keys
            self.assertEqual(one.call_args.args[1], "opencode-go")
            self.assertEqual(one.call_args.args[-1], "2026-11-03T10:10:00Z")
            log.assert_not_called()  # o mesmo teste de novo (nada mudou no banco) não loga
            cotas.dos_testes({"OPENCODE_API_KEY": {"ok": True, "em": "2026-11-03T10:40:00Z"}})
        self.assertIn("DELETE FROM cotas", q.call_args.args[0])

    def test_saldo_voltou_libera_a_cota(self):
        # DW3, 05/11: a DeepSeek recarregada e o fix-4 do 423 ainda em esperar_cota; o painel diz que o saldo voltou.
        from fastapi import HTTPException

        from app import api_jobs
        with mock.patch.object(cotas.db, "q", return_value=[{"provedor": "deepseek"}]) as q, mock.patch.object(cotas.db, "log") as log:
            self.assertEqual(api_jobs.liberar_cota("deepseek", api_jobs.Quem(by="Victor")), {"ok": True})
        self.assertEqual(q.call_args.args[1:], ("deepseek",))
        self.assertIn("liberada por Victor", log.call_args.args[1])
        with mock.patch.object(cotas.db, "q", return_value=[]), self.assertRaises(HTTPException) as e:
            api_jobs.liberar_cota("deepseek")
        self.assertEqual(e.exception.status_code, 404)

    def test_no_projeto_conta_como_maquina(self):
        self.assertTrue(projetos.POR_TEMPO.search("code: provedor: opencode (x) recusou: cota esgotada (Go usage limit exceeded)"))


if __name__ == "__main__":
    unittest.main()
