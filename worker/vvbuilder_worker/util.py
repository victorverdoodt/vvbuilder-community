"""Utilitários do worker: HTTP com JSON (só stdlib), subprocessos com a saída ao vivo e o log em lote."""

from __future__ import annotations

import json
import os
import signal
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable


class HttpError(Exception):
    def __init__(self, status: int, body: str, url: str):
        super().__init__(f"HTTP {status} em {url}: {body[:500]}")
        self.status = status
        self.body = body


def http_json(method: str, url: str, body: Any = None, headers: dict[str, str] | None = None, timeout: float = 30, form: dict[str, str] | None = None,
              context: ssl.SSLContext | None = None) -> Any:
    data: bytes | None = None
    h = {"Accept": "application/json", **(headers or {})}
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        h["Content-Type"] = "application/x-www-form-urlencoded"
    elif body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=context) as res:
            raw = res.read().decode() if res.status != 204 else ""
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        raise HttpError(e.code, e.read().decode(errors="replace"), url) from None


class Cancelled(Exception):
    """O job foi cancelado no painel: o processo do passo foi parado."""


_current = threading.local()


def onde_falhou(url: str, erro: BaseException) -> str:
    """Para quem lê o log do worker: o host, o IP que ele resolveu agora, a porta e o erro de uma chamada que não chegou
    ao orquestrador. Separa recusa (nada ouvindo naquele instante), tempo esgotado, DNS e TLS. Sem usuário, senha nem
    query da URL: só esquema, host e porta."""
    import socket

    partes = urllib.parse.urlsplit(url)
    host = partes.hostname or "?"
    porta = partes.port or (443 if partes.scheme == "https" else 80)
    try:
        ips = sorted({info[4][0] for info in socket.getaddrinfo(host, porta, proto=socket.IPPROTO_TCP)})
        ip = ",".join(ips) or "?"
    except OSError as e:
        ip = f"sem DNS ({e.__class__.__name__})"
    causa = getattr(erro, "reason", erro)
    numero = getattr(causa, "errno", None)
    return (f"{partes.scheme}://{host}:{porta} ip={ip} erro={causa.__class__.__name__}"
            + (f" errno={numero}" if numero is not None else "") + f": {causa}")


def watch_cancel(event: threading.Event | None) -> None:
    """Liga o cancelamento do passo que roda nesta thread a run(): quando o evento acende, o processo para."""
    _current.cancel = event


def cancelled() -> bool:
    event = getattr(_current, "cancel", None)
    return bool(event and event.is_set()) or bool(_cancel_arquivo and os.path.exists(_cancel_arquivo))


# Dentro do sandbox, o cancelamento chega por arquivo (o worker grava, o passo lê), como a pausa: o passo para a CLI e
# registra a execução (o custo) antes de o contêiner morrer. Um só passo por processo, então vale para todas as threads.
_cancel_arquivo: str | None = None


def arquivo_de_cancelamento(job_id: int) -> str:
    return f"{os.environ.get('WORKER_DATA', '/data')}/work/job-{job_id}/CANCELAR"


def watch_cancel_arquivo(path: str | None) -> None:
    global _cancel_arquivo
    _cancel_arquivo = path


class Pausado(Exception):
    """O worker vai ser atualizado (drenagem com pausa, drenagem.py): o processo do passo parou e o passo volta para a
    fila sem gastar tentativa. session: a sessão do agente que estava rodando, para o passo continuar dela."""
    session: str | None = None


def arquivo_de_pausa(job_id: int) -> str:
    """O aviso de pausa de um job: na pasta dele, que o sandbox também monta (o worker grava, o passo lê)."""
    return f"{os.environ.get('WORKER_DATA', '/data')}/work/job-{job_id}/PAUSAR"


def watch_pause(path: str | None) -> None:
    """Liga a pausa do passo que roda nesta thread a run(): quando o arquivo aparece, o processo para (Pausado)."""
    _current.pausa = path


def pausa_pedida() -> bool:
    path = getattr(_current, "pausa", None)
    return bool(path and os.path.exists(path))


def use_retomada(sessao: str | None) -> None:
    """A sessão do agente em que o passo pausado estava (o orquestrador a devolve no _retomar do passo)."""
    _current.retomada = sessao


def tomar_retomada() -> str | None:
    """A sessão a retomar, uma vez só: a primeira execução do agente no passo continua dela."""
    sessao = getattr(_current, "retomada", None)
    _current.retomada = None
    return sessao


