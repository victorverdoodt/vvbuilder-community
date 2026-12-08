"""Toda constante numérica de módulo do orquestrador está classificada no catálogo dos alvos (alvos.py):

    cd orchestrator && python3 -m unittest tests.test_alvos
"""

import ast
import os
import unittest

from app import alvos

APP = os.path.join(os.path.dirname(__file__), "..", "app")


def _numerico(v) -> bool:
    if isinstance(v, ast.UnaryOp):
        return _numerico(v.operand)
    if isinstance(v, ast.Constant):
        return isinstance(v.value, (int, float)) and not isinstance(v.value, bool)
    if isinstance(v, ast.Dict):
        return any(_numerico(x) for x in v.values)
    if isinstance(v, (ast.Tuple, ast.List)):
        return any(_numerico(x) for x in v.elts)
    return False


def constantes() -> set[str]:
    out = set()
    for dp, _, fs in os.walk(APP):
        for f in fs:
            if not f.endswith(".py"):
                continue
            p = os.path.join(dp, f)
            with open(p, encoding="utf-8") as fh:
                corpo = ast.parse(fh.read()).body
            for n in corpo:
                if not isinstance(n, (ast.Assign, ast.AnnAssign)):
                    continue
                alvo = n.targets[0] if isinstance(n, ast.Assign) else n.target
                nome = f"{os.path.relpath(p, APP).replace(os.sep, '/')}:{getattr(alvo, 'id', '')}"
                if isinstance(alvo, ast.Name) and alvo.id.isupper() and n.value is not None and (
                        _numerico(n.value) or nome in alvos.SEM_NUMERO):
                    out.add(nome)
    return out


class Catalogo(unittest.TestCase):
    def test_toda_constante_classificada_e_nenhuma_sobrando(self):
        cat, achadas = set(alvos.catalogo()), constantes()
        self.assertEqual(sorted(achadas - cat), [], "constante nova: classifique em alvos.py")
        self.assertEqual(sorted(cat - achadas), [], "constante que saiu do código: tire de alvos.py")

    def test_estimador_e_decisao_dizem_a_medida_e_so_decisao_e_cara(self):
        for k, a in alvos.catalogo().items():
            self.assertIn(a.grupo, alvos.GRUPOS)
            if a.grupo in ("estimador", "decisao"):
                self.assertTrue(a.medida, k)
            if a.caro:
                self.assertEqual(a.grupo, "decisao", k)

    def test_o_bandit_cuida_de_poucas(self):
        r = alvos.resumo()
        self.assertLessEqual(r["por_grupo"]["decisao"], 30)
        self.assertEqual(sum(r["por_grupo"].values()), r["total"])


if __name__ == "__main__":
    unittest.main()
