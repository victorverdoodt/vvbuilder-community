"""Esteira nova nota_viva: a nota do gerente chega à sessão viva do agente (orchestrator/app/notas_gerente.py).

A nota que chega com o passo rodando (o ping do log grava NOTAS-GERENTE.md, notas_gerente.gravar) não espera a
continuação do agente: o worker para a CLI na próxima volta de ferramenta (o último evento do agente é o resultado de
uma ferramenta, e o modelo ainda não começou a próxima) ou, com a nota urgente, na hora; e retoma a mesma sessão com a
nota (agents.run_agent), pedindo que o agente confirme no log que leu. Sem volta de ferramenta em ESPERA_MAX_S, entra
assim mesmo. A CLI não recebe mensagem com a sessão aberta (o OpenCode run, o Codex exec e o Claude Code -p leem o
prompt uma vez), então parar e retomar é o caminho que vale para todas. DW3, 05/11: a nota 128 chegou ao 421 às 12:57 e
o fix-7 desistiu às 12:59 sem lê-la.
"""

from __future__ import annotations

import os
import time

from . import notas_gerente

MOTIVO = "nota do gerente"
# Quanto a nota não urgente espera uma volta de ferramenta antes de entrar assim mesmo (s).
ESPERA_MAX_S = float(os.environ.get("WORKER_NOTA_ESPERA_S", "120"))
# De quanto em quanto o arquivo das notas é relido mesmo sem mudar a assinatura (s).
RELER_S = 1.0


def retomada(novas: str) -> str:
    """O prompt da retomada: as notas e o pedido de confirmar no log."""
    return (f"{novas}\n\nA esteira parou a execução para esta orientação chegar agora. Antes da próxima ação, escreva uma "
            "linha começando com \"Li a nota\" e o número dela, e diga em uma frase o que muda no que você está fazendo. "
            "Depois siga do ponto em que estava, com o que já mudou no repositório.")


class Vigia:
    """O stop do util.run: devolve o motivo quando a nota nova deve entrar na sessão."""

    def __init__(self) -> None:
        self.stream = None
        self.motivo: str | None = None
        self._assinatura: tuple | None = None
        self._lido = 0.0
        self._pendentes: list[tuple[str, bool]] = []
        self._desde: float | None = None

    def _ler(self) -> None:
        path = getattr(notas_gerente._local, "path", None)
        try:
            st = os.stat(path) if path else None
        except OSError:
            st = None
        # Só o mtime falha em disco de relógio grosso (PC do Victor, 05/11): duas gravações no mesmo tique ficam iguais e a
        # nota nova nunca era lida. Tamanho e inode entram na assinatura, e o arquivo é relido a cada RELER_S mesmo igual.
        assinatura = (st.st_mtime_ns, st.st_size, st.st_ino) if st else None
        agora = time.monotonic()
        if assinatura != self._assinatura or agora - self._lido >= RELER_S:
            self._assinatura, self._lido = assinatura, agora
            self._pendentes = notas_gerente.pendentes()
            if self._pendentes and self._desde is None:
                self._desde = time.monotonic()

    def entre_ferramentas(self) -> bool:
        eventos = getattr(self.stream, "events", None) or []
        return bool(eventos) and eventos[-1].get("kind") == "tool_result"

    def check(self) -> str | None:
        if self.motivo:
            return self.motivo
        self._ler()
        if not self._pendentes:
            return None
        ids = ", ".join(i for i, _ in self._pendentes)
        if any(u for _, u in self._pendentes):
            self.motivo = f"{MOTIVO} {ids} (urgente): a ferramenta em curso para"
        elif self.entre_ferramentas():
            self.motivo = f"{MOTIVO} {ids}: entra na sessão na volta de ferramenta"
        elif self._desde is not None and time.monotonic() - self._desde > ESPERA_MAX_S:
            self.motivo = f"{MOTIVO} {ids}: sem volta de ferramenta em {int(ESPERA_MAX_S)} s, entra agora"
        return self.motivo


def junto(*checks):
    """Os stops do util.run num só: o primeiro motivo vale."""
    ativos = [c for c in checks if c is not None]
    if not ativos:
        return None
    return lambda: next((m for c in ativos if (m := c())), None)
