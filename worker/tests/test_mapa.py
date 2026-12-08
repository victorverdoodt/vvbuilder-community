"""O mapa do repositório para o Planner (mapa.py):

    cd worker && python3 -m unittest discover tests
"""

import os
import subprocess
import tempfile
import unittest

from vvbuilder_worker import mapa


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
    "src/frete/prazo.ts": "import x from 'y'\nexport function prazo() {}\nexport const FERIADOS = []\nfunction interno() {}\n",
    "src/app.js": "const app = express()\napp.get('/prazo', h)\nrouter.post(\"/pedidos\", h)\n",
    "api/main.py": "@app.get('/saude')\ndef saude():\n    pass\nclass Pedido:\n    def metodo(self): pass\n",
    "src/Acme.Api/Features/Tarefas/Tarefas.cs": 'public static class TarefasEndpoints {\n  public static void MapTarefas(this IEndpointRouteBuilder app) {\n    g.MapGet("", Listar);\n    g.MapPost("/{id:guid}/concluir", Concluir);\n  }\n}\n',
    "src/frete/prazo.test.ts": "export function naoEntra() {}\n",
    "src/Infra/Migrations/2026_Inicial.cs": "public class Inicial {}\n",
    "node_modules/x/index.js": "export function nada() {}\n",
    "README.md": "# leia",
}


class Mapa(unittest.TestCase):
    def test_simbolos_e_rotas_sem_testes_nem_gerados(self):
        text = mapa.build(repo(FILES))
        self.assertIn("src/frete/prazo.ts: prazo, FERIADOS, interno", text)
        self.assertIn("src/app.js: GET /prazo, POST /pedidos", text)
        self.assertIn("api/main.py: GET /saude, saude, Pedido", text)
        self.assertNotIn("metodo", text)  # só o primeiro nível
        self.assertIn("Tarefas.cs: GET /, POST /{id:guid}/concluir, TarefasEndpoints, MapTarefas", text)
        for fora in ("prazo.test.ts", "Migrations", "node_modules", "README"):
            self.assertNotIn(fora, text)

    def test_mapa_grande_encolhe_ate_caber(self):
        many = {f"src/m{i // 20}/f{i}.ts": "".join(f"export function simbolo{j}() {{}}\n" for j in range(15)) for i in range(400)}
        text = mapa.build(repo(many), limit=600)
        self.assertLessEqual(len(text), 600 + 40)
        self.assertIn("src/m0/: f0.ts", text)
        self.assertIn("pasta(s) fora do mapa", text)

    def test_marcador(self):
        root = repo(FILES)
        self.assertIn("```\napi/main.py", mapa.with_map("antes\n\n{{mapa}}\n\n## Este job", root))
        self.assertEqual(mapa.with_map("antes\n\n{{mapa}}\n\n## Este job", repo({"README.md": "x"})), "antes\n## Este job")
        self.assertEqual(mapa.with_map("sem marcador", root), "sem marcador")


if __name__ == "__main__":
    unittest.main()
