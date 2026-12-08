"""O Revisor em paralelo com os gates (revisor_paralelo no projeto, orchestrator graph.revisor_junto): o passo gates
traz o pedido do critique em "revisor", e o worker roda os dois juntos no mesmo sandbox.

O Revisor lê uma cópia da pasta do job (um git worktree em job-<id>/revisao, com o que o agente deixou antes dos gates
começarem): os gates gravam arquivos e reiniciam processos na pasta do job, e a revisão não deve ver nem atrapalhar isso.
Com o smoke do item (esteira nova smoke_antes), o Revisor só começa depois que o smoke passa (DW3, 05/11: no 423 o smoke
falhou em 11 de 12 rodadas e os 444 s do Revisor de cada uma foram descartados); a cópia continua sendo a de antes dos
gates. Os gates falharam: o worker para o Revisor (o Fixer roda logo) e devolve só os achados que ele já tinha. Passaram: espera o
Revisor terminar e o resultado vai em "revisao". A conferência visual fica para depois da evidência (so_visual).

O smoke que passou entra na revisão: o que ele gravou nesta rodada (os JSONs de evidência e os arquivos novos ao lado
deles, como os quadros) é copiado para a cópia da pasta, por cima da evidência antiga, e o resultado dele (status e o fim
da saída) vai no prompt, valendo mais que a evidência deixada pelo Fixer. DW3, 06/11: no gates-25 do 423 o smoke passou
com as 4 trocas nas duas telas, o Revisor leu uma evidência antiga, pediu mudança, e custou um fix a mais.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Callable

from . import notas_gerente, observe, util

Log = Callable[[str], None]
PASTA = "revisao"
# Quanto o worker espera o Revisor parar depois de pedir (s).
PARADA_S = 60


def _git(repo: str, *args: str, env: dict | None = None) -> str:
    r = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=repo, capture_output=True, text=True,
                       env={**os.environ, **(env or {})}, timeout=300)
    if r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args[:2])}: {r.stderr.strip()[-400:]}")
    return r.stdout


def copia(repo: str) -> str:
    """O worktree com o estado da pasta do job agora (o índice do job não muda: a árvore sai de um índice temporário)."""
    destino = os.path.join(os.path.dirname(repo.rstrip("/")), PASTA)
    remover(repo, destino)
    fd, indice = tempfile.mkstemp(prefix="vvb-indice-")
    os.close(fd)
    try:
        env = {"GIT_INDEX_FILE": indice}
        _git(repo, "read-tree", "HEAD", env=env)
        _git(repo, "add", "-A", env=env)
        arvore = _git(repo, "write-tree", env=env).strip()
    finally:
        os.unlink(indice)
    quem = {"GIT_AUTHOR_NAME": "vvbuilder", "GIT_AUTHOR_EMAIL": "vvbuilder@localhost",
            "GIT_COMMITTER_NAME": "vvbuilder", "GIT_COMMITTER_EMAIL": "vvbuilder@localhost"}
    commit = _git(repo, "commit-tree", arvore, "-p", "HEAD", "-m", "revisor em paralelo com os gates", env=quem).strip()
    _git(repo, "worktree", "add", "-q", "--detach", "-f", destino, commit)
    return destino


def remover(repo: str, destino: str) -> None:
    subprocess.run(["git", "worktree", "remove", "--force", destino], cwd=repo, capture_output=True)
    shutil.rmtree(destino, ignore_errors=True)
    subprocess.run(["git", "worktree", "prune"], cwd=repo, capture_output=True)


def _contexto() -> Callable[[], None]:
    """Os valores por thread do passo (o portão do job, o cliente, o observador, a pausa, as notas), para a thread do
    Revisor rodar como o passo."""
    pausa = getattr(util._current, "pausa", None)
    cliente = getattr(util._cloud, "client", None)
    job = getattr(util._job, "id", None)
    observador = getattr(observe._current, "fn", None)
    notas = dict(vars(notas_gerente._local))

    def instalar() -> None:
        util.watch_pause(pausa)
        util.use_retomada(None)
        util.use_cloud(cliente)
        util.use_job(job)
        observe.use_observer(observador)
        for k, v in notas.items():
            setattr(notas_gerente._local, k, v)
    return instalar


# Quantos arquivos da evidência do smoke vão para a cópia, e o tamanho máximo de cada um (bytes).
EVIDENCIA_MAX = 200
EVIDENCIA_BYTES = 20 * 1024 * 1024


def trazer_evidencia(repo: str, pasta: str, smoke: dict) -> list[str]:
    """Copia para a cópia da revisão o que o smoke gravou nesta rodada: os arquivos de evidência dele e os arquivos novos
    nas mesmas pastas (os quadros que ficam ao lado do JSON). Devolve os caminhos relativos copiados."""
    inicio = float(smoke.get("inicio") or 0)
    rels: list[str] = []
    for rel in smoke.get("evidencias") or []:
        rels.append(rel)
        pasta_ev = os.path.dirname(os.path.join(repo, rel))
        for nome in sorted(os.listdir(pasta_ev)) if os.path.isdir(pasta_ev) else []:
            caminho = os.path.join(pasta_ev, nome)
            if os.path.isfile(caminho) and os.path.getmtime(caminho) >= inicio - 1:
                rels.append(os.path.relpath(caminho, repo))
    copiados = []
    for rel in dict.fromkeys(rels):
        origem, destino = os.path.join(repo, rel), os.path.join(pasta, rel)
        if (len(copiados) >= EVIDENCIA_MAX or ".." in rel.split(os.sep) or not os.path.isfile(origem)
                or os.path.getsize(origem) > EVIDENCIA_BYTES):
            continue
        os.makedirs(os.path.dirname(destino), exist_ok=True)
        shutil.copy2(origem, destino)
        copiados.append(rel)
    return copiados


class Revisor:
    """O passo critique numa thread, sobre a cópia da pasta do job."""

    def __init__(self, task: dict, repo: str, log: Log, critique: Callable[[dict, Log], dict], adiar: bool = False):
        self.repo, self.log = repo, log
        self.result: dict | None = None
        self.erro = ""
        self.gate_reprovado = ""
        self.parar_ev = threading.Event()
        self.pasta = copia(repo)
        sub = {**task, **task["revisor"], "step": "critique", "_pasta": self.pasta, "sem_visual": True}
        sub.pop("revisor", None)
        self.sub = sub
        instalar = _contexto()
        fora = getattr(util._current, "cancel", None)
        prefixo = lambda line: log(f"[revisor ∥] {line}")

        def rodar() -> None:
            instalar()
            util.watch_cancel(self.parar_ev)
            try:
                self.result = critique(sub, prefixo)
            except util.Cancelled:
                self.erro = "parado"
            except util.Pausado:
                self.erro = "pausado"
            except Exception as e:  # noqa: BLE001 - a revisão em paralelo só adianta; sem ela, a de depois da evidência roda
                self.erro = str(e)[-500:]
                prefixo(f"a revisão em paralelo falhou: {self.erro}")

        def vigiar() -> None:
            # O cancelamento do passo (o painel) também para o Revisor.
            while self.thread.is_alive():
                if fora is not None and fora.is_set():
                    self.parar_ev.set()
                time.sleep(0.5)
        self.thread = threading.Thread(target=rodar, name="revisor-paralelo", daemon=True)
        self._vigia = threading.Thread(target=vigiar, daemon=True)
        if adiar:
            log(f"[worker] o Revisor começa depois do smoke, na cópia da pasta de antes dos gates ({PASTA}/)")
        else:
            self.comecar()

    def comecar(self, smoke: dict | None = None) -> None:
        if self.comecou or self.parar_ev.is_set():
            return
        if isinstance(smoke, dict) and smoke.get("ok"):
            try:
                copiados = trazer_evidencia(self.repo, self.pasta, smoke)
            except OSError as e:
                copiados = []
                self.log(f"[worker] a evidência do smoke não foi copiada para a revisão: {e}")
            self.sub["smoke_rodada"] = {"ok": True, "exitCode": smoke.get("exitCode"), "saida": str(smoke.get("output") or "")[-3000:],
                                        "evidencias": copiados}
            if copiados:
                self.log(f"[worker] a revisão lê a evidência que o smoke gravou agora ({len(copiados)} arquivo(s))")
        self.thread.start()
        self._vigia.start()
        self.log(f"[worker] o Revisor começou junto com os gates, numa cópia da pasta ({PASTA}/)")

    @property
    def comecou(self) -> bool:
        return self.thread.ident is not None

    def gate_falhou(self, nome: str) -> None:
        """Um gate falhou: o Revisor para agora (sem esperar a thread; o fim junta e remove a cópia). Pode vir da thread de
        um grupo de testes em paralelo; só o primeiro conta."""
        if self.gate_reprovado or self.parar_ev.is_set():
            return
        self.gate_reprovado = nome
        self.parar_ev.set()
        if self.comecou and self.thread.is_alive():
            self.log(f"[worker] o gate {nome} falhou: o Revisor para agora (com um gate reprovado a revisão seria descartada)")

    def parar(self) -> None:
        self.parar_ev.set()
        if self.comecou:
            self.thread.join(PARADA_S)
        remover(self.repo, self.pasta)

    def fim(self, gates_ok: bool) -> dict:
        """O que vai em result["revisao"] do passo gates."""
        if not gates_ok:
            self.parar()
            achados = (self.result or {}).get("achados") or []
            motivo = f"o gate {self.gate_reprovado} reprovou" if self.gate_reprovado else "o smoke não passou"
            self.log(f"[worker] os gates falharam: a revisão em paralelo foi {'descartada' if self.result is None else 'deixada de lado'}"
                     + ("" if self.comecou else f" (nem começou: {motivo})"))
            return {"descartada": "os gates falharam", "achados": achados if isinstance(achados, list) else [],
                    **({"parada_no_gate": self.gate_reprovado, "comecou": self.comecou} if self.gate_reprovado else {})}
        self.comecar()  # gates sem passar pelo ponto do smoke (sem testes): o Revisor roda agora
        if self.thread.is_alive():
            self.log("[worker] os gates passaram; esperando o Revisor terminar")
        self.thread.join()
        remover(self.repo, self.pasta)
        return self.result if self.result is not None else {"erro": self.erro or "sem resultado"}
