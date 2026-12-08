"""Todo módulo irmão que um arquivo do worker usa como `modulo.coisa` está importado nele. O job 467 do DW3 caiu no
passo code com NameError: o main.py usava agente_remoto.ligado sem o import."""

import ast
import importlib
import pathlib
import unittest

PACOTE = pathlib.Path(__file__).resolve().parents[1] / "vvbuilder_worker"


class ModulosImportados(unittest.TestCase):
    def test_irmao_usado_esta_no_modulo(self):
        irmaos = {p.stem for p in PACOTE.glob("*.py")}
        faltando = []
        for arq in sorted(PACOTE.glob("*.py")):
            arvore = ast.parse(arq.read_text(encoding="utf-8"))
            usados = {n.value.id for n in ast.walk(arvore) if isinstance(n, ast.Attribute)
                      and isinstance(n.value, ast.Name) and n.value.id in irmaos}
            if not usados:
                continue
            mod = importlib.import_module(f"vvbuilder_worker.{arq.stem}")
            locais = {a.arg for n in ast.walk(arvore) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
                      for a in n.args.args + n.args.kwonlyargs}
            locais |= {n.id for n in ast.walk(arvore) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
            locais |= {(a.asname or a.name).split(".")[0] for n in ast.walk(arvore) if isinstance(n, (ast.Import, ast.ImportFrom))
                       for a in n.names}
            faltando += [f"{arq.name}: {u}" for u in sorted(usados) if not hasattr(mod, u) and u not in locais]
        self.assertEqual(faltando, [])


if __name__ == "__main__":
    unittest.main()
