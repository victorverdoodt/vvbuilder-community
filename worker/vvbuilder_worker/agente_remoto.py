"""O contêiner do agente: a CLI do agente roda num contêiner só dela, sem o código do worker nem o de nenhum MCP
(vvpost/docs/isolamento.md).

Três lugares por job:

    agente       o repositório, os runtimes do projeto e a CLI (alvo "agente" do worker/Dockerfile); fala com os
                 modelos pelo portão e com os MCPs pela ponte (ponte_mcp.py)
    ferramentas  o sandbox de sempre (sandbox.py, a imagem do worker sem segredo): o passo (inside.py), os gates e todos
                 os MCPs
    worker       os segredos, o git com o token e o portão

O passo continua no contêiner de ferramentas; quando chega a hora da CLI, ele pede ao worker, pelo mesmo protocolo de
linhas JSON (inside.py), que a rode no contêiner do agente ("exec"), e o worker devolve a saída linha a linha pela
entrada do passo ("exec_out", "exec_fim"). Parar a CLI ("exec_kill") mata o grupo de processos dela lá dentro.

A imagem do agente é a do sandbox com "-agente" na tag (vvbuilder-worker:abc → vvbuilder-worker:abc-agente), o alvo
"agente" do worker/Dockerfile construído junto com o worker. Enquanto a máquina não a tem, nada muda: a CLI roda no
sandbox, como antes, e o log do passo avisa.
"""

from __future__ import annotations

import json
import os
import queue
import secrets
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable

SUFIXO = "-agente"
CONFERE_S = 300
# O que não vai para o ambiente da CLI: os caminhos do código do worker e do VVPost, que lá não existem, e o tenant.
FORA_DO_AGENTE = ("VVPOST_", "TENANT_", "PYTHONPATH", "VVBUILDER_INSIDE_SANDBOX")
PID_DIR = "/tmp"


# ---------------------------------------------------------------- dentro do contêiner de ferramentas (inside.py)

def remoto() -> bool:
    """O passo roda no contêiner de ferramentas com o agente em outro contêiner."""
    return _canal is not None


def host_das_ferramentas() -> str:
    """O nome do contêiner de ferramentas na rede do job (sandbox.py o põe em WORKER_PUBLIC_HOST)."""
    return os.environ.get("WORKER_PUBLIC_HOST") or "127.0.0.1"


def ambiente(env: dict[str, str]) -> dict[str, str]:
    """O ambiente da CLI no contêiner do agente, sem o que só existe no de ferramentas (e sem quebra de linha, que o
    --env-file do docker não lê)."""
    return {k: v for k, v in env.items() if not k.startswith(FORA_DO_AGENTE) and "\n" not in v and "=" not in k}


class Canal:
    """A conversa do passo com o worker sobre as execuções no contêiner do agente."""

    def __init__(self, emit: Callable[..., None]) -> None:
        self.emit = emit
        self.filas: dict[str, queue.Queue] = {}
        self.lock = threading.Lock()

    def ler(self, entrada) -> None:
        for linha in entrada:
            try:
                msg = json.loads(linha)
            except ValueError:
                continue
            fila = self.filas.get(str(msg.get("id")))
            if fila is not None:
                fila.put(msg)

    def abrir(self) -> tuple[str, queue.Queue]:
        ident = secrets.token_hex(8)
        fila: queue.Queue = queue.Queue()
        with self.lock:
            self.filas[ident] = fila
        return ident, fila

    def fechar(self, ident: str) -> None:
        with self.lock:
            self.filas.pop(ident, None)


_canal: Canal | None = None


def usar_canal(emit: Callable[..., None], entrada) -> None:
    """inside.py liga o canal e deixa uma thread lendo a entrada do passo."""
    global _canal
    _canal = Canal(emit)
    threading.Thread(target=_canal.ler, args=(entrada,), daemon=True).start()


class _Saida:
    def __init__(self, proc: "Processo") -> None:
        self.proc = proc

    def __iter__(self):
        while True:
            msg = self.proc.fila.get()
            if msg.get("t") == "exec_out":
                yield str(msg.get("l", ""))
            elif msg.get("t") == "exec_fim":
                self.proc._fim(msg.get("code"))
                return


