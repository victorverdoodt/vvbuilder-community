"""O gate da forma do código (forma.py): teto de KB por arquivo e o mapa das áreas no AGENTS.md, declarados no
vvbuilder.json e mostrados no prompt do Coder.

    cd worker && python3 -m unittest discover tests
"""

import json
import os
import tempfile
import unittest

from vvbuilder_worker import forma, manifest

FORMA = {"tetoKb": 1, "pastas": ["src", "tests"], "extensoes": [".cs"], "ignorar": ["/Infra/Migrations/"],
         "mapa": {"arquivo": "AGENTS.md", "areas": "src/Api/Features"}}


class Forma(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.repo = self.dir.name
        self.escrever("AGENTS.md", "# Regras\n\n- Contas: `Contas.cs`, `Senha.cs`\n")
        self.escrever("src/Api/Features/Contas/Contas.cs", "class Contas {}")
        self.escrever("src/Api/Features/Contas/Senha.cs", "class Senha {}")
        self.f = forma.parse(FORMA, "vvbuilder.json")

    def tearDown(self):
        self.dir.cleanup()

    def escrever(self, rel, texto):
        caminho = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(caminho), exist_ok=True)
        open(caminho, "w").write(texto)

    def test_tudo_pequeno_e_no_mapa_passa(self):
        ok, out = forma.conferir(self.repo, self.f)
        self.assertTrue(ok, out)

    def test_arquivo_acima_do_teto_reprova_com_o_caminho(self):
        self.escrever("tests/ContasTests.cs", "x" * 1500)
        ok, out = forma.conferir(self.repo, self.f)
        self.assertFalse(ok)
        self.assertIn("tests/ContasTests.cs (1.5 KB)", out)
        self.assertIn("divida por caso de uso", out)

    def test_migrations_build_e_outras_extensoes_ficam_de_fora(self):
        for rel in ("src/Api/Infra/Migrations/2026_Inicial.cs", "src/Api/obj/Debug/Gerado.cs", "src/Api/dados.json"):
            self.escrever(rel, "x" * 5000)
        ok, out = forma.conferir(self.repo, self.f)
        self.assertTrue(ok, out)

    def test_arquivo_ou_area_nova_fora_do_mapa_reprova(self):
        self.escrever("src/Api/Features/Contas/Perfil.cs", "class Perfil {}")
        self.escrever("src/Api/Features/Stories/Stories.cs", "class Stories {}")
        ok, out = forma.conferir(self.repo, self.f)
        self.assertFalse(ok)
        self.assertIn("Fora do mapa no AGENTS.md", out)
        self.assertIn("Contas/Perfil.cs, Stories/Stories.cs", out)

    def test_sem_mapa_so_confere_o_teto(self):
        f = forma.parse({**FORMA, "mapa": None}, "vvbuilder.json")
        self.escrever("src/Api/Features/Stories/Stories.cs", "class Stories {}")
        self.assertTrue(forma.conferir(self.repo, f)[0])

    def test_formato_errado_diz_o_campo(self):
        for raw, campo in (({**FORMA, "tetoKb": "10"}, "tetoKb"), ({**FORMA, "extensoes": []}, "extensoes"),
                           ({**FORMA, "mapa": {"arquivo": "AGENTS.md"}}, "mapa")):
            with self.assertRaises(ValueError) as e:
                forma.parse(raw, "vvbuilder.json")
            self.assertIn(campo, str(e.exception))

    def test_manifest_le_a_forma_e_o_prompt_mostra_a_regra(self):
        json.dump({"app": {"command": ["dotnet", "run"]}, "test": {"command": ["dotnet", "test"]}, "forma": {**FORMA, "tetoKb": 10}},
                  open(os.path.join(self.repo, "vvbuilder.json"), "w"))
        self.assertEqual(manifest.load(self.repo).forma.teto_kb, 10)
        linhas = manifest.describe(self.repo, "vvpost", "cli.js").splitlines()
        regra = next(l for l in linhas if l.startswith("- Forma do código"))
        self.assertIn("no máximo 10 KB (fora `/Infra/Migrations/`)", regra)
        self.assertIn("linha `- <Área>: ` do `AGENTS.md`", regra)
        self.assertLess(linhas.index(regra), next(i for i, l in enumerate(linhas) if l.startswith("- Testes")))

    def test_vvbuilder_json_com_forma_invalida_nao_abre(self):
        json.dump({"app": {"command": ["x"]}, "forma": {"tetoKb": 0, "extensoes": [".cs"]}}, open(os.path.join(self.repo, "vvbuilder.json"), "w"))
        with self.assertRaises(manifest.ManifestError):
            manifest.load(self.repo)


if __name__ == "__main__":
    unittest.main()