class TaskLog:
    """Junta as linhas de um passo e manda para o orquestrador em lotes (a cada 1 s ou 100 linhas).

    Com ping, manda um lote vazio a cada 3 s mesmo sem linhas: a resposta diz se o job foi cancelado (cancel acende)."""

    def __init__(self, send: Callable[[list[str]], Any], ping: bool = False):
        self._send = send
        self._ping = ping
        self._quiet = 0
        self.cancel = threading.Event()
        # O passo deixou de ser deste worker (lease vencido, outro pegou): para como no cancelamento.
        self.lost = False
        # As notas do gerente que chegam na resposta do ping (notas_gerente.py), com o passo rodando.
        self.ao_notas: Callable[[list], Any] | None = None
        self._lines: list[str] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def __call__(self, line: str) -> None:
        from .observe import sem_token  # o token de job do portão não vai para o log do job
        line = sem_token(line.rstrip("\n"))
        print(line, flush=True)
        with self._lock:
            self._lines.append(line[:4000])
            full = len(self._lines) >= 100
        if full:
            self.flush()

    def flush(self, ping: bool = False) -> None:
        with self._lock:
            lines, self._lines = self._lines, []
        if lines or ping:
            try:
                res = self._send(lines)
                if isinstance(res, dict) and res.get("cancelled"):
                    self.cancel.set()
                if isinstance(res, dict) and res.get("lost"):
                    self.lost = True
                    self.cancel.set()
                if isinstance(res, dict) and res.get("notas_gerente") and self.ao_notas is not None:
                    self.ao_notas(res["notas_gerente"])
            except Exception as e:  # o log nunca derruba o passo
                print(f"[worker] falha ao enviar log: {e}", flush=True)

    def _loop(self) -> None:
        while not self._stop.wait(1.0):
            self._quiet = (self._quiet + 1) % 3
            self.flush(ping=self._ping and self._quiet == 0)

    def close(self) -> None:
        self._stop.set()
        self.flush()


# ---------------------------------------------------------------- VVCloud do cliente do passo

_cloud = threading.local()


def use_cloud(client: dict | None) -> None:
    """O cliente do passo, da resposta do claim. Nos passos de release, deploy, documentação e versão de app ele traz as
    credenciais do VVCloud dele, e só elas valem (nada cai no .env: o cliente sem chave da documentação não publica no
    bucket de outro). Sem cliente, as VVCLOUD_* do .env do worker (o VVBuilder de um cliente só). Cada faixa roda um
    passo por vez na própria thread."""
    _cloud.client = client


def cloud(name: str, default: str = "") -> str:
    """Uma VVCLOUD_* do cliente do passo (ou do .env, sem cliente). VVCLOUD_CA_FILE é sempre da máquina."""
    client = getattr(_cloud, "client", None)
    creds = (client or {}).get("vvcloud")
    v = os.environ.get(name) if creds is None or name == "VVCLOUD_CA_FILE" else creds.get(name)
    return (v or "").strip() or default


def cloud_origin() -> str:
    client = getattr(_cloud, "client", None)
    return f"no cadastro do cliente {client['name']} no VVBuilder" if client and client.get("vvcloud") is not None else "no .env do worker"


_job = threading.local()


def use_job(job_id: int | None) -> None:
    """O job do passo que roda nesta thread: o token dele no portão das chaves entra no ambiente dos filhos."""
    _job.id = job_id


def child_env() -> dict[str, str]:
    """O ambiente dos processos filhos (agente, testes, a aplicação em teste) sem segredo nenhum: nem as credenciais do
    VVCloud, do tenant e do worker, nem as chaves das CLIs, que viram o token do job no portão (sandbox.py, gateway.py).
    Dentro do sandbox o ambiente já nasce assim."""
    if os.environ.get("VVBUILDER_INSIDE_SANDBOX"):
        return dict(os.environ)
    from . import sandbox
    return sandbox.process_env(getattr(_job, "id", None))


def contexto_da_thread() -> Callable[[], None]:
    """O que o passo desta thread liga (cancelamento, pausa, job, cliente do VVCloud), para religar numa thread filha: os
    grupos de teste em paralelo (steps.testes_por_grupo) rodam no pool, onde nada disso existe."""
    cancel, pausa = getattr(_current, "cancel", None), getattr(_current, "pausa", None)
    job, client = getattr(_job, "id", None), getattr(_cloud, "client", None)

    def aplicar() -> None:
        watch_cancel(cancel)
        watch_pause(pausa)
        use_job(job)
        use_cloud(client)
    return aplicar


