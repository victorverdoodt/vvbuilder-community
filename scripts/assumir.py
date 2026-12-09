#!/usr/bin/env python3
"""Assumir um job do VVBuilder no terminal e devolver à esteira: o script mora em orchestrator/app/terminal/assumir.py
(o orquestrador o serve em GET /api/assumir.py). Veja `python3 scripts/assumir.py --help`."""

import os
import runpy
import sys

if __name__ == "__main__":
    caminho = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "orchestrator", "app", "terminal", "assumir.py")
    sys.exit(runpy.run_path(caminho)["main"]())
