"""SWE-bench no benchmark (app/benchmark_swe.py): a resposta nunca entra, a instância vira um caso, e a nota do harness
volta para a combinação certa com o relatório inteiro. Sem banco:

    cd orchestrator && python3 -m unittest discover tests
"""

import unittest
from unittest import mock

from fastapi import HTTPException

from app import benchmark_swe as swe

BASE = "a" * 40
INST = {"instance_id": "django__django-11790", "repo": "django/django", "base_commit": BASE,
        "problem_statement": "AuthenticationForm's username field doesn't set maxlength.\nDetalhes...", "difficulty": "<15 min fix"}


class Conjunto(unittest.TestCase):
    def test_resposta_e_dica_nao_entram(self):
        for campo in swe.PROIBIDOS:
            with self.assertRaises(HTTPException) as e:
                swe.validar(swe.Instancia(**INST, **{campo: "x"}))
            self.assertIn(campo, e.exception.detail)
        swe.validar(swe.Instancia(**INST, created_at="2019-01-01"))  # campo neutro passa

    def test_formato(self):
        for ruim in ({"base_commit": "HEAD"}, {"repo": "../x"}, {"instance_id": "x; rm"}):
            with self.assertRaises(HTTPException):
                swe.validar(swe.Instancia(**{**INST, **ruim}))

    def test_instancia_como_caso(self):
        c = swe.como_caso({"id": INST["instance_id"], "repo": "django/django", "base_commit": BASE, "issue": "\n\n" + INST["problem_statement"],
                           "dificuldade": "<15 min fix", "conjunto": "verified-mini"})
        self.assertTrue(c["swe"])
        self.assertEqual(c["nivel"], "fácil")
        self.assertEqual(c["categoria"], "django/django")
        self.assertTrue(c["titulo"].startswith("django__django-11790: AuthenticationForm"))
        self.assertEqual(swe.seed(c), {"hash": BASE[:12], "git": "https://github.com/django/django.git", "commit": BASE})
        self.assertEqual(swe.oracle_payload(c), {"tipo": "predicao", "base": BASE})

    def test_caso_fora_do_formato_nem_consulta_o_banco(self):
        with mock.patch.object(swe, "db") as db:
            self.assertIsNone(swe.caso("detalhe-sem-token"))
            db.one.assert_not_called()


class Nota(unittest.TestCase):
    def test_resultado(self):
        self.assertEqual(swe.resultado(True, True, False), "acertou")
        self.assertEqual(swe.resultado(True, False, False), "entrega_errada")
        self.assertEqual(swe.resultado(False, True, False), "barrada")
        self.assertEqual(swe.resultado(False, False, False), "nao_corrigiu")
        self.assertEqual(swe.resultado(False, True, True), "acertou")
        self.assertEqual(swe.resultado(True, False, True), "nao_corrigiu")

    def test_nome_do_braco_seguro_para_o_harness(self):
        self.assertEqual(swe.nome_do_braco(7, "opencode", "nvidia/nemotron-3-ultra", 1), "vvb7__opencode__nvidia-nemotron-3-ultra__r1")
        self.assertEqual(swe.nome_do_braco(7, swe.PURO, "", 2), "vvb7__puro-opencode__padrao__r2")

    def test_avaliacao_volta_inteira_para_a_combinacao(self):
        rows = [{"id": 1, "caso": INST["instance_id"], "agent": "opencode", "model": "m", "rep": 1, "job_id": 10, "status": "avaliacao",
                 "oracle": {"tipo": "predicao", "patch": "diff"}, "metrics": {}},
                {"id": 2, "caso": INST["instance_id"], "agent": swe.PURO, "model": "m", "rep": 1, "job_id": None, "status": "avaliacao",
                 "oracle": {"tipo": "predicao", "patch": "diff2"}, "metrics": {"delivered": True}}]
        status = {"FAIL_TO_PASS": {"success": ["t1"], "failure": []}, "PASS_TO_PASS": {"success": ["t2", "t3"], "failure": ["t4"]}}
        body = swe.AvaliacaoInput(harness="swebench 4.1.0", avaliados=[
            swe.Avaliado(instance_id=INST["instance_id"], model_name_or_path=swe.nome_do_braco(3, "opencode", "m", 1), resolved=False,
                         tests_status=status, log="x" * 100_000),
            swe.Avaliado(instance_id=INST["instance_id"], model_name_or_path=swe.nome_do_braco(3, swe.PURO, "m", 1), resolved=True),
            swe.Avaliado(instance_id="outro__x-1", model_name_or_path="nada", resolved=True)])
        finished = []
        with mock.patch.object(swe, "db") as db:
            db.q.return_value = rows
            out = swe.aplicar_avaliacao(3, body, lambda job_id: {"delivered": True}, lambda r, o, oracle: finished.append((r["id"], o, oracle)))
        self.assertEqual(out["avaliados"], 2)
        self.assertEqual(out["fora"], ["outro__x-1/nada"])
        (id1, o1, or1), (id2, o2, _) = finished
        self.assertEqual((id1, o1, id2, o2), (1, "entrega_errada", 2, "acertou"))
        self.assertEqual(or1["patch"], "diff")  # o diff da predição continua junto da nota
        self.assertEqual((or1["pass"], or1["fail"]), (3, 1))
        self.assertEqual(len(or1["log_harness"]), 100_000)  # sem corte
        self.assertEqual(or1["tests_status"], status)


if __name__ == "__main__":
    unittest.main()
