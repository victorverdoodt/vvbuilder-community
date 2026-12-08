"""Carga da máquina do worker: CPU e memória, para a admissão das vagas extras de uma faixa e para o painel.

Uma faixa com vagas ("agentes*3=plan,code,..." em WORKER_LANES) roda até três passos dela ao mesmo tempo. A primeira vaga
pega passo como sempre; as outras só pedem um passo ao orquestrador quando a máquina aguenta mais um:

    CPU       a carga de 1 minuto (/proc/loadavg) abaixo de CARGA (0.8) vezes as CPUs do worker;
    memória   como reserva: da memória total saem a pilha da máquina (o que já estava em uso quando o worker subiu, ou
              PILHA_MB) e os limites dos sandboxes dos passos rodando (reservar/liberar), e o que
              sobra cobre o limite do passo mais pesado da faixa (sandbox.limites) mais RESERVA_MB
              (512) para o worker e o Docker. A memória disponível de agora (MemAvailable) também precisa cobrir. Sem a
              reserva, dois agentes de 5g entravam com o primeiro ainda leve e cresciam juntos até estourar o host.

A capacidade (comporta_mb) vai no heartbeat: o maior sandbox que a máquina dá a um passo, para o orquestrador mandar o
item que declara memória (recursos.memoria no backlog do projeto) só para quem comporta. VVBUILDER_SANDBOX_MAX fixa.

Sem vagas extras (o padrão), nada aqui segura um passo: só aparece a carga no painel.
"""

from __future__ import annotations

import os
import threading

# Vazio (o Compose repassa a variável sem valor) é o padrão.
CARGA = 0.8
RESERVA_MB = 512
PILHA_MB = 0  # 0: medida quando o worker sobe

_lock = threading.Lock()
_reservas: dict[int, int] = {}  # id do passo -> MB do limite do sandbox dele
_pilha: dict[str, int] = {}


def cpus() -> int:
    try:
        return len(os.sched_getaffinity(0)) or 1
    except (AttributeError, OSError):
        return os.cpu_count() or 1


def medir(loadavg: str = "/proc/loadavg", meminfo: str = "/proc/meminfo") -> dict:
    """{"load1", "cpus", "mem_total_mb", "mem_livre_mb"}; o que não der para ler fica None."""
    out: dict = {"load1": None, "cpus": cpus(), "mem_total_mb": None, "mem_livre_mb": None}
    try:
        with open(loadavg) as f:
            out["load1"] = float(f.read().split()[0])
    except (OSError, ValueError, IndexError):
        pass
    try:
        campos = {}
        with open(meminfo) as f:
            for linha in f:
                nome, _, resto = linha.partition(":")
                campos[nome] = int(resto.split()[0]) // 1024  # kB → MB
        out["mem_total_mb"], out["mem_livre_mb"] = campos.get("MemTotal"), campos.get("MemAvailable")
    except (OSError, ValueError, IndexError):
        pass
    return out


def medir_pilha(m: dict | None = None) -> int | None:
    """O que a máquina usa sem passo nenhum (banco, orquestrador, o próprio worker): medida uma vez, ao subir."""
    if PILHA_MB:
        return PILHA_MB
    with _lock:
        if "mb" not in _pilha:
            m = m or medir()
            if m["mem_total_mb"] is None or m["mem_livre_mb"] is None:
                return None
            _pilha["mb"] = m["mem_total_mb"] - m["mem_livre_mb"]
        return _pilha["mb"]


def reservar(passo: int, memoria_bytes: int) -> None:
    with _lock:
        _reservas[passo] = memoria_bytes // (1024 * 1024)


def liberar(passo: int) -> None:
    with _lock:
        _reservas.pop(passo, None)


def reservado() -> tuple[int, int]:
    """(MB reservados, quantos passos)."""
    with _lock:
        return sum(_reservas.values()), len(_reservas)


def comporta_mb(m: dict | None = None) -> int | None:
    """O maior sandbox que esta máquina dá a um passo: VVBUILDER_SANDBOX_MAX, senão total - pilha - reserva."""
    from . import sandbox
    if os.environ.get("VVBUILDER_SANDBOX_MAX"):
        return sandbox.bytes_de(os.environ["VVBUILDER_SANDBOX_MAX"]) // (1024 * 1024)
    m = m or medir()
    pilha = medir_pilha(m)
    if m["mem_total_mb"] is None or pilha is None:
        return None
    return max(m["mem_total_mb"] - pilha - RESERVA_MB, 0)


def admite(memoria_bytes: int, m: dict | None = None) -> tuple[bool, str]:
    """Cabe mais um passo de memoria_bytes? (sim ou não, e o porquê). Sem a medida, admite (não segura às cegas)."""
    m = m or medir()
    if m["load1"] is not None and m["load1"] >= CARGA * m["cpus"]:
        return False, f"carga {m['load1']:.2f} com {m['cpus']} CPU(s) (limite {CARGA * m['cpus']:.2f})"
    precisa = memoria_bytes // (1024 * 1024) + RESERVA_MB
    pilha = medir_pilha(m)
    if m["mem_total_mb"] is not None and pilha is not None:
        res, n = reservado()
        sobra = m["mem_total_mb"] - pilha - res
        if sobra < precisa:
            return False, (f"memória: {m['mem_total_mb']} MB no total, {pilha} MB da pilha da máquina e {res} MB reservados por "
                           f"{n} passo(s) rodando deixam {sobra} MB; o passo pede {precisa} MB")
    if m["mem_livre_mb"] is not None and m["mem_livre_mb"] < precisa:
        return False, f"memória: {m['mem_livre_mb']} MB livres agora, o passo pede {precisa} MB"
    return True, ""


def arquitetura() -> str:
    """A arquitetura da máquina, normalizada (x86_64, arm64): vai no heartbeat e aos testes em VVBUILDER_ARCH. O que um
    passo grava num item (um binário, o sha dele) depende dela; o orquestrador mantém os jobs do item nela (recursos.py)."""
    import platform
    m = (os.environ.get("VVBUILDER_ARCH") or platform.machine() or "").lower()
    return {"amd64": "x86_64", "x64": "x86_64", "aarch64": "arm64", "armv8": "arm64"}.get(m, m)
