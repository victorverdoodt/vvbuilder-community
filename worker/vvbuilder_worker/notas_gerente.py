"""As notas do gerente no worker (orchestrator/app/notas_gerente.py): quem acompanha o job orienta o agente.

As notas chegam no payload do passo (as que já existiam) e na resposta do ping do log (as novas, com o passo rodando). O
worker grava NOTAS-GERENTE.md no caderno do item (o sandbox vê em /caderno) ou, num job comum, em .vvbuilder/ da pasta
do job. O prompt do passo leva as notas e o caminho do arquivo; a continuação do agente (por tempo ou por turnos) leva as
que chegaram depois do começo (agents.run_agent, por notas_novas). Com a esteira nova nota_viva, a nota nova chega à
sessão viva do agente (nota_viva.py), sem esperar a continuação.
"""

from __future__ import annotations

import os
import threading

from . import caderno

ARQUIVO = "NOTAS-GERENTE.md"
_local = threading.local()
_gravadas: dict[str, tuple] = {}
_gravadas_lock = threading.Lock()


def caminho(task: dict) -> str:
    """Onde o passo lê as notas: no caderno do item, quando há, senão na pasta do job."""
    cad = caderno.local(task)
    if cad:
        return os.path.join(cad, ARQUIVO)
    return os.path.join(os.environ.get("WORKER_DATA", "/data"), "work", f"job-{task['job']['id']}", ".vvbuilder", ARQUIVO)


def _caminho_no_worker(task: dict) -> str:
    cad = caderno.pasta(task)
    if cad:
        return os.path.join(cad, ARQUIVO)
    return os.path.join(os.environ.get("WORKER_DATA", "/data"), "work", f"job-{task['job']['id']}", ".vvbuilder", ARQUIVO)


def texto(notas: list[dict]) -> str:
    linhas = ["# Notas do gerente", "",
              "Quem acompanha este job escreveu estas orientações. Siga-as, a mais nova vale sobre a mais antiga; elas não "
              "mudam os gates, a revisão nem a política.", ""]
    for n in notas:
        urgente = ", urgente" if n.get("urgente") else ""
        linhas += [f"## Nota {n.get('id')} ({n.get('autor') or 'painel'}, {n.get('criado') or ''}{urgente})", "", str(n.get("texto") or "").strip(), ""]
    return "\n".join(linhas)


def gravar(task: dict, notas: list[dict] | None) -> bool:
    """Grava o arquivo quando as notas mudaram (do lado do worker). Devolve se gravou."""
    if not notas:
        return False
    ids = tuple(n.get("id") for n in notas)
    path = _caminho_no_worker(task)
    with _gravadas_lock:
        if _gravadas.get(path) == ids and os.path.exists(path):
            return False
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(texto(notas))
        os.replace(tmp, path)
        _gravadas[path] = ids
    return True


def bloco(task: dict) -> str:
    """O trecho do prompt: as notas que já existem e onde chegam as novas."""
    notas = task.get("notas_gerente") or []
    path = caminho(task)
    usar(path, notas)
    aviso = (f"Notas do gerente: quem acompanha este job pode escrever orientações enquanto você trabalha. Elas chegam em "
             f"{path}; releia esse arquivo antes de cada decisão grande. A mais nova vale sobre a mais antiga.")
    if not notas:
        # Sem nota ainda, o aviso só no item de projeto (o caso do gerente que acompanha); no job comum, a nota que chegar
        # vai na continuação.
        return aviso if caderno.local(task) else ""
    return aviso + "\n\n" + texto(notas)


def com_notas(prompt: str, task: dict) -> str:
    """O prompt com as notas, só quando há (a análise e o Revisor, que não leem o caderno)."""
    return f"{prompt}\n\n{bloco(task)}" if task.get("notas_gerente") else prompt


def comecar(task: dict) -> None:
    """O começo do passo nesta thread (a faixa do worker roda um passo depois do outro): sem o arquivo e as notas do passo
    anterior, e a esteira nova nota_viva como o passo diz."""
    _local.path, _local.ids, _local.viva = None, set(), bool(task.get("nota_viva"))


def viva() -> bool:
    return bool(getattr(_local, "viva", False)) and bool(getattr(_local, "path", None))


def pendentes() -> list[tuple[str, bool]]:
    """As notas do arquivo que o agente ainda não recebeu: (id, urgente), sem marcar como recebidas."""
    path = getattr(_local, "path", None)
    if not path:
        return []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            conteudo = f.read(40000)
    except OSError:
        return []
    vistos = getattr(_local, "ids", set())
    out = []
    for linha in conteudo.splitlines():
        if linha.startswith("## Nota "):
            ident = linha[len("## Nota "):].split(" ", 1)[0]
            if ident not in vistos:
                out.append((ident, linha.rstrip().endswith(", urgente)")))
    return out


def usar(path: str, notas: list[dict]) -> None:
    """Guarda (nesta thread) o arquivo e as notas que o prompt já levou, para a continuação mandar só as novas."""
    _local.path = path
    _local.ids = {str(n.get("id")) for n in notas}


def notas_novas() -> str:
    """O que a continuação do agente acrescenta ao prompt: as notas que chegaram depois do começo do passo, ou ""."""
    path = getattr(_local, "path", None)
    if not path:
        return ""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            conteudo = f.read(40000)
    except OSError:
        return ""
    vistos = getattr(_local, "ids", set())
    partes, atual, novo = [], [], False
    for linha in conteudo.splitlines():
        if linha.startswith("## Nota "):
            if novo:
                partes.append("\n".join(atual))
            atual = [linha]
            ident = linha[len("## Nota "):].split(" ", 1)[0]
            novo = ident not in vistos
        elif atual:
            atual.append(linha)
    if novo:
        partes.append("\n".join(atual))
    if not partes:
        return ""
    vistos.update(p[len("## Nota "):].split(" ", 1)[0] for p in partes)
    _local.ids = vistos
    return "Notas novas do gerente, escritas enquanto o passo rodava (siga-as):\n\n" + "\n\n".join(p.strip() for p in partes)
