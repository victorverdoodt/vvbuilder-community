"""O caderno do item de projeto: o que uma tentativa aprende fica para a próxima.

O caso é o benchmark do Digimon World 3: cada tentativa do item navegava o boot do jogo do zero, porque as notas e os
save states ficavam no /tmp do sandbox (que some a cada passo) ou na pasta do job (que não volta no job seguinte, e a
tentativa que falha não deixa branch). O caderno fica na máquina do worker, em
<WORKER_DATA>/cadernos/projeto-<id>/item-<id>/, e passa de tentativa em tentativa do mesmo item:

    NOTAS.md    o que o agente achou (endereços da RAM, cenas, entradas do controle, o que não funcionou). O começo dele
                vai no prompt do Coder e do Fixer, e o agente o atualiza antes de terminar.
    states/     save states do emulador (PCSX.createSaveState), para começar da cena em vez do boot.

O sandbox vê o caderno em /caderno, para leitura e escrita; no modo processo, o agente usa a pasta do worker. Nada do
caderno vai para o repositório (fica fora da pasta do job), para as evidências do painel ou para o log: um save state tem
a RAM do jogo, que vem da ROM do usuário. O tamanho é conferido no fim do passo (MAX_MB): passou, o worker apaga os save
states mais antigos até caber, e as notas ficam.
"""

from __future__ import annotations

import os
import re
from typing import Callable

DATA = os.environ.get("WORKER_DATA", "/data")
DIR = os.path.join(DATA, "cadernos")
SANDBOX_DIR = "/caderno"
MAX_MB = 1024.0
NOTAS = "NOTAS.md"
NOTAS_NO_PROMPT = 8000
# As notas (só elas, nunca os save states) também passam pelo orquestrador, como artefato "caderno" do job: a próxima
# tentativa que cair em outro worker recebe a última versão no payload e a grava aqui antes do passo.
NOTAS_MAX = 32000


def _limpo(valor: object) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", str(valor))[:60]


def sub(task: dict) -> str | None:
    """O caminho do caderno dentro de <WORKER_DATA> para o job de um item de projeto, ou None (plano, job comum)."""
    projeto = task.get("projeto") or {}
    if not projeto.get("id") or not projeto.get("item"):
        return None
    return f"cadernos/projeto-{_limpo(projeto['id'])}/item-{_limpo(projeto['item'])}"


def pasta(task: dict) -> str | None:
    """A pasta do caderno na máquina do worker, criada (com states/), ou None."""
    s = sub(task)
    if s is None:
        return None
    d = os.path.join(DATA, s)
    os.makedirs(os.path.join(d, "states"), exist_ok=True)
    return d


def local(task: dict) -> str | None:
    """Onde o passo lê e escreve o caderno: /caderno no sandbox (quando foi montado), a pasta do worker no modo processo."""
    if os.environ.get("VVBUILDER_INSIDE_SANDBOX"):
        return os.environ.get("VVBUILDER_CADERNO") or None
    return pasta(task)


def nota(d: str | None) -> str:
    """O trecho do prompt: onde está o caderno, o que guardar nele e o começo das notas das tentativas anteriores."""
    if not d:
        return ""
    texto = ""
    try:
        with open(os.path.join(d, NOTAS), encoding="utf-8", errors="replace") as f:
            texto = f.read(NOTAS_NO_PROMPT + 1)
    except OSError:
        pass
    states = sorted(n for n in _listar(os.path.join(d, "states")) if not n.startswith("."))
    partes = [f"Caderno deste item em {d}: o que você aprender aqui fica para a próxima tentativa do mesmo item, que não "
              f"herda a pasta do job. Antes de terminar (dando certo ou não), atualize {d}/{NOTAS} com o que achou: endereços "
              "da RAM e o que significam, as cenas e as entradas do controle que levam a elas, o que não funcionou e o "
              f"próximo passo. O que vale para os próximos passos e itens vai numa seção \"## Fatos\" do {NOTAS}, uma linha por "
              "fato com o selo: \"- MEDIDO (onde mediu): o fato\", \"- NÃO MEDIDO: o fato\" ou \"- CAIU: o fato (por quê)\". "
              f"Grave save states em {d}/states/ (PCSX.createSaveState) na cena que importa, com um nome que "
              f"diga qual é, e anote no {NOTAS} o que cada um tem. Nada do caderno vai para o repositório, para as "
              "evidências ou para o log: o save state tem a RAM do jogo."]
    if states:
        partes.append("Save states que já estão no caderno: " + ", ".join(states[:20]) + (" …" if len(states) > 20 else "") + ".")
    if texto.strip():
        corte = len(texto) > NOTAS_NO_PROMPT
        partes.append(f"O que as tentativas anteriores anotaram ({NOTAS}" + (", o começo" if corte else "") + "):\n\n"
                      + texto[:NOTAS_NO_PROMPT].strip())
    return "\n\n".join(partes)


