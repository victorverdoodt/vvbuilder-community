"""Vagas de um grupo de teste entre os jobs do mesmo worker (`test.grupos[].maximo_no_worker`): o grupo pesado (o
resto-recomp do DW3, a frio ~17 min) não roda em mais que N sandboxes ao mesmo tempo, que disputavam a CPU (4 a ~200%).

Os sandboxes do mesmo repositório veem a pasta <WORKER_DATA>/vagas/<repo> em /vagas (sandbox._mount_args); cada vaga é um
arquivo com flock, que o kernel solta sozinho quando o processo do gate morre. A espera é limitada (VAGA_ESPERA_MAX_S, 1 h):
passado o tempo, o grupo roda sem a vaga, para um processo que segure o arquivo não prender os gates dos outros jobs.
Sandbox criado antes da pasta existir não tem /vagas: o grupo roda sem limite, como antes.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import re
import time
from typing import Callable, Iterator

from .util import Cancelled, Pausado, cancelled, pausa_pedida

SANDBOX_DIR = "/vagas"
VAGA_ESPERA_MAX_S = 3600.0
ESPERA_S = 2.0


def sub(repo: str) -> str:
    return f"vagas/{re.sub(r'[^A-Za-z0-9_.-]', '_', repo)}"


def garantir(data: str, repo: str) -> bool:
    """A pasta das vagas do repositório no worker, gravável por todos os sandboxes; False se não deu para criar."""
    p = os.path.join(data, sub(repo))
    try:
        os.makedirs(p, exist_ok=True)
        os.chmod(p, 0o777)
    except OSError:
        return os.path.isdir(p)
    return True


@contextlib.contextmanager
def do_grupo(nome: str, maximo: int, log: Callable[[str], None], raiz: str | None = None) -> Iterator[None]:
    raiz = raiz if raiz is not None else os.environ.get("VVBUILDER_VAGAS") or ""
    if not maximo or not raiz or not os.path.isdir(raiz):
        if maximo:
            log(f"== Gate 2 ({nome}): sem a pasta de vagas no sandbox; roda sem o limite de {maximo} por worker")
        yield
        return
    inicio, avisado = time.time(), False
    while True:
        for k in range(maximo):
            fd = os.open(os.path.join(raiz, f"{nome}-{k + 1}.lock"), os.O_RDWR | os.O_CREAT, 0o666)
            with contextlib.suppress(OSError):
                os.fchmod(fd, 0o666)  # o arquivo é de todos os sandboxes do repositório, qualquer que seja o usuário
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(fd)
                continue
            if avisado:
                log(f"== Gate 2 ({nome}): vaga {k + 1} de {maximo} livre depois de {time.time() - inicio:.0f} s")
            try:
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)
            return
        if not avisado:
            avisado = True
            log(f"== Gate 2 ({nome}): as {maximo} vaga(s) do worker estão com outros jobs (maximo_no_worker); esperando")
        if time.time() - inicio > VAGA_ESPERA_MAX_S:
            log(f"== Gate 2 ({nome}): esperou {VAGA_ESPERA_MAX_S:.0f} s por uma vaga; roda sem ela")
            yield
            return
        if cancelled():
            raise Cancelled("o job foi cancelado")
        if pausa_pedida():
            raise Pausado("o worker vai ser atualizado")
        time.sleep(ESPERA_S)
