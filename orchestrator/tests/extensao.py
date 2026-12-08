"""Quais extensões estão na árvore. O recorte do community não tem a extensão VVCloud (ext_vvcloud.py e os módulos dela):
os testes dela pulam lá com @so_vvcloud, e os que só usam um pedaço dela importam por vvcloud()."""

from __future__ import annotations

import importlib
import importlib.util
import unittest

VVCLOUD = importlib.util.find_spec("app.ext_vvcloud") is not None
so_vvcloud = unittest.skipUnless(VVCLOUD, "da extensão VVCloud, fora do community")


def vvcloud(modulo: str):
    """O módulo da extensão VVCloud (pipeline, app_play...), ou None no community."""
    return importlib.import_module(f"app.{modulo}") if VVCLOUD else None