class Processo:
    """A CLI no contêiner do agente, com o que util.run usa de um Popen: stdout, poll, wait e matar."""

    def __init__(self, cmd: list[str], cwd: str, env: dict[str, str]) -> None:
        assert _canal is not None
        self.canal = _canal
        self.id, self.fila = self.canal.abrir()
        self.pid = None
        self.returncode: int | None = None
        self._feito = threading.Event()
        self.stdout = _Saida(self)
        self.canal.emit("exec", id=self.id, cmd=[str(c) for c in cmd], cwd=cwd, env=ambiente(env))

    def _fim(self, code: Any) -> None:
        self.returncode = int(code) if isinstance(code, int) else 1
        self._feito.set()
        self.canal.fechar(self.id)

    def poll(self) -> int | None:
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        if not self._feito.wait(timeout):
            raise subprocess.TimeoutExpired("agente", timeout or 0)
        return self.returncode if self.returncode is not None else 1

    def matar(self) -> None:
        self.canal.emit("exec_kill", id=self.id)


# ---------------------------------------------------------------- no worker

def imagem_de(sandbox: str) -> str:
    """A imagem do agente que acompanha a do sandbox: a mesma tag com o sufixo (sem tag, latest; por digest, nenhuma)."""
    if not sandbox or "@" in sandbox:
        return ""
    base, _, tag = sandbox.rpartition(":")
    if not base or "/" in tag:
        base, tag = sandbox, "latest"
    return f"{base}:{tag}{SUFIXO}"


_existe: dict[str, tuple[float, bool]] = {}


def imagem(repo: str | None = None) -> str:
    """A imagem do agente deste repositório, se a máquina a tem (conferido a cada CONFERE_S); "" se não."""
    from . import sandbox as sbx
    img = imagem_de(sbx.IMAGE)
    if not img:
        return ""
    quando, sim = _existe.get(img, (0.0, False))
    if time.time() - quando > CONFERE_S:
        r = sbx.docker("image", "inspect", "-f", "{{.Id}}", img, timeout=30)
        sim = r.returncode == 0 and r.stdout.strip().startswith("sha256:")
        _existe[img] = (time.time(), sim)
    return img if sim else ""


def ligado(repo: str | None = None) -> bool:
    return bool(imagem(repo))


def nome(job_id: int, sandbox_nome: str) -> str:
    return sandbox_nome.replace("vvb-sbx-", "vvb-agt-", 1)


_verificadas: dict[str, str] = {}


def proibidos(catalogo: dict[str, dict]) -> str:
    """O script que lista o que o contêiner do agente não pode ter: o código do worker e do VVPost, e o comando de cada
    MCP do catálogo (mcps.CATALOGO). Sai vazio quando não há nada."""
    caminhos = {"/opt/vvbuilder", "/opt/vvpost", "/opt/vvpost-enterprise", "/opt/codigo"}
    comandos, modulos = set(), {"vvbuilder_worker"}
    for s in catalogo.values():
        cmd = str(s.get("command") or "")
        if cmd.startswith("/"):
            caminhos.add(cmd)
        elif cmd and cmd not in ("python3", "node"):
            comandos.add(cmd)
        args = [str(a) for a in s.get("args") or []]
        if "-m" in args and args.index("-m") + 1 < len(args):
            modulos.add(args[args.index("-m") + 1].split(".")[0])
    partes = [f"for p in {' '.join(sorted(caminhos))}; do [ -e \"$p\" ] && echo \"$p\"; done"]
    partes += [f"command -v {c} >/dev/null 2>&1 && echo {c}" for c in sorted(comandos)]
    partes += [f"python3 -c 'import {m}' >/dev/null 2>&1 && echo {m}" for m in sorted(modulos)]
    return "; ".join(partes) + "; true"


def verificar_imagem(docker: Callable[..., subprocess.CompletedProcess], imagem: str, catalogo: dict[str, dict]) -> None:
    """Fecha a porta se a imagem do agente tiver o código do worker ou de um MCP: o agente leria o que deve vir só pelo
    MCP. Uma vez por imagem e por vida do worker."""
    if _verificadas.get(imagem) == "ok":
        return
    r = docker("run", "--rm", "--network", "none", "--entrypoint", "sh", imagem, "-c", proibidos(catalogo), timeout=120)
    if r.returncode != 0:
        raise RuntimeError(f"a imagem do agente {imagem} não rodou: {(r.stderr or '').strip()[-300:]}")
    achados = [linha.strip() for linha in (r.stdout or "").splitlines() if linha.strip()]
    if achados:
        raise RuntimeError(f"a imagem do agente {imagem} tem o que só pode chegar ao agente pelo MCP: {', '.join(achados)} "
                           "(vvpost/docs/isolamento.md)")
    _verificadas[imagem] = "ok"


