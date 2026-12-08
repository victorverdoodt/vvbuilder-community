"""A referência das variáveis de ambiente do VVBuilder, em Markdown, gerada dos registros (orchestrator/app/config.py e
worker/vvbuilder_worker/config.py), na página vvpost/docs/variaveis.md: `python scripts/variaveis.py > vvpost/docs/variaveis.md`.
O test_config.py do orquestrador confere que a página está em dia."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent


def carregar(caminho: Path, nome: str):
    spec = importlib.util.spec_from_file_location(nome, caminho)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[nome] = mod
    spec.loader.exec_module(mod)
    return mod


def tabela(titulo: str, variaveis) -> str:
    linhas = [f"### {titulo}", "", "| Variável | Padrão | O que faz |", "|---|---|---|"]
    linhas += [f"| `{v.nome}` | {f'`{v.padrao}`' if v.padrao else '—'} | {v.descricao} |" for v in variaveis]
    return "\n".join(linhas)


def main() -> None:
    orq = carregar(RAIZ / "orchestrator" / "app" / "config.py", "config_orquestrador")
    wor = carregar(RAIZ / "worker" / "vvbuilder_worker" / "config.py", "config_worker")
    total = len(orq.NOMES | wor.NOMES)
    print(f"## Variáveis de ambiente\n\nGerado por `scripts/variaveis.py` dos registros `config.py`: {total} variáveis de operação. "
          "Tempos, tetos e repetições são constantes no código.\n")
    print(tabela("Orquestrador", orq.VARIAVEIS))
    print()
    print(tabela("Worker", wor.VARIAVEIS))


if __name__ == "__main__":
    main()
