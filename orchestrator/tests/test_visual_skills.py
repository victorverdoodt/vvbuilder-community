import unittest

from app import esteira_visual as visual, esteira


class Skills(unittest.TestCase):
    def test_aplica_apenas_copias_vinculadas_em_ordem(self):
        skill = {"file": "docs/skills/review.md", "text": "Revisar testes", "version": "a" * 64}
        cfg = {"skills": [skill], "instrucoes": "Etapa A"}
        visual.validar({"plan": cfg}, {})
        extra = {"visual_etapa": cfg, "sistema": {"modo": "anexar", "texto": "Base"}}
        visual.preparar(extra)
        self.assertTrue(extra["sistema"]["texto"].startswith("Base\n\nEtapa A"))
        self.assertIn("Revisar testes", extra["sistema"]["texto"])
        outra = {}
        visual.preparar(outra)
        self.assertEqual(outra, {})

    def test_valida_antes_de_salvar(self):
        skill = {"file": "docs/skills/check.md", "text": "Testar", "version": "c" * 64}
        for invalid in [[skill, skill], [{**skill, "file": "docs/skills/../test.md"}],
                        [{**skill, "text": "x" * 8001}], [{**skill, "version": ""}], [skill] * 5]:
            with self.assertRaises(esteira.Invalido):
                visual.validar({"code": {"skills": invalid}}, {})
