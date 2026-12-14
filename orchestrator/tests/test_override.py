"""CLI, modelo e esforço escolhidos numa frente só (override.py, plano do chat central): valem por cima da regra a partir
do próximo passo, menos no Revisor. Sem banco:

    cd orchestrator && python3 -m unittest tests.test_override
"""

import unittest
from unittest import mock

from fastapi import HTTPException

from app import db, override


class Validar(unittest.TestCase):
    def test_normaliza_e_recusa_o_invalido(self):
        self.assertEqual(override.validar("codex", "gpt-5.5", "high"), {"agent": "codex", "model": "gpt-5.5", "esforco": "high"})
        self.assertEqual(override.validar(None, None, None), {})
        for args in (("cli-x", None, None), (None, "modelo com espaço", None), (None, None, "turbo")):
            with self.assertRaises(ValueError):
                override.validar(*args)


class Aplicar(unittest.TestCase):
    ROTA = {"agent": "claude-code", "model": "opus", "conta": "time"}

    def test_sem_override_fica_a_rota(self):
        self.assertEqual(override.aplicar(self.ROTA, {}, "code"), self.ROTA)

    def test_trocar_a_cli_usa_o_padrao_dela_e_tira_a_conta(self):
        out = override.aplicar(self.ROTA, {"override": {"agent": "codex"}}, "code")
        self.assertEqual(out, {"agent": "codex", "model": None})

    def test_modelo_e_esforco_por_cima_da_mesma_cli(self):
        out = override.aplicar(self.ROTA, {"override": {"model": "sonnet", "esforco": "max"}}, "fix")
        self.assertEqual(out, {"agent": "claude-code", "model": "sonnet", "esforco": "max"})

    def test_mesma_cli_do_job_mantem_o_modelo_do_perfil(self):
        out = override.aplicar({"model": "opus"}, {"override": {"agent": "claude-code", "esforco": "low"}}, "code", "claude-code")
        self.assertEqual(out, {"agent": "claude-code", "model": "opus", "esforco": "low"})

    def test_revisor_segue_a_regra(self):
        self.assertEqual(override.aplicar(self.ROTA, {"override": {"agent": "codex"}}, "critique"), self.ROTA)


class Rota(unittest.TestCase):
    def test_grava_no_ticket_e_registra_o_evento(self):
        with mock.patch.object(db, "one", return_value={"?column?": 1}), mock.patch.object(db, "q") as q, \
                mock.patch.object(db, "event") as ev:
            out = override.escolher_modelo(7, override.OverrideInput(agent="codex", esforco="high"))
        self.assertEqual(out, {"id": 7, "override": {"agent": "codex", "esforco": "high"}})
        self.assertIn("|| jsonb_build_object('override'", q.call_args.args[0])
        self.assertIn("codex", ev.call_args.args[2])

    def test_tudo_vazio_volta_para_a_regra(self):
        with mock.patch.object(db, "one", return_value={"?column?": 1}), mock.patch.object(db, "q") as q, mock.patch.object(db, "event"):
            out = override.escolher_modelo(7, override.OverrideInput())
        self.assertIsNone(out["override"])
        self.assertIn("ticket - 'override'", q.call_args.args[0])

    def test_invalido_e_400_e_job_que_nao_existe_e_404(self):
        with self.assertRaises(HTTPException) as e:
            override.escolher_modelo(7, override.OverrideInput(esforco="turbo"))
        self.assertEqual(e.exception.status_code, 400)
        with mock.patch.object(db, "one", return_value=None), self.assertRaises(HTTPException) as e:
            override.escolher_modelo(7, override.OverrideInput(agent="codex"))
        self.assertEqual(e.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()
