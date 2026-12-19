from unittest import TestCase
from unittest.mock import patch
from app import esteira_visual as visual, esteira


class Checks(TestCase):
    def test_validate(self):
        for cfg in ({"security": {"controls": []}}, {"security": {"controls": ["x"]}},
                    {"environment": {"mode": "healthcheck", "privileged": True}}):
            with self.assertRaises(esteira.Invalido):
                visual.validar(cfg, {})

    def test_checks(self):
        checks = {"security": {"controls": ["baseline"]}, "environment": {"mode": "healthcheck"}}
        for step in ("gates", "deliver"):
            with patch.object(esteira, "regras", return_value={"visual": checks}):
                self.assertEqual(visual.configurar({"repo": "r"}, step, step, {})[1]["required_checks"], checks)
        with patch.object(esteira, "regras", return_value={}):
            self.assertEqual(visual.configurar({"repo": "r"}, "gates", "gates", {})[1], {})
            extra = {"conversa": True, "security": True, "environment": True}
            self.assertEqual(visual.configurar({"repo": "r"}, "gates", "gates", extra)[1]["required_checks"], checks)

    def test_specialist(self):
        cfg = {"fix": {"aprovar": True}, "security_fix": {"instrucoes": "review"}}
        visual.validar(cfg, {})
        with patch.object(esteira, "regras", return_value={"visual": cfg}):
            _, extra = visual.configurar({"repo": "r"}, "fix-1", "fix", {"security_fix": True, "resume": "old"})
            self.assertNotIn("resume", extra)
            self.assertEqual(extra["visual_etapa"], {"aprovar": True, "instrucoes": "review"})