class LimitReached(RuntimeError):
    """O agente passou do teto de turnos ou de custo do passo (budget.py no orquestrador): a mensagem começa com "limite:"."""


class Recusado(RuntimeError):
    """O provedor recusou as chamadas da CLI enquanto ela rodava (a cota acabou): o recusa do run parou o processo."""


def run(cmd: list[str], cwd: str, log: Callable[[str], None], env: dict[str, str | None] | None = None, timeout: float = 900, prefix: str = "",
        on_line: Callable[[str], list[str]] | None = None, stop: Callable[[], str | None] | None = None,
        recusa: Callable[[str], str | None] | None = None, agente: bool = False) -> tuple[int, str]:
    """Roda o comando com a saída ao vivo no log. Devolve o código de saída e o fim da saída. on_line, quando vem,
    lê cada linha e diz o que vai para o log no lugar dela (o stream-json do Claude Code vira texto e ferramentas).
    stop, quando vem, é conferido enquanto o comando roda: devolvendo um motivo, o processo para e sai LimitReached.
    recusa, quando vem, lê cada linha crua: devolvendo um motivo (a cota do provedor acabou), o processo para na hora e sai
    Recusado, em vez de a CLI repetir em silêncio até o tempo do passo."""
    log(f"$ {' '.join(_shown(c) for c in cmd[:12])}{' …' if len(cmd) > 12 else ''}")
    if cancelled():
        raise Cancelled("o job foi cancelado")
    if pausa_pedida():
        raise Pausado("o worker vai ser atualizado")
    # A CLI do agente, com o contêiner do agente separado (agente_remoto.py), roda lá pelo worker.
    from . import agente_remoto
    # None numa variável tira ela do ambiente (o login da CLI, login_cli.py, sem as chaves nem o portão).
    ambiente = {k: v for k, v in {**child_env(), **(env or {})}.items() if v is not None}
    if agente and agente_remoto.remoto():
        proc: Any = agente_remoto.Processo(cmd, cwd, ambiente)
    else:
        # Grupo de processos próprio: parar o passo para também o que o agente abriu (servidor MCP, testes, a aplicação).
        proc = subprocess.Popen(cmd, cwd=cwd, env=ambiente, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, bufsize=1, start_new_session=True)
    tail: list[str] = []
    deadline = time.monotonic() + timeout
    recusado: list[str] = []

    def reader() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            tail.append(line.rstrip("\n"))
            if recusa is not None and not recusado:
                try:
                    if motivo := recusa(line):
                        recusado.append(motivo)
                except Exception:  # noqa: BLE001 - o vigia só ajuda; com defeito, o comando segue
                    pass
            if len(tail) > 400:
                del tail[:100]
            if on_line is None:
                log(prefix + line)
            else:
                for shown in on_line(line):
                    log(prefix + shown)

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    stopped = False
    pausado = False
    limit = None
    while proc.poll() is None:
        if recusado:
            _kill(proc)
            log(f"[worker] {recusado[0]}: processo parado")
            break
        if stop is not None and (limit := stop()):
            _kill(proc)
            log(f"[worker] {limit}: processo parado")
            break
        if time.monotonic() > deadline:
            _kill(proc)
            log(f"[worker] tempo esgotado ({int(timeout)} s)")
            break
        if cancelled():
            _kill(proc)
            log("[worker] job cancelado no painel: processo parado")
            stopped = True
            break
        if pausa_pedida():
            _kill(proc)
            log("[worker] o worker vai ser atualizado: processo parado, o passo volta para a fila de onde parou")
            pausado = True
            break
        time.sleep(0.2)
    t.join(timeout=5)
    code = proc.wait()
    if stopped:
        raise Cancelled("o job foi cancelado")
    if pausado:
        raise Pausado("o worker vai ser atualizado")
    if limit:
        raise LimitReached(limit)
    if recusado:
        raise Recusado(recusado[0])
    return code, "\n".join(tail)


def _kill(proc: Any) -> None:
    if hasattr(proc, "matar"):
        proc.matar()
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        proc.kill()


def _shown(arg: str) -> str:
    arg = arg.replace("\n", " ")
    return arg if len(arg) <= 80 else arg[:77] + "…"
