"""As vagas da faixa conversa seguem o painel: quantos turnos de conversa esta máquina responde juntos.

A regra é conversas_em_paralelo (PUT /api/settings do orquestrador), que chega em cada heartbeat; o orquestrador também
não entrega mais turnos de conversa que isso somando as máquinas. Subir o número abre vagas novas na hora; baixar deixa
as de sobra paradas (a que está num turno termina). Antes do primeiro heartbeat valem as vagas do WORKER_LANES
(conversa*3 no padrão). Só a faixa chamada conversa segue o painel; um WORKER_LANES sem ela fica como está.
"""

from __future__ import annotations

import threading
from typing import Callable

FAIXA = "conversa"
# O mesmo teto do painel (orquestrador api_cliente.CONVERSAS_TETO).
TETO = 20

_lock = threading.Lock()
_estado: dict = {"limite": None, "abertas": 0, "abrir": None}


def abrir_faixa(faixa: str, vagas: int, abrir: Callable[[int], None]) -> None:
    """Abre as vagas 0..vagas-1 da faixa; a faixa conversa guarda como abrir mais quando o painel pedir."""
    if faixa == FAIXA:
        with _lock:
            _estado["abertas"], _estado["abrir"] = vagas, abrir
    for k in range(vagas):
        abrir(k)


def definir(limite: object, log: Callable[[str], None] | None = None) -> list[int]:
    """O número do painel (do heartbeat). Abre as vagas que faltam e devolve os índices abertos agora."""
    try:
        n = max(1, min(TETO, int(limite)))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return []
    with _lock:
        _estado["limite"] = n
        abrir = _estado["abrir"]
        if abrir is None or n <= _estado["abertas"]:
            return []
        novas = list(range(_estado["abertas"], n))
        _estado["abertas"] = n
    for k in novas:
        abrir(k)
    if log:
        log(f"conversas em paralelo: {n} (vagas novas na faixa {FAIXA}: {len(novas)})")
    return novas


def sobra(faixa: str, vaga: int) -> bool:
    """A vaga está além do número do painel: fica parada até ele subir."""
    limite = _estado["limite"]
    return faixa == FAIXA and limite is not None and vaga >= limite


def limite() -> int | None:
    return _estado["limite"]
