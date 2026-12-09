"""O ambiente por workspace (`"sandbox": "workspace"` no vvbuilder.json): no modo local
(uma pessoa, uma máquina, sem tenant), o que é caro de montar e não muda de um job para o outro fica de pé na máquina,
numa pasta do repositório (<WORKER_DATA>/workspace/<repo>), e cada job continua com a pasta dele e o contêiner dele:

    caches       os downloads das dependências (npm, Yarn, pnpm, pip, uv, NuGet, Go, Gradle, Maven, Cargo) e o
                 XDG_CACHE_HOME, no lugar do HOME de cada job, que começava vazio e baixava tudo de novo
    navegadores  a pasta do Playwright, com o que a imagem traz e o que um `playwright install` baixou
    banco        o cluster do Postgres do `services`: criado uma vez e ligado nos gates, com o banco da rodada recriado
                 do zero (o initdb sai de cada rodada); com outro job usando o cluster, a rodada usa um descartável
    espelho      um espelho Git da principal, que o clone de cada job usa como referência (só o que falta vem da rede)

O que fica de pé são arquivos: os processos saem com o reinício do contêiner antes de cada passo, como sempre, e o
banco é desligado no fim dos gates. Dependências instaladas na pasta do job (node_modules, .venv) seguem por job: o
que volta mais rápido é o download, do cache.

O padrão segue um sandbox por job (`"sandbox": "job"`). Com o tenant ligado (vários clientes na mesma máquina) a opção é
recusada com aviso no log e o job roda por job: a pasta é dividida entre os jobs do repositório, sem isolamento entre
eles. A pasta sai na faxina quando nenhum job a usa há DIAS dias; IDLE_S do sandbox não mexe nela.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import secrets
import shutil
import subprocess
import time
from typing import Callable

DATA = os.environ.get("WORKER_DATA", "/data")
DIAS = 14
ARQUIVO = "vvbuilder.json"
MARCA = ".usado"
# Dentro do sandbox, o caminho da pasta do workspace (o mesmo de fora: a montagem usa o mesmo caminho).
ENV = "VVBUILDER_WORKSPACE"


def local() -> bool:
    return os.environ.get("TENANT_ENABLED", "true").strip().lower() != "true"


def nome(repo: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "-", repo or "")[:100] or "repo"


def sub(repo: str) -> str:
    return f"workspace/{nome(repo)}"


def pasta(repo: str) -> str:
    return f"{DATA}/{sub(repo)}"


def pedido(repo_dir: str | None) -> bool:
    """O vvbuilder.json da pasta do job pede o ambiente por workspace. Lido aqui, sem o manifest inteiro: um erro nele
    sai nos gates, não na subida do contêiner."""
    if not repo_dir:
        return False
    try:
        with open(os.path.join(repo_dir, ARQUIVO), encoding="utf-8") as f:
            return json.load(f).get("sandbox") == "workspace"
    except (OSError, ValueError, AttributeError):
        return False


def ligado(repo: str | None, repo_dir: str | None, log: Callable[[str], None] | None = None) -> bool:
    """O job usa a pasta do workspace: pedida no vvbuilder.json e o worker no modo local."""
    if not repo or not pedido(repo_dir):
        return False
    if not local():
        if log:
            log('[sandbox] "sandbox": "workspace" vale só no modo local (TENANT_ENABLED=false): este job usa o sandbox por job')
        return False
    garantir(repo)
    return True


def garantir(repo: str) -> str:
    p = pasta(repo)
    for d in ("cache", "pw-browsers", "pg"):
        os.makedirs(os.path.join(p, d), exist_ok=True)
    with open(os.path.join(p, MARCA), "w") as f:
        f.write(str(int(time.time())))
    return p


def env(repo: str) -> dict[str, str]:
    """Os caches das ferramentas na pasta do workspace (no lugar do HOME do job)."""
    c = f"{pasta(repo)}/cache"
    return {
        ENV: pasta(repo),
        "XDG_CACHE_HOME": c,
        "npm_config_cache": f"{c}/npm", "YARN_CACHE_FOLDER": f"{c}/yarn", "npm_config_store_dir": f"{c}/pnpm",
        "PIP_CACHE_DIR": f"{c}/pip", "UV_CACHE_DIR": f"{c}/uv",
        "NUGET_PACKAGES": f"{c}/nuget", "GOMODCACHE": f"{c}/go-mod", "GOCACHE": f"{c}/go-build",
        "GRADLE_USER_HOME": f"{c}/gradle", "MAVEN_OPTS": f"-Dmaven.repo.local={c}/m2", "CARGO_HOME": f"{c}/cargo",
        "PLAYWRIGHT_BROWSERS_PATH": f"{pasta(repo)}/pw-browsers",
    }


def faxina(agora: float | None = None) -> list[str]:
    """As pastas de workspace sem job há mais de DIAS dias saem (a próxima vez que o repositório pedir, nasce outra)."""
    agora = agora or time.time()
    raiz = f"{DATA}/workspace"
    saiu = []
    for n in sorted(os.listdir(raiz)) if os.path.isdir(raiz) else []:
        p = os.path.join(raiz, n)
        try:
            usado = os.path.getmtime(os.path.join(p, MARCA))
        except OSError:
            usado = os.path.getmtime(p)
        if agora - usado > DIAS * 86400 and not _banco_em_uso(p):
            shutil.rmtree(p, ignore_errors=True)
            saiu.append(n)
    return saiu


# ---------------------------------------------------------------- o espelho Git (fora do sandbox, no worker)

def espelho(repo: str, url: str, git: Callable[..., str], cfg: dict) -> str | None:
    """O espelho da principal do repositório, atualizado: o clone do job o usa como referência. Falhou: None (o clone
    segue sem ele, como sempre)."""
    destino = f"{pasta(repo)}/espelho.git"
    try:
        if not os.path.isdir(destino):
            git(["clone", "-q", "--mirror", url, destino], pasta(repo), cfg)
        else:
            git(["fetch", "-q", "--prune", "origin"], destino, cfg)
        return destino
    except Exception as e:  # o espelho é atalho: sem ele o job clona da origem
        print(f"[workspace] {repo}: espelho não atualizado ({str(e)[-200:]}); o clone segue sem ele", flush=True)
        return None


# ---------------------------------------------------------------- o banco que fica (dentro do sandbox, nos gates)

def _banco_em_uso(p: str) -> bool:
    try:
        with open(os.path.join(p, "pg", "trava"), "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(f, fcntl.LOCK_UN)
        return False
    except OSError:
        return True


class BancoDoWorkspace:
    """O cluster do Postgres na pasta do workspace: initdb uma vez, pg_ctl start a cada gates, o banco da rodada
    recriado do zero e o cluster desligado no fim. Só um gates por vez usa o cluster (trava); `tomar` diz se pegou."""

    def __init__(self, raiz: str, database: str, pg_bin: str, porta: int, log: Callable[[str], None]):
        self.dir = os.path.join(raiz, "pg")
        self.data = os.path.join(self.dir, "data")
        self.database, self.bin, self.port, self.log = database, pg_bin, porta, log
        self._trava = None
        self.password = ""

    def tomar(self) -> bool:
        os.makedirs(self.dir, exist_ok=True)
        f = open(os.path.join(self.dir, "trava"), "a")
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            return False
        self._trava = f
        return True

    def start(self, run: Callable[[list[str], dict | None], None]) -> None:
        inicio = time.time()
        senha = os.path.join(self.dir, "senha")
        novo = not os.path.isdir(self.data)
        if novo:
            shutil.rmtree(self.data, ignore_errors=True)
            fd = os.open(senha, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(secrets.token_urlsafe(18))
            run([os.path.join(self.bin, "initdb"), "-D", self.data, "-U", "postgres", "--pwfile", senha, "-A", "scram-sha-256",
                 "-E", "UTF8", "--locale", "C"], None)
        with open(senha, encoding="utf-8") as f:
            self.password = f.read().strip()
        # Um cluster que ficou de pé (o contêiner parou no meio dos gates) sai antes: o postmaster.pid velho trava o start.
        subprocess.run([os.path.join(self.bin, "pg_ctl"), "-D", self.data, "-m", "immediate", "stop"], capture_output=True)
        pid = os.path.join(self.data, "postmaster.pid")
        if os.path.exists(pid):
            os.remove(pid)
        opts = f"-p {self.port} -k {self.dir} -c listen_addresses=127.0.0.1 -c fsync=off -c full_page_writes=off"
        run([os.path.join(self.bin, "pg_ctl"), "-D", self.data, "-o", opts, "-l", os.path.join(self.dir, "pg.log"), "-w", "start"], None)
        pg = {"PGPASSWORD": self.password}
        run([os.path.join(self.bin, "dropdb"), "-h", "127.0.0.1", "-p", str(self.port), "-U", "postgres", "--if-exists", "--force",
             self.database], pg)
        run([os.path.join(self.bin, "createdb"), "-h", "127.0.0.1", "-p", str(self.port), "-U", "postgres", self.database], pg)
        self.log(f"[gates] Postgres do workspace na porta {self.port} (banco {self.database} recriado; "
                 f"{'cluster novo' if novo else 'cluster reaproveitado'}) em {time.time() - inicio:.1f} s")

    def stop(self) -> None:
        subprocess.run([os.path.join(self.bin, "pg_ctl"), "-D", self.data, "-m", "fast", "stop"], capture_output=True)
        if self._trava is not None:
            fcntl.flock(self._trava, fcntl.LOCK_UN)
            self._trava.close()
            self._trava = None
