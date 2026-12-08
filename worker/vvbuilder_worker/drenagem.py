"""Drenagem do worker (orchestrator/app/drenagem.py): esvaziar a máquina para atualizar.

Duas portas: o painel ou a API (POST /api/workers/{nome}/drenar, que chega pela resposta do heartbeat) e, na máquina,
o arquivo DRENAR na pasta de dados (`docker exec <worker> touch /data/DRENAR`). Drenando, nenhuma faixa pede passo novo;
os que rodam terminam. Sem passo rodando, o worker grava DRENADO na mesma pasta (e o GET .../drenagem diz "pronto"): o
script de troca recria o contêiner. O processo novo apaga os dois arquivos ao subir e tem outro BOOT, então volta a pegar
passo sem ninguém desfazer a drenagem.

Com pausa (POST .../drenar com {"pausar": true}, ou o arquivo PAUSAR), a troca não espera os passos terminarem: cada
passo que roda ganha o aviso PAUSAR na pasta do job (util.arquivo_de_pausa), para no próximo instante (o agente com a
sessão guardada) e volta para a fila sem gastar tentativa (POST /tasks/<id>/pausar). O worker novo continua o passo da
mesma sessão e da mesma pasta; o passo sem agente recomeça.
"""

from __future__ import annotations

import os
import uuid

BOOT = uuid.uuid4().hex
DRENAR, DRENADO, PAUSAR = "DRENAR", "DRENADO", "PAUSAR"
_remota = {"ativa": False, "pausar": False}


def _caminho(nome: str) -> str:
    return os.path.join(os.environ.get("WORKER_DATA", "/data"), nome)


def limpar_no_boot() -> None:
    for nome in (DRENAR, DRENADO, PAUSAR):
        try:
            os.remove(_caminho(nome))
        except OSError:
            pass


def definir_remota(ativa: bool, pausar: bool = False) -> None:
    _remota["ativa"] = bool(ativa)
    _remota["pausar"] = bool(ativa and pausar)


def pausando() -> bool:
    return _remota["pausar"] or os.path.exists(_caminho(PAUSAR))


def ativa() -> bool:
    return _remota["ativa"] or os.path.exists(_caminho(DRENAR)) or pausando()


def avisar_pausa(jobs: set[int] | list[int]) -> list[int]:
    """Pausando, grava o aviso na pasta de cada job que roda (o passo o lê e para). Devolve os avisados agora."""
    from .util import arquivo_de_pausa
    if not pausando():
        return []
    novos = []
    for j in jobs:
        path = arquivo_de_pausa(int(j))
        if os.path.isdir(os.path.dirname(path)) and not os.path.exists(path):
            try:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(BOOT + "\n")
                novos.append(int(j))
            except OSError:
                pass
    return novos


def marcar_pronto(passos: int) -> bool:
    """Grava DRENADO quando a drenagem está ativa e não há passo rodando. Devolve se gravou agora."""
    if not ativa() or passos > 0 or os.path.exists(_caminho(DRENADO)):
        return False
    try:
        os.makedirs(os.path.dirname(_caminho(DRENADO)), exist_ok=True)
        with open(_caminho(DRENADO), "w", encoding="utf-8") as f:
            f.write(BOOT + "\n")
    except OSError:
        return False
    return True


def desmarcar() -> None:
    """Um passo pego no instante em que a drenagem começou: o DRENADO sai até ele terminar."""
    try:
        os.remove(_caminho(DRENADO))
    except OSError:
        pass