def enviar(d: str | None, upload: Callable[[str, str, str], None], log: Callable[[str], None]) -> bool:
    """Manda NOTAS.md para o orquestrador (artefato "caderno"), para a próxima tentativa em qualquer worker."""
    if not d:
        return False
    try:
        with open(os.path.join(d, NOTAS), encoding="utf-8", errors="replace") as f:
            texto = f.read(NOTAS_MAX + 1)
    except OSError:
        return False
    if not texto.strip():
        return False
    if len(texto) > NOTAS_MAX:
        log(f"[caderno] {NOTAS} passou de {NOTAS_MAX} caracteres: só o começo vai para o orquestrador")
    try:
        upload(NOTAS, "caderno", texto[:NOTAS_MAX])
    except Exception as e:  # sem o envio, o caderno local segue valendo neste worker
        log(f"[caderno] {NOTAS} não foi para o orquestrador: {e}")
        return False
    return True


def receber(d: str | None, notas: str | None, em: float | None, log: Callable[[str], None]) -> bool:
    """Grava as notas que vieram do orquestrador quando este worker não tem o caderno ou tem uma versão mais velha (a
    tentativa anterior rodou em outro worker)."""
    if not d or not isinstance(notas, str) or not notas.strip():
        return False
    p = os.path.join(d, NOTAS)
    try:
        if os.path.exists(p) and isinstance(em, (int, float)) and os.path.getmtime(p) >= em:
            return False
        if os.path.exists(p) and not isinstance(em, (int, float)):
            return False
        with open(p, "w", encoding="utf-8") as f:
            f.write(notas[:NOTAS_MAX])
    except OSError as e:
        log(f"[caderno] as notas do orquestrador não foram gravadas: {e}")
        return False
    log(f"[caderno] {NOTAS} veio do orquestrador (a tentativa anterior rodou em outro worker)")
    return True


def _listar(d: str) -> list[str]:
    try:
        return os.listdir(d)
    except OSError:
        return []


def podar(d: str | None, log: Callable[[str], None]) -> int:
    """Passou de MAX_MB, apaga os save states mais antigos até caber; as notas ficam. Devolve quantos saíram."""
    if not d or not os.path.isdir(d):
        return 0
    arquivos = []
    for raiz, _, nomes in os.walk(d):
        for n in nomes:
            p = os.path.join(raiz, n)
            if os.path.islink(p):
                continue
            try:
                st = os.stat(p)
            except OSError:
                continue
            arquivos.append((st.st_mtime, st.st_size, p))
    total = sum(a[1] for a in arquivos)
    limite = MAX_MB * 1024 * 1024
    states = sorted(a for a in arquivos if os.path.dirname(a[2]) == os.path.join(d, "states"))
    saiu = 0
    for _, tamanho, p in states:
        if total <= limite:
            break
        try:
            os.remove(p)
        except OSError:
            continue
        total -= tamanho
        saiu += 1
    if saiu:
        log(f"[caderno] {saiu} save state(s) mais antigo(s) apagado(s) para o caderno caber em {MAX_MB:.0f} MB")
    return saiu
