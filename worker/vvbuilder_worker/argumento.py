"""O prompt grande vai num arquivo, não no argumento da CLI.

O Linux limita cada argumento a 128 KB (MAX_ARG_STRLEN): o fix-11 do 423 do DW3 (05/11) falhou com "[Errno 7] Argument
list too long: 'opencode'", com o critério, as notas e o mapa no prompt. Acima de MAX_BYTES, o prompt vai para
ARQUIVO na raiz do repositório (fora do git, por .git/info/exclude, e a CLI lê sem pedir permissão de pasta de fora), e o
argumento é só o pedido de ler esse arquivo inteiro antes de começar. Vale para todas as CLIs (claude -p, codex exec,
gemini -p, opencode run).
"""

from __future__ import annotations

import os
from typing import Callable

ARQUIVO = ".vvbuilder-prompt.md"
# O limite do Linux é por argumento (MAX_ARG_STRLEN, 128 KiB); a folga cobre o resto da linha de comando. Com 64 KB, o
# prompt de ~100 K caracteres do Fixer do DW3 ia para o arquivo e o agente o relia em 5 páginas no começo de cada fix
# (levantamento de 07/11: 5 leituras a mais por execução, cada uma um turno com o contexto inteiro).
MAX_BYTES = 120 * 1024


def _excluir(repo_dir: str) -> None:
    exclude = os.path.join(repo_dir, ".git", "info", "exclude")
    if not os.path.isdir(os.path.dirname(exclude)):
        return
    try:
        with open(exclude, encoding="utf-8", errors="replace") as f:
            if any(l.strip() == f"/{ARQUIVO}" for l in f):
                return
    except OSError:
        pass
    with open(exclude, "a", encoding="utf-8") as f:
        f.write(f"\n/{ARQUIVO}\n")


def preparar(prompt: str, repo_dir: str, log: Callable[[str], None]) -> str:
    """O que vai no argumento da CLI: o prompt, ou, quando grande, o pedido de ler o arquivo com ele."""
    path = os.path.join(repo_dir, ARQUIVO)
    tamanho = len(prompt.encode("utf-8"))
    if tamanho <= MAX_BYTES:
        try:
            os.remove(path)  # o de uma execução anterior, que não vale para esta
        except OSError:
            pass
        return prompt
    _excluir(repo_dir)
    with open(path, "w", encoding="utf-8") as f:
        f.write(prompt)
    log(f"[worker] o prompt tem {tamanho // 1024} KB, acima do limite de um argumento: vai em {ARQUIVO}")
    return (f"A tarefa completa está no arquivo {ARQUIVO}, na raiz do repositório ({tamanho // 1024} KB). Leia o arquivo "
            "inteiro antes de começar, em partes se a ferramenta de leitura limitar o tamanho, e siga-o como se fosse esta "
            f"mensagem. Não edite nem apague {ARQUIVO}.")
