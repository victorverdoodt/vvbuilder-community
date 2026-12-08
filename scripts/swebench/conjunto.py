#!/usr/bin/env python3
"""Baixa o SWE-bench Verified Mini (Hugging Face) e importa no orquestrador só o que o agente pode ver: repositório,
commit base, enunciado e dificuldade (orchestrator/app/benchmark_swe.py). A resposta (patch, test_patch e os testes
FAIL_TO_PASS/PASS_TO_PASS) fica só no cache desta máquina, para o harness.

    VVBUILDER_URL=http://localhost:8090 python3 scripts/swebench/conjunto.py
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import comum  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--forcar", action="store_true", help="baixa de novo, ignorando o cache")
    a = ap.parse_args()
    todas = comum.instancias(a.forcar)
    print(f"{len(todas)} instância(s) de {comum.CONJUNTO_HF} (cache em {comum.CACHE})")
    out = comum.api("POST", "/api/benchmarks/swe/instancias", {"conjunto": comum.CONJUNTO, "instancias": [comum.publico(i) for i in todas]})
    print(f"importadas: {out['instancias']} no conjunto {out['conjunto']}, versão {out['versao']}")
    print(f"rodada: POST {comum.URL}/api/benchmarks com {{\"swe\": \"{comum.CONJUNTO}\", \"agentes\": [...], \"plano\": \"sempre\"}}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
