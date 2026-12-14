"""A cobertura da issue para o Planner (cobertura.py) e a prontidão do vvpost doctor antes dos cenários (passo_gates):

    cd worker && python3 -m unittest discover tests
"""

import os
import subprocess
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import steps  # noqa: I001 - o steps carrega o passo_gates
from vvbuilder_worker import cobertura, passo_gates


def repo(files: dict[str, str]) -> str:
    root = tempfile.mkdtemp()
    for path, text in files.items():
        full = os.path.join(root, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as f:
            f.write(text)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    return root


FILES = {
    "src/Features/Pacientes/Paciente.cs": 'public static class PacientesEndpoints {\n  static void Map() { g.MapGet("/pacientes/{id}/medicoes", Listar).ExigePaciente(); }\n}\n',
    "app/plan_step.py": "def plan_step(job):\n    return 'sempre'\n",
}

ISSUE = """Na rota /pacientes/{id}/medicoes, o `ExigePaciente` precisa aceitar a equipe.
Também quero o campo `glicemiaJejum` e a função calcular_meta_semanal no arquivo src/Features/Pacientes/Metas.cs.
O plan_step continua igual. Rode `dotnet test` depois."""


class Nomes(unittest.TestCase):
    def test_tira_da_issue_so_o_que_tem_cara_de_codigo(self):
        nomes = cobertura.nomes_da_issue(ISSUE)
        self.assertEqual(nomes, ["ExigePaciente", "glicemiaJejum", "src/Features/Pacientes/Metas.cs", "/pacientes/{id}/medicoes",
                                 "calcular_meta_semanal", "plan_step"])
        # Comando entre crases e palavra comum ficam de fora.
        self.assertNotIn("dotnet test", nomes)
        self.assertNotIn("campo", nomes)

    def test_teto_de_nomes(self):
        issue = " ".join(f"`nome_{i}`" for i in range(100))
        self.assertEqual(len(cobertura.nomes_da_issue(issue)), cobertura.MAX_NOMES)


class Cobertura(unittest.TestCase):
    def test_so_o_que_o_repositorio_nao_tem(self):
        root = repo(FILES)
        nomes = cobertura.nomes_da_issue(ISSUE)
        self.assertEqual(cobertura.descobertos(root, nomes), ["glicemiaJejum", "src/Features/Pacientes/Metas.cs", "calcular_meta_semanal"])

    def test_caminho_versionado_conta_mesmo_sem_aparecer_no_conteudo(self):
        root = repo(FILES)
        self.assertEqual(cobertura.descobertos(root, ["src/Features/Pacientes/Paciente.cs", "Pacientes/Paciente.cs"]), [])

    def test_prompt_ganha_a_secao_so_quando_falta_algo_e_com_o_mecanismo(self):
        root = repo(FILES)
        logs: list[str] = []
        prompt = cobertura.com_cobertura("PLANO", root, ISSUE, True, logs.append)
        self.assertTrue(prompt.startswith("PLANO"))
        self.assertIn("## Cobertura da issue", prompt)
        self.assertIn("`glicemiaJejum`", prompt)
        self.assertIn("Decisão: <pergunta>", prompt)
        self.assertIn("3 de 6 nomes aparecem", logs[0])
        self.assertEqual(cobertura.com_cobertura("PLANO", root, ISSUE, False), "PLANO")
        self.assertEqual(cobertura.com_cobertura("PLANO", root, "Corrigir o `plan_step`.", True), "PLANO")

    def test_sem_git_nao_inventa(self):
        self.assertEqual(cobertura.descobertos(tempfile.mkdtemp(), ["glicemiaJejum"]), [])


class Prontidao(unittest.TestCase):
    def test_bloqueio_vai_antes_da_saida_dos_cenarios(self):
        saida = "Workspace vvpost: 1 conectores\n\n✗ local\n  ✗ o segredo {{ACME_SENHA}} não tem valor em \"local\"; usado por acme"
        with mock.patch.object(steps, "run", return_value=(2, saida)) as run:
            texto = passo_gates.prontidao("/r", "vvpost", "local", 8080, "/s.json", lambda _: None)
        self.assertEqual(run.call_args.args[0][2:4], ["doctor", "--workspace"])
        self.assertTrue(texto.startswith("Prontidão do ambiente antes dos cenários"))
        self.assertIn("ACME_SENHA", texto)

    def test_conector_do_proprio_vvbuilder_nao_bloqueia(self):
        # Segundo aceite da central: o doctor sondou o conector do VVBuilder (a máquina da pessoa) e o Fixer leu um bloqueio.
        so_dele = ("Workspace vvpost: 2 conectores\n\n✗ vvbuilder\n    ✓ http://127.0.0.1:4010 2 ms\n    ✗ http://127.0.0.1:8096\n"
                   "  ✗ http://127.0.0.1:8096 não responde: conexão recusada (usado por vvbuilder)\n      suba a API local antes de rodar os cenários")
        logs: list[str] = []
        with mock.patch.object(steps, "run", return_value=(2, so_dele + "\n\nBlocked: scenarios in these environments would fail because of the environment, not the code.")) as run:
            self.assertEqual(passo_gates.prontidao("/r", "vvpost", "vvbuilder", 8080, "/s.json", logs.append), "")
        # O log do passo também não cita o conector do VVBuilder nem diz "Blocked" por ele (terceiro aceite).
        self.assertEqual(run.call_args.kwargs["on_line"]("qualquer"), [])
        self.assertFalse(any("8096" in l or "Blocked" in l for l in logs))
        self.assertIn("✓ vvbuilder", logs)
        com_outro = so_dele + "\n  ✗ o segredo {{ACME_SENHA}} não tem valor em \"vvbuilder\"; usado por acme"
        with mock.patch.object(steps, "run", return_value=(2, com_outro)):
            texto = passo_gates.prontidao("/r", "vvpost", "vvbuilder", 8080, "/s.json", lambda _: None)
        self.assertIn("ACME_SENHA", texto)
        self.assertNotIn("8096", texto)
        self.assertIn("4010", texto)

    def test_pronto_ou_cli_antigo_nao_muda_nada(self):
        for code, saida in [(0, "Workspace vvpost: 1 conectores\nPronto para rodar."), (2, "vvpost: comando desconhecido: doctor")]:
            with mock.patch.object(steps, "run", return_value=(code, saida)):
                self.assertEqual(passo_gates.prontidao("/r", "vvpost", "local", 8080, "/s.json", lambda _: None), "")
        with mock.patch.object(steps, "run", side_effect=OSError("sem node")):
            self.assertEqual(passo_gates.prontidao("/r", "vvpost", "local", 8080, "/s.json", lambda _: None), "")


if __name__ == "__main__":
    unittest.main()
