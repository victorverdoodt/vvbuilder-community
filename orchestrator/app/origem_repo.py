"""De onde o job veio na máquina da pessoa: o repositório aberto no VVPost quando ela criou o job ou a conversa.

POST /api/jobs e POST /api/conversas aceitam `origem: {caminho, remoto, projeto}` (opcional). Fica no ticket do job
(ticket.origem; a conversa que vira job a leva junto) e volta em GET /api/jobs/{id} e nas listas como `origem`. O plugin
vvpost-vvbuilder a usa em "Trazer a branch" e "Revisar no painel Git": o VVPost abre o Git dessa pasta, e não o
workspace aberto na hora, para a branch do job cair sempre no repositório dele.

O POST /api/jobs já tinha `origem` como texto ("central", quem abriu: central.py); o texto continua valendo para isso, e
o objeto é este. Só strings, nos tamanhos de LIMITES, e um caminho com cara de absoluto; o resto é descartado.
"""

from __future__ import annotations

import re
from typing import Any

LIMITES = {"caminho": 1000, "remoto": 500, "projeto": 200}
# /home/x, ~/x, C:\x, C:/x, \\servidor\x
ABSOLUTO = re.compile(r"^(/|~[/\\]|[A-Za-z]:[\\/]|\\\\)")


def limpar(valor: Any) -> dict | None:
    """A origem do pedido só com o que vale; None quando nada vale (ou não é um objeto)."""
    if not isinstance(valor, dict):
        return None
    out = {}
    for chave, teto in LIMITES.items():
        v = valor.get(chave)
        if not isinstance(v, str) or not v.strip() or len(v) > teto or "\x00" in v:
            continue
        v = v.strip()
        if chave == "caminho" and not ABSOLUTO.match(v):
            continue
        out[chave] = v
    return out or None


def do_ticket(ticket: Any) -> dict | None:
    """A origem gravada no ticket do job (o objeto; o texto "central" mora na coluna jobs.origem)."""
    o = (ticket or {}).get("origem") if isinstance(ticket, dict) else None
    return o if isinstance(o, dict) else None
