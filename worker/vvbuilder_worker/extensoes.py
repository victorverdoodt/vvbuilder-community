"""Os passos que uma extensão acrescenta ao worker, sem que o motor a importe (o par de app/extensoes.py no orquestrador).
A do VVCloud (ext_vvcloud.py) é a única de dentro; carregar() a importa quando ela está na imagem, e ela se registra
em passos: o nome do passo e a função (task, log) -> resultado."""

from __future__ import annotations

import importlib
from typing import Any, Callable

DE_DENTRO = ("vvbuilder_worker.ext_vvcloud",)

passos: dict[str, Callable[[dict, Callable[[str], None]], Any]] = {}
carregadas: list[str] = []
_tentou = False


def carregar() -> dict[str, Callable[[dict, Callable[[str], None]], Any]]:
    """Importa as extensões de dentro uma vez e devolve os passos registrados."""
    global _tentou
    if not _tentou:
        _tentou = True
        for nome in DE_DENTRO:
            try:
                importlib.import_module(nome)
            except ModuleNotFoundError as e:
                if e.name != nome:
                    raise
            else:
                carregadas.append(nome.rsplit(".", 1)[-1])
    return passos
