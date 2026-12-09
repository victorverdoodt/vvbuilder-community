"""Os kits da imagem do worker: ferramental de uma operação específica (PS1, vídeo...) que o motor não conhece.

Um kit é como um plugin do VVPost: uma pasta com um manifesto. A imagem com kits parte da imagem do worker e acrescenta,
para cada um, as camadas dele e o manifesto em PASTA/<id>/kit.json:

    {"id": "ps1", "nome": "Kit de PS1", "versao": "1.0.0", "descricao": "...",
     "ferramentas": {"pcsx-redux": "como usar, em uma linha"},
     "notas": {"rea": "o que o agente do MCP rea precisa saber com este kit na máquina"}}

O MCP kit (kit_mcp.py) oferece as ferramentas de todos os kits que estão no PATH, e a nota de um MCP do catálogo
(mcps.py) ganha o texto que um kit põe para ele. A imagem publicada do community não traz kit nenhum.
"""

from __future__ import annotations

import json
import os
import re

PASTA = "/opt/vvbuilder-kits"
_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
_NOME_FERRAMENTA = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")


def _texto(v, limite: int) -> str:
    return v.strip()[:limite] if isinstance(v, str) else ""


def _ler(caminho: str) -> dict | None:
    try:
        with open(caminho, encoding="utf-8") as f:
            bruto = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(bruto, dict) or not _ID.match(str(bruto.get("id", ""))):
        return None
    ferramentas = bruto.get("ferramentas") if isinstance(bruto.get("ferramentas"), dict) else {}
    notas = bruto.get("notas") if isinstance(bruto.get("notas"), dict) else {}
    return {
        "id": bruto["id"],
        "nome": _texto(bruto.get("nome"), 80) or bruto["id"],
        "versao": _texto(bruto.get("versao"), 40),
        "descricao": _texto(bruto.get("descricao"), 400),
        "ferramentas": {n: _texto(u, 400) for n, u in ferramentas.items()
                        if isinstance(n, str) and _NOME_FERRAMENTA.match(n) and _texto(u, 400)},
        "notas": {m: _texto(t, 6000) for m, t in notas.items() if isinstance(m, str) and _texto(t, 6000)},
    }


def carregar(pasta: str | None = None) -> list[dict]:
    """Os manifestos válidos, em ordem de id. Pasta que falta ou manifesto quebrado só ficam de fora."""
    pasta = pasta or PASTA
    try:
        nomes = sorted(os.listdir(pasta))
    except OSError:
        return []
    kits = []
    for nome in nomes:
        kit = _ler(os.path.join(pasta, nome, "kit.json"))
        if kit and kit["id"] == nome:
            kits.append(kit)
    return kits


def ferramentas(pasta: str | None = None) -> dict[str, str]:
    """Nome e uso de cada ferramenta dos kits (o primeiro kit em ordem de id vence um nome repetido)."""
    out: dict[str, str] = {}
    for kit in carregar(pasta):
        for nome, uso in kit["ferramentas"].items():
            out.setdefault(nome, uso)
    return out


def nota(mcp: str, pasta: str | None = None) -> str:
    """O texto que os kits põem na nota do MCP `mcp`, um por kit, separados por espaço."""
    return " ".join(kit["notas"][mcp] for kit in carregar(pasta) if mcp in kit["notas"])