def run_args(nome_: str, img: str, network: str, label: list[str], limites: tuple[str, str], pids: str, workdir: str,
             montagens: list[str], runtime: str = "") -> list[str]:
    memory, cpus = limites
    args = ["run", "-d", "--init", "--name", nome_, "--network", network, *label,
            "--user", "10002:10002", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--read-only", "--tmpfs", "/tmp:rw,exec,nosuid,size=512m",
            "--memory", memory, "--cpus", cpus, "--pids-limit", pids, "--workdir", workdir]
    if runtime:
        args += ["--runtime", runtime]
    return args + montagens + [img, "sleep", "infinity"]


def garantir(docker: Callable[..., subprocess.CompletedProcess], nome_: str, args: list[str], log: Callable[[str], None]) -> None:
    """O contêiner do agente de pé, com os processos zerados (reinício a cada passo, como o sandbox). Com outra imagem (a
    atualização do worker, ou o kit que mudou), sai e volta com a nova."""
    atual = docker("inspect", "-f", "{{.Config.Image}}", nome_, timeout=30)
    if atual.returncode == 0 and atual.stdout.strip() != args[args.index("sleep") - 1]:
        docker("rm", "-f", nome_, timeout=60)
        atual = subprocess.CompletedProcess(atual.args, 1)
    if atual.returncode != 0:
        r = docker(*args, timeout=180)
        if r.returncode != 0:
            raise RuntimeError(f"o contêiner do agente não subiu: {r.stderr.strip()[-800:]}")
        log(f"[sandbox] {nome_}: contêiner do agente criado")
        return
    docker("kill", nome_, timeout=30)
    r = docker("start", nome_, timeout=60)
    if r.returncode != 0:
        raise RuntimeError(f"o contêiner do agente não reiniciou: {r.stderr.strip()[-800:]}")


class Execucoes:
    """O lado do worker de um passo: roda no contêiner do agente o que o passo pede e responde pela entrada dele."""

    def __init__(self, conteiner: str, responder: Callable[[dict], None], log: Callable[[str], None]) -> None:
        self.conteiner, self.responder, self.log = conteiner, responder, log
        self.procs: dict[str, subprocess.Popen] = {}

    def tratar(self, msg: dict) -> bool:
        if msg.get("t") == "exec":
            threading.Thread(target=self._rodar, args=(msg,), daemon=True).start()
            return True
        if msg.get("t") == "exec_kill":
            self.matar(str(msg.get("id")))
            return True
        return False

    def _rodar(self, msg: dict) -> None:
        ident = str(msg.get("id"))
        cmd = [str(c) for c in msg.get("cmd") or []]
        env = {str(k): str(v) for k, v in (msg.get("env") or {}).items() if "\n" not in str(v)}
        fd, arquivo = tempfile.mkstemp(prefix="vvb-agente-env-")
        code = 1
        try:
            with os.fdopen(fd, "w") as f:
                f.writelines(f"{k}={v}\n" for k, v in env.items())
            # setsid -w: a CLI e o que ela abrir ficam num grupo só, que o matar acha pelo arquivo do pid, e o código dela volta.
            script = f'echo $$ > {PID_DIR}/vvb-{ident}.pid; exec "$@"'
            proc = subprocess.Popen(["docker", "exec", "--env-file", arquivo, "-w", str(msg.get("cwd") or "/"), self.conteiner,
                                     "setsid", "-w", "sh", "-c", script, "sh", *cmd],
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
            self.procs[ident] = proc
            assert proc.stdout is not None
            for linha in proc.stdout:
                self.responder({"t": "exec_out", "id": ident, "l": linha})
            code = proc.wait()
        except OSError as e:
            self.responder({"t": "exec_out", "id": ident, "l": f"[agente] não rodou no contêiner do agente: {e}\n"})
        finally:
            self.procs.pop(ident, None)
            try:
                os.unlink(arquivo)
            except OSError:
                pass
            self.responder({"t": "exec_fim", "id": ident, "code": code})

    def matar(self, ident: str) -> None:
        # O kill do dash só aceita o grupo na forma "-9 -PID" (sem "--" nem "-s").
        subprocess.run(["docker", "exec", self.conteiner, "sh", "-c",
                        f'p=$(cat {PID_DIR}/vvb-{ident}.pid 2>/dev/null) && kill -9 -$p'],
                       capture_output=True, timeout=30)
        if (proc := self.procs.get(ident)) is not None:
            try:
                proc.kill()
            except OSError:
                pass

    def encerrar(self) -> None:
        for ident in list(self.procs):
            self.matar(ident)
