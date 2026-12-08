"""Um laço só (revisão do núcleo, seção 3.5 e passo 7): as tarefas de fundo do líder num escalonador com fila de prazos,
no lugar de uma thread com o próprio TICK_S para cada uma.

    registrar(nome, fn, a_cada_s)   a tarefa entra na fila; replicas.leader_loop passa a chamar isto
    acordar(nome, em_s)             antecipa a próxima volta (o fechamento das decisões por evento: o passo que terminou
                                    avisa pelo vvb_task, e a volta das decisões vem em ESPERA_EVENTO_S, não em 300 s)
    trilha()                        o que rodou, em ordem: quando, quanto tempo, se falhou (GET /api/esteira/nucleo/tique)

Uma thread escalonadora tira da fila (heapq de (quando, nome)) o que venceu e manda rodar num conjunto pequeno de
executores (as tarefas de cadência curta num conjunto só delas), com uma regra: a mesma tarefa nunca roda duas vezes ao mesmo tempo (a volta que vence com a anterior ainda
rodando espera ela terminar). Assim a tarefa lenta (o benchmark, o tique do núcleo) não atrasa a adoção dos jobs de 10
em 10 s, como as threads separadas de hoje, e a ordem do que o núcleo fez fica numa trilha só. Só o líder roda: a
réplica seguidora segura a fila até virar líder.
"""

from __future__ import annotations

import heapq
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from . import db

EXECUTORES = 4            # tarefas lentas em paralelo (são 9; as lentas são duas ou três)
RAPIDAS = 2               # executores só das tarefas de cadência curta (a adoção de 10 em 10 s não espera as lentas)
RAPIDA_S = 30.0           # a cadência até a qual a tarefa é rápida
TRILHA_MAX = 500
ESPERA_EVENTO_S = 5.0     # o passo que terminou antecipa as decisões para daqui a isto (junta os avisos de uma rajada)
ESPERA_LIDER_S = 5.0

_lock = threading.Condition()
_fila: list[tuple[float, str]] = []
_tarefas: dict[str, dict[str, Any]] = {}
_trilha: deque[dict[str, Any]] = deque(maxlen=TRILHA_MAX)
_estado = {"thread": None, "pool": None, "rapidas": None}


def registrar(nome: str, fn: Callable[[], Any], a_cada_s: float, eh_lider: Callable[[float], bool] | None = None) -> None:
    """A tarefa entra na fila para já. Registrar de novo o mesmo nome troca a função e a cadência."""
    with _lock:
        _tarefas[nome] = {"fn": fn, "a_cada_s": float(a_cada_s), "rodando": False, "voltas": 0, "falhas": 0,
                          "ultima_s": None}
        heapq.heappush(_fila, (time.time(), nome))
        if _estado["thread"] is None:
            _estado["pool"] = ThreadPoolExecutor(EXECUTORES, thread_name_prefix="tique")
            _estado["rapidas"] = ThreadPoolExecutor(RAPIDAS, thread_name_prefix="tique-rapida")
            t = threading.Thread(target=_laco, args=(eh_lider or _eh_lider, _estado), daemon=True, name="tique")
            _estado["thread"] = t
            t.start()
        _lock.notify_all()


def acordar(nome: str, em_s: float = 0.0) -> None:
    """A próxima volta de `nome` daqui a `em_s`, se a marcada for mais tarde."""
    with _lock:
        if nome not in _tarefas:
            return
        quando = time.time() + em_s
        if not any(n == nome and q <= quando for q, n in _fila):
            heapq.heappush(_fila, (quando, nome))
            _lock.notify_all()


def trilha(n: int = 100) -> dict[str, Any]:
    with _lock:
        voltas = list(_trilha)[-n:]
        tarefas = {nome: {k: t[k] for k in ("a_cada_s", "rodando", "voltas", "falhas", "ultima_s")} |
                   {"proxima_em_s": round(min((q for q, x in _fila if x == nome), default=time.time()) - time.time(), 1)}
                   for nome, t in sorted(_tarefas.items())}
    return {"tarefas": tarefas, "trilha": voltas}


def _eh_lider(timeout: float) -> bool:
    from . import replicas
    return replicas.wait_leader(timeout)


def _proxima() -> str | None:
    """Tira da fila a primeira que venceu e não está rodando, descartando as entradas repetidas da mesma tarefa."""
    agora = time.time()
    adiadas = []
    escolhida = None
    while _fila and _fila[0][0] <= agora:
        quando, nome = heapq.heappop(_fila)
        t = _tarefas.get(nome)
        if t is None:
            continue
        if t["rodando"]:
            adiadas.append((quando, nome))  # volta a valer quando a de agora terminar
            continue
        # As outras entradas vencidas da mesma tarefa são a mesma volta.
        _fila[:] = [(q, n) for q, n in _fila if not (n == nome and q <= agora)]
        heapq.heapify(_fila)
        escolhida = nome
        break
    for e in adiadas:
        heapq.heappush(_fila, e)
    return escolhida


def _laco(eh_lider: Callable[[float], bool], meu: dict) -> None:
    while meu is _estado:  # o módulo recarregado (nos testes) começa outro laço; este para
        if not eh_lider(ESPERA_LIDER_S):
            continue
        with _lock:
            nome = _proxima()
            if nome is None:
                prazo = min((q for q, n in _fila if not _tarefas.get(n, {}).get("rodando")), default=time.time() + 1.0)
                _lock.wait(timeout=max(0.05, min(prazo - time.time(), 1.0)))
                continue
            t = _tarefas[nome]
            t["rodando"] = True
        try:
            meu["rapidas" if t["a_cada_s"] <= RAPIDA_S else "pool"].submit(_rodar, nome, t)
        except RuntimeError:  # o interpretador saindo: os executores já fecharam
            return


def _rodar(nome: str, t: dict[str, Any]) -> None:
    """`t` é a tarefa como estava ao marcar "rodando": registrar o mesmo nome de novo no meio da volta não a perde."""
    inicio = time.time()
    erro = None
    try:
        t["fn"]()
    except Exception as e:  # noqa: BLE001 - uma tarefa não derruba o laço
        erro = str(e)[:300]
        try:
            db.log(nome, f"{nome} falhou: {e}", "error")
        except Exception:  # noqa: BLE001
            pass
    fim = time.time()
    with _lock:
        t["rodando"] = False
        t["voltas"] += 1
        t["falhas"] += erro is not None
        t["ultima_s"] = round(fim - inicio, 3)
        _trilha.append({"tarefa": nome, "inicio": round(inicio, 3), "segundos": round(fim - inicio, 3),
                        **({"erro": erro} if erro else {})})
        # A próxima volta conta do fim desta, como o sleep das threads de antes. Um aviso que chegou durante a volta
        # (acordar) e marca antes disso fica; as outras entradas da tarefa saem, para não rodar duas voltas seguidas.
        proxima = fim + t["a_cada_s"]
        _fila[:] = [(q, n) for q, n in _fila if n != nome or q < proxima]
        heapq.heapify(_fila)
        if _tarefas.get(nome) is t and not any(n == nome for _, n in _fila):
            heapq.heappush(_fila, (proxima, nome))
        _lock.notify_all()
