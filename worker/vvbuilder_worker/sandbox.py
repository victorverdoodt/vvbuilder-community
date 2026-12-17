"""Sandbox dos passos que rodam código que o worker não escreveu: o agente (plano, código, correção, análise) e o código
do repositório nos gates e nas evidências (testes, a aplicação, os cenários, as capturas).

Cada job tem um contêiner próprio, irmão do worker, criado pelo Docker da máquina com a mesma imagem:

- só a pasta do job (/data/work/job-<id>) montada; nada dos outros jobs nem dos outros clientes;
- nenhum segredo: as chaves dos modelos ficam no worker e o agente fala com eles pelo portão (gateway.py), com um
  token que só vale para este job; o tenant entra com um access token curto num arquivo (VVPOST_SERVICE_TOKEN_FILE),
  renovado pelo worker; sem docker.sock, sem token do GitHub, sem as credenciais do VVCloud;
- rede interna só do job, sem rota para fora, ligada só ao contêiner de rede do worker (VVBUILDER_SANDBOX_ATTACH): a
  saída é o portão, com a lista de hosts, e um job não alcança o sandbox de outro; o Control Plane e o IdP do tenant
  chegam pelo loopback do sandbox (VVBUILDER_SANDBOX_FORWARD). Sem ATTACH (ou sem endereço livre para mais uma rede),
  todos dividem a rede interna vvbuilder-sandbox;
- usuário sem privilégio, sem capabilities, no-new-privileges, raiz só leitura, limite de memória, CPU e processos e,
  com VVBUILDER_SANDBOX_RUNTIME=runsc, o gVisor no lugar do runc.

O passo inteiro roda lá dentro (inside.py), com o mesmo código de sempre, e volta por uma linha JSON por evento
(log, artefato, execução do agente, resultado). Antes de cada passo o contêiner reinicia: nada que o agente deixou
rodando sobrevive para o gate. Depois de cada passo o worker refaz o .git/config e apaga os hooks antes de usar o
git com o token (sanitize_git).

VVBUILDER_SANDBOX: docker (exige o sandbox; sem Docker o passo falha), processo (o comportamento antigo, sem
isolamento, só com as chaves fora do ambiente) ou auto (docker quando dá, senão processo com aviso).
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
from typing import Any, Callable

from . import agente_remoto, ajuste, caderno, clis, config_cli, entrada, filtro_saida, gateway, login_cli, mecanismos, ponte, preparo, vagas, web, workspace
from .util import Cancelled, Pausado, arquivo_de_cancelamento, arquivo_de_pausa, cancelled

MODE = os.environ.get("VVBUILDER_SANDBOX", "auto").strip().lower()
STEPS = {"plan", "code", "fix", "analyze", "critique", "gates", "evidence", "oracle", "conversa"}
DATA = os.environ.get("WORKER_DATA", "/data")
IMAGE = os.environ.get("VVBUILDER_SANDBOX_IMAGE") or os.environ.get("VVBUILDER_WORKER_IMAGE") or "vvbuilder-worker:dev"
NETWORK = "vvbuilder-sandbox"
ATTACH = os.environ.get("VVBUILDER_SANDBOX_ATTACH", "")
VOLUME = os.environ.get("VVBUILDER_SANDBOX_VOLUME", "")
DATA_HOST = os.environ.get("VVBUILDER_SANDBOX_DATA_HOST", "")
GATEWAY_HOST = os.environ.get("VVBUILDER_SANDBOX_GATEWAY_HOST", "")
FORWARD = os.environ.get("VVBUILDER_SANDBOX_FORWARD", "")
RUNTIME = os.environ.get("VVBUILDER_SANDBOX_RUNTIME", "")
MEMORY = os.environ.get("VVBUILDER_SANDBOX_MEMORY", "6g")
CPUS = os.environ.get("VVBUILDER_SANDBOX_CPUS", "2")
PIDS = "2048"
# Limites por passo: "plan,code,fix,analyze,critique=1.5g/0.5;gates,evidence,oracle=4g/2" (memória/CPUs). O passo que
# não aparece usa MEMORY e CPUS. Com a variável, o contêiner do job troca de limite antes de cada passo (docker update):
# o agente, que só espera o modelo, ocupa pouco, e os gates (build, testes, emulador) ficam com o resto.
LIMITES = os.environ.get("VVBUILDER_SANDBOX_LIMITES", "")
# Os passos que só leem e escrevem texto (o agente esperando o modelo, sem emulador nem testes pesados) ficam, sem
# VVBUILDER_SANDBOX_LIMITES para eles, com LEVE (2g; "0" desliga), nunca acima de MEMORY: reservar 6 GB
# para uma critique serializava a máquina atrás do code de um item pesado com ela quase ociosa.
LEVE = "2g"
PASSOS_LEVES = ("plan", "analyze", "critique")
IDLE_S = 1800
# O passo cabe no agente com as continuações por tempo (agents.CONTINUACOES_TEMPO): 1800 s por execução, (1 + N)
# execuções e 10 min para o resto do passo. VVBUILDER_STEP_TIMEOUT_S fixa outro valor.
AGENTE_TIMEOUT_S = 1800
STEP_TIMEOUT_S = int(os.environ.get("VVBUILDER_STEP_TIMEOUT_S")
                     or AGENTE_TIMEOUT_S * 3 + 600)
# A pausa para atualizar o worker (drenagem.py): o passo que não parou sozinho em tanto tempo (um processo que não passa
# pelo run() do util) tem o contêiner parado, e volta para a fila do começo.
PAUSA_GRACA_S = 90
# O cancelamento grava o aviso (util.arquivo_de_cancelamento) e espera o passo parar a CLI e registrar a execução (o custo
# da frente cancelada, teste de aceite de 14/12) antes de parar o contêiner.
CANCEL_GRACA_S = 20
WORKER = os.environ.get("WORKER_NAME", "worker")
LABEL = "vvbuilder.sandbox"

# O que nunca entra no ambiente de um processo filho (agente, testes, aplicação): credenciais do worker, do tenant,
# do VVCloud e das CLIs. As chaves das CLIs viram o token do job (gateway.sandbox_env).
_SECRET = re.compile(r"(SECRET|TOKEN|PASSWORD|API_KEY|PRIVATE)", re.I)

_last_use: dict[int, float] = {}
# Os jobs com passo rodando agora (quantos): o gc_loop nunca colhe o sandbox deles, por mais que o passo dure.
_em_uso: dict[int, int] = {}
_lock = threading.Lock()
_mode: str | None = None
_why = ""


def docker(*args: str, timeout: float = 120, input: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout, input=input)


def mode() -> str:
    """docker ou processo, decidido uma vez: o Docker responde, a rede do sandbox existe e a pasta do job é montável."""
    global _mode, _why
    if _mode is not None:
        return _mode
    if MODE == "processo":
        _mode, _why = "processo", "VVBUILDER_SANDBOX=processo"
        return _mode
    problem = ""
    if shutil.which("docker") is None:
        problem = "sem o cliente docker"
    elif not (VOLUME or DATA_HOST):
        problem = "sem VVBUILDER_SANDBOX_VOLUME (o volume do /data do worker) nem VVBUILDER_SANDBOX_DATA_HOST"
    else:
        try:
            if docker("version", "--format", "{{.Server.Version}}", timeout=20).returncode != 0:
                problem = "o Docker da máquina não respondeu (o socket está montado?)"
            elif ATTACH and docker("inspect", ATTACH, timeout=20).returncode != 0:
                problem = f"o contêiner {ATTACH} (VVBUILDER_SANDBOX_ATTACH) não existe"
            elif not ATTACH and docker("network", "inspect", NETWORK, timeout=20).returncode != 0:
                problem = f"a rede {NETWORK} não existe"
        except (OSError, subprocess.TimeoutExpired) as e:
            problem = f"docker: {e}"
    if not problem:
        _mode, _why = "docker", ("contêiner e rede por job" if ATTACH else f"contêiner por job na rede {NETWORK}") + (f", runtime {RUNTIME}" if RUNTIME else "")
    elif MODE == "docker":
        raise RuntimeError(f"VVBUILDER_SANDBOX=docker, mas {problem}")
    else:
        _mode, _why = "processo", f"sem sandbox: {problem}"
    return _mode


def describe() -> str:
    mode()
    return _why


def _limites() -> dict[str, tuple[str, str]]:
    out: dict[str, tuple[str, str]] = {}
    if LEVE.strip() not in ("", "0"):
        leve = LEVE.strip() if bytes_de(LEVE) < bytes_de(MEMORY) else MEMORY
        out = {p: (leve, CPUS) for p in PASSOS_LEVES}
    for parte in LIMITES.split(";"):
        passos, _, valor = parte.partition("=")
        mem, _, cpus = valor.partition("/")
        for p in passos.split(","):
            if p.strip() and (mem.strip() or cpus.strip()):
                out[p.strip()] = (mem.strip() or MEMORY, cpus.strip() or CPUS)
    return out



def limites(step: str | None, job_id: int | None = None) -> tuple[str, str]:
    """(memória, CPUs) do sandbox no passo: VVBUILDER_SANDBOX_LIMITES, senão VVBUILDER_SANDBOX_MEMORY e _CPUS. O job de
    um item que declara memória (recursos.memoria, definir_memoria) ganha pelo menos ela, até o que a máquina comporta."""
    memory, cpus = _POR_PASSO.get(step or "", (MEMORY, CPUS))
    pede = _memoria_job.get(job_id) if job_id is not None and step in PASSOS_DA_MEMORIA else None
    if pede and pede * 1024 * 1024 > bytes_de(memory):
        memory = f"{pede}m"
    # Com VVBUILDER_AJUSTE=aplicar (ou o job do projeto com o regulador), os CPUs são os que o ajuste aprendeu do passo
    # (ajuste.py); senão, os de cima.
    return memory, ajuste.cpus_do_passo(step, cpus, job_id)


# Os passos que rodam o código do item ganham a memória dele; plan, analyze e critique ficam com a do passo (não reservam
# a memória pesada nem esperam a de outro item). Igual a recursos.PASSOS_DA_MEMORIA no orquestrador.
PASSOS_DA_MEMORIA = frozenset(x.strip() for x in (os.environ.get("VVBUILDER_PASSOS_DA_MEMORIA") or "code,fix,gates,evidence,oracle").split(",") if x.strip())

# Job -> MB que o item do projeto pede (o orquestrador manda em memoria_mb), já limitado ao que a máquina comporta.
_memoria_job: dict[int, int] = {}


def definir_memoria(job_id: int, memoria_mb: int | None, comporta_mb: int | None = None) -> int | None:
    """Guarda a memória que o job pede; devolve a que ele vai ter (None: a do passo)."""
    if not memoria_mb:
        _memoria_job.pop(job_id, None)
        return None
    mb = min(int(memoria_mb), comporta_mb) if comporta_mb else int(memoria_mb)
    _memoria_job[job_id] = mb
    return mb


def bytes_de(mem: str) -> int:
    """"1.5g", "512m", "6g" (o formato do docker) em bytes."""
    m = re.fullmatch(r"\s*([\d.]+)\s*([kmgt]?)b?\s*", mem.lower())
    if not m:
        raise ValueError(f"memória inválida: {mem}")
    return int(float(m.group(1)) * 1024 ** " kmgt".index(m.group(2) or " "))


# Depois de bytes_de, que o _limites usa.
_POR_PASSO = _limites()


def _cpus_float(cpus: str) -> float:
    try:
        return float(cpus)
    except ValueError:
        return 0.0


def isolated(step: str) -> bool:
    return step in STEPS and mode() == "docker"


def name(job_id: int) -> str:
    return f"vvb-sbx-{re.sub(r'[^a-z0-9-]', '-', WORKER.lower())[:30]}-{job_id}"


def job_dir(job_id: int) -> str:
    return f"{DATA}/work/job-{job_id}"


# O build pronto num caminho gravável e fixo, igual em todo passo do job e no preparo (VVBUILDER_BUILD_CACHE): o
# CMakeCache.txt e os marcadores guardam caminhos absolutos, e a build feita no preparo em /build-cache/<nome> segue
# valendo copiada para o mesmo caminho no job (preparo.semear). No job, é work/job-<id>/.build-cache: sai com a pasta.
BUILD_CACHE = "/build-cache"


def build_cache_dir(job_id: int) -> str:
    return f"{job_dir(job_id)}/.build-cache"


def token_file(job_id: int) -> str:
    return os.path.join(job_dir(job_id), ".vvbuilder", "tenant-token")


def gateway_base() -> str:
    return f"http://{GATEWAY_HOST or '127.0.0.1'}:{gateway.PORT}"


# ---------------------------------------------------------------- ambiente sem segredos

def clean_env(env: dict[str, str]) -> dict[str, str]:
    return {k: v for k, v in env.items() if not _SECRET.search(k) and not k.startswith("VVCLOUD_")}


def process_env(job_id: int | None) -> dict[str, str]:
    """O ambiente dos filhos no modo processo: o do worker sem segredos, com o token do job no lugar das chaves."""
    env = clean_env(dict(os.environ))
    if job_id is not None:
        env.update(gateway.sandbox_env(job_id, f"http://127.0.0.1:{gateway.PORT}"))
    return env


# ---------------------------------------------------------------- token do tenant para o MCP e os gates

def write_tenant_token(job_id: int, token: str) -> str:
    path = token_file(job_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.write(token)
    os.replace(tmp, path)
    return path


class TokenRefresher:
    """Mantém o access token do tenant no arquivo do job enquanto o passo roda (o token do Keycloak dura minutos)."""

    def __init__(self, job_id: int, get_token: Callable[[], str] | None):
        self.job_id, self.get_token = job_id, get_token
        self._stop = threading.Event()
        if get_token is not None:
            write_tenant_token(job_id, get_token())
            threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self) -> None:
        while not self._stop.wait(60):
            try:
                write_tenant_token(self.job_id, self.get_token())  # type: ignore[misc]
            except Exception as e:
                print(f"[sandbox] token do tenant não renovado: {e}", flush=True)

    def stop(self) -> None:
        self._stop.set()


# ---------------------------------------------------------------- o contêiner do job

def _env_args(job_id: int, repo: str | None = None, cad: str | None = None) -> list[str]:
    base = gateway_base()
    # O token do job como senha do proxy: o portão sabe de que job é a saída que ele recusou (gateway.refused_since).
    proxy = gateway.proxy_url(base, job_id)
    jd = job_dir(job_id)
    no_proxy = f"localhost,127.0.0.1,::1,.localhost,.test,.example,.invalid,{GATEWAY_HOST or '127.0.0.1'}"
    env = {
        "VVBUILDER_INSIDE_SANDBOX": "1",
        "HOME": f"{jd}/.home",
        # O Java lê o user.home do passwd, não o HOME: sem isto o Ghidra tenta gravar em /home/worker (só leitura).
        "XDG_CONFIG_HOME": f"{jd}/.home/.config",
        "XDG_CACHE_HOME": f"{jd}/.home/.cache",
        "TMPDIR": f"{jd}/.tmp",
        "VVBUILDER_BUILD_CACHE": BUILD_CACHE,
        "WORKER_DATA": DATA,
        "WORKER_NAME": WORKER,
        "VVBUILDER_ARCH": os.environ.get("VVBUILDER_ARCH", ""),
        "WORKER_PUBLIC_HOST": name(job_id),
        # Na máquina pareada com a ponte do tenant (ponte.py), o localhost:8080 do sandbox vai à ponte.
        "VVBUILDER_SANDBOX_FORWARD": ponte.forward() if ponte.ligada() else FORWARD,
        "TENANT_ENABLED": os.environ.get("TENANT_ENABLED", "true"),
        "HTTP_PROXY": proxy, "HTTPS_PROXY": proxy, "http_proxy": proxy, "https_proxy": proxy,
        # Os nomes reservados para teste (.test, .example, .invalid, .localhost) não saem pelo proxy: com
        # NODE_USE_ENV_PROXY, o fetch dos testes para https://storage.test ia ao portão e escapava do MSW (job #186).
        "NO_PROXY": no_proxy, "no_proxy": no_proxy,
        "NODE_USE_ENV_PROXY": "1",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "DISABLE_AUTOUPDATER": "1", "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
        # Os navegadores do Playwright numa pasta do job (playwright_browsers): a raiz é só leitura e o
        # `playwright install` dos gates trava a pasta antes de ver que o navegador já está lá.
        "PLAYWRIGHT_BROWSERS_PATH": f"{jd}/.pw-browsers",
        # O MCP visao só lê PNG desta pasta (visao_mcp.py).
        "VVBUILDER_VISAO_RAIZ": jd,
        **gateway.sandbox_env(job_id, base),
        # As contas a mais das CLIs (login_cli.py), montadas em /vvbuilder-contas/<id>: só os ids e as CLIs.
        **login_cli.sandbox_env(),
        # A pasta de configuração própria da pessoa para as CLIs (config_cli.py), montada só para leitura.
        **config_cli.sandbox_env(),
    }
    if os.environ.get("TENANT_ENABLED", "true").lower() == "true":
        if ponte.ligada():
            env["TENANT_PONTE"] = "true"  # o runner do Control Plane fica no servidor e não alcança a aplicação daqui
        env.update({"TENANT_CP_URL": os.environ.get("TENANT_CP_URL", ""), "TENANT_TOKEN_FILE": token_file(job_id),
                    "VVPOST_SERVICE_CONTROL_PLANE": os.environ.get("VVPOST_SERVICE_CONTROL_PLANE", ""),
                    "VVPOST_SERVICE_TOKEN_FILE": token_file(job_id)})
    if _ws(job_id, repo):  # os caches, os navegadores e o banco do repositório (workspace.py)
        env.update(workspace.env(repo or ""))
    if entrada.pasta_repo(repo):
        env["VVBUILDER_ENTRADA"] = entrada.SANDBOX_DIR
    if cad:
        env["VVBUILDER_CADERNO"] = caderno.SANDBOX_DIR
    if repo and preparo.existe(repo):
        env["VVBUILDER_PREPARO"] = preparo.SANDBOX_DIR
    if repo:
        env["VVBUILDER_VAGAS"] = vagas.SANDBOX_DIR
    # O token da API de exemplo (demo-api) não é segredo de cliente: os gates do exemplo precisam dele.
    if os.environ.get("DEMO_API_TOKEN"):
        env["DEMO_API_TOKEN"] = os.environ["DEMO_API_TOKEN"]
    out: list[str] = []
    for k, v in env.items():
        out += ["-e", f"{k}={v}"]
    return out


def monta(sub: str, dst: str, readonly: bool = False) -> list[str]:
    """Uma pasta de <WORKER_DATA>/<sub> no contêiner, pelo volume do worker ou pelo caminho dele no host."""
    ro = ",readonly" if readonly else ""
    if VOLUME:
        return ["--mount", f"type=volume,src={VOLUME},dst={dst},volume-subpath={sub}{ro}"]
    return ["--mount", f"type=bind,src={DATA_HOST.rstrip('/')}/{sub},dst={dst}{ro}"]


def _mount_args(job_id: int, repo: str | None = None, cad: str | None = None) -> list[str]:
    jd = job_dir(job_id)
    if VOLUME:
        args = ["--mount", f"type=volume,src={VOLUME},dst={jd},volume-subpath=work/job-{job_id}"]
    else:
        args = ["--mount", f"type=bind,src={DATA_HOST.rstrip('/')}/work/job-{job_id},dst={jd}"]
    args += monta(f"work/job-{job_id}/.build-cache", BUILD_CACHE)
    # A entrada do repositório (entrada.py), só para leitura: a ROM do usuário não muda e não sai dali.
    if entrada.pasta_repo(repo):
        sub = f"entrada/{entrada.nome(repo or '')}"
        if VOLUME:
            args += ["--mount", f"type=volume,src={VOLUME},dst={entrada.SANDBOX_DIR},volume-subpath={sub},readonly"]
        else:
            args += ["--mount", f"type=bind,src={DATA_HOST.rstrip('/')}/{sub},dst={entrada.SANDBOX_DIR},readonly"]
    # O caderno do item (caderno.py), para leitura e escrita: passa de uma tentativa do item para a próxima.
    if cad:
        if VOLUME:
            args += ["--mount", f"type=volume,src={VOLUME},dst={caderno.SANDBOX_DIR},volume-subpath={cad}"]
        else:
            args += ["--mount", f"type=bind,src={DATA_HOST.rstrip('/')}/{cad},dst={caderno.SANDBOX_DIR}"]
    # As vagas dos grupos de teste entre os jobs do worker (vagas.py, test.grupos[].maximo_no_worker).
    if repo and vagas.garantir(DATA, repo):
        args += monta(vagas.sub(repo), vagas.SANDBOX_DIR)
    # O preparo do repositório (preparo.py): o que a principal gerou, só leitura, e o cache de compilação dos agentes.
    if repo and preparo.existe(repo):
        args += monta(preparo.sub_pronto(repo), preparo.SANDBOX_DIR, readonly=True)
        args += monta(preparo.sub_agentes(repo), preparo.CCACHE_AGENTES)
    if _ws(job_id, repo):
        args += monta(workspace.sub(repo or ""), workspace.pasta(repo or ""))
    # O login das CLIs (login_cli.py): a pasta do usuário no HOME do sandbox, sem o worker ler o que tem nela.
    return args + login_cli.montagens(f"{jd}/.home") + config_cli.montagens()


def _ws(job_id: int, repo: str | None, log: Callable[[str], None] | None = None) -> bool:
    return workspace.ligado(repo, f"{job_dir(job_id)}/repo", log)


def job_network(job_id: int, log: Callable[[str], None]) -> str:
    """A rede só do job: interna, com o contêiner de rede do worker (portão, tenant, runner) e o sandbox."""
    if not ATTACH:
        return NETWORK
    net = name(job_id)
    if docker("network", "inspect", net, timeout=20).returncode != 0:
        r = docker("network", "create", "--internal", "--label", f"{LABEL}={WORKER}", net, timeout=60)
        if r.returncode != 0:
            log(f"[sandbox] rede própria do job não criada ({r.stderr.strip()[-300:]}); usando a rede comum {NETWORK}")
            return NETWORK
    attached = docker("network", "inspect", "-f", "{{range .Containers}}{{.Name}} {{end}}", net, timeout=20).stdout.split()
    ident = docker("inspect", "-f", "{{.Name}}", ATTACH, timeout=20).stdout.strip().lstrip("/")
    if ident not in attached:
        r = docker("network", "connect", *(["--alias", GATEWAY_HOST] if GATEWAY_HOST else []), net, ATTACH, timeout=60)
        if r.returncode != 0:
            raise RuntimeError(f"não liguei {ATTACH} à rede do job: {r.stderr.strip()[-300:]}")
    return net


PW_BROWSERS = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "/opt/pw-browsers")


def playwright_browsers(job_id: int, dest: str | None = None) -> str:
    """A pasta de navegadores do Playwright do job: gravável e com um link para cada navegador da imagem.

    No sandbox a raiz é só leitura, e o `playwright install chromium` dos gates (acme-web, job #184) cria
    um __dirlock na pasta dos navegadores antes de conferir o que já está instalado: em /opt/pw-browsers dava "EROFS:
    read-only file system". Aqui ele trava a pasta do job, acha a mesma versão já instalada pelo link e não baixa nada;
    outra versão do Playwright baixa para a pasta do job, pelo portão."""
    dest = dest or os.path.join(job_dir(job_id), ".pw-browsers")
    os.makedirs(dest, exist_ok=True)
    try:
        entries = os.listdir(PW_BROWSERS)
    except OSError:
        return dest
    for e in entries:
        link = os.path.join(dest, e)
        if e.startswith(".") or os.path.lexists(link):
            continue
        os.symlink(os.path.join(PW_BROWSERS, e), link)
    return dest


def run_args(job_id: int, network: str = NETWORK, repo: str | None = None, step: str | None = None, cad: str | None = None) -> list[str]:
    memory, cpus = limites(step, job_id)
    args = ["run", "-d", "--init", "--name", name(job_id), "--network", network, "--network-alias", name(job_id),
            "--label", f"{LABEL}={WORKER}", "--label", f"vvbuilder.job={job_id}",
            "--user", "10002:10002", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--read-only", "--tmpfs", "/tmp:rw,exec,nosuid,size=512m",
            "--memory", memory, "--cpus", cpus, "--pids-limit", PIDS, "--workdir", job_dir(job_id)]
    if RUNTIME:
        args += ["--runtime", RUNTIME]
    return args + _mount_args(job_id, repo, cad) + _env_args(job_id, repo, cad) + [IMAGE, "python3", "-P", "-s", "-m", "vvbuilder_worker.sandbox_init"]


def ensure(job_id: int, log: Callable[[str], None], repo: str | None = None, step: str | None = None, cad: str | None = None) -> str:
    """O contêiner do job, de pé e com os processos zerados (reinício a cada passo)."""
    n = name(job_id)
    jd = job_dir(job_id)
    for d in (jd, f"{jd}/.home", f"{jd}/.tmp", f"{jd}/.vvbuilder", build_cache_dir(job_id)):
        os.makedirs(d, exist_ok=True)
    login_cli.preparar_home(f"{jd}/.home")
    playwright_browsers(job_id)
    state = docker("inspect", "-f", "{{.State.Status}}", n, timeout=30)
    if state.returncode != 0 and _ws(job_id, repo, log):
        playwright_browsers(job_id, f"{workspace.pasta(repo or '')}/pw-browsers")
        log(f"[sandbox] {n}: ambiente do workspace {workspace.pasta(repo or '')} (caches, navegadores e banco ficam entre os jobs)")
    if state.returncode != 0:
        r = docker(*run_args(job_id, job_network(job_id, log), repo, step, cad), timeout=180)
        if r.returncode != 0:
            raise RuntimeError(f"sandbox do job não subiu: {r.stderr.strip()[-800:]}")
        log(f"[sandbox] {n}: contêiner do job criado ({_why})")
    else:
        # Reinicia: o que o agente deixou rodando (um servidor, um processo escondido) não chega ao passo seguinte.
        docker("kill", n, timeout=30)
        if _POR_PASSO or job_id in _memoria_job or ajuste.aplicando(job_id):
            memory, cpus = limites(step, job_id)
            # A troca, aqui, entre o kill e o start: com os processos parados, baixar a memória não esbarra no que está em uso.
            u = docker("update", "--memory", memory, "--memory-swap", str(2 * bytes_de(memory)), "--cpus", cpus, n, timeout=30)
            if u.returncode != 0:
                log(f"[sandbox] {n}: limites do passo {step} não aplicados ({u.stderr.strip()[-200:]}); segue com os anteriores")
        r = docker("start", n, timeout=60)
        if r.returncode != 0:
            raise RuntimeError(f"sandbox do job não reiniciou: {r.stderr.strip()[-800:]}")
    # A CLI roda no contêiner do agente (agente_remoto.py), que abre os MCPs daqui pela ponte (ponte_mcp.py).
    _com_agente[job_id] = agente_remoto.ligado(repo)
    if _com_agente[job_id]:
        _agente(job_id, log, repo, step, cad)
    elif step in ("plan", "code", "fix", "analyze", "critique", "conversa"):
        log(f"[sandbox] sem a imagem do agente ({agente_remoto.imagem_de(IMAGE)}): a CLI roda no "
            "sandbox, com o código do worker à vista (vvpost/docs/decisoes/0001-onde-roda-cada-mcp.md)")
    with _lock:
        _last_use[job_id] = time.time()
    return n


_com_agente: dict[int, bool] = {}


def _agente(job_id: int, log: Callable[[str], None], repo: str | None, step: str | None, cad: str | None) -> None:
    """O contêiner do agente do job (agente_remoto.py): a mesma pasta e a mesma rede, sem o código do worker nem dos MCPs."""
    from . import mcps
    img = agente_remoto.imagem(repo)
    agente_remoto.verificar_imagem(docker, img, mcps.CATALOGO)
    label = ["--label", f"{LABEL}={WORKER}", "--label", f"vvbuilder.job={job_id}"]
    args = agente_remoto.run_args(agente_remoto.nome(job_id, name(job_id)), img, job_network(job_id, log), label,
                                  limites(step, job_id), PIDS, job_dir(job_id), _mount_args(job_id, repo, cad), RUNTIME)
    agente_remoto.garantir(docker, agente_remoto.nome(job_id, name(job_id)), args, log)


def remove(job_id: int) -> None:
    from . import extensoes
    extensoes.no_esquecer(job_id)
    docker("rm", "-f", name(job_id), agente_remoto.nome(job_id, name(job_id)), timeout=60)
    _drop_network(name(job_id))
    gateway.revoke(job_id)
    with _lock:
        _last_use.pop(job_id, None)


def cleanup_on_boot() -> int:
    """Os sandboxes da vida anterior do worker: os tokens deles morreram com o processo, então saem todos."""
    r = docker("ps", "-aq", "--filter", f"label={LABEL}={WORKER}", timeout=30)
    ids = [i for i in r.stdout.split() if i]
    if ids:
        docker("rm", "-f", *ids, timeout=120)
    nets = docker("network", "ls", "-q", "--filter", f"label={LABEL}={WORKER}", timeout=30).stdout.split()
    for net in nets:
        _drop_network(net)
    return len(ids)


def _drop_network(net: str) -> None:
    if ATTACH and docker("network", "inspect", net, timeout=20).returncode == 0:
        docker("network", "disconnect", "-f", net, ATTACH, timeout=60)
        docker("network", "rm", net, timeout=60)


def ociosos(now: float) -> list[int]:
    """Os sandboxes parados há mais de IDLE_S, sem passo rodando (chamar com _lock)."""
    return [j for j, t in _last_use.items() if now - t > IDLE_S and j not in _em_uso]


def de_pe() -> list[int]:
    """Os jobs com sandbox nesta máquina (vão no heartbeat; o orquestrador devolve os que terminaram)."""
    with _lock:
        return sorted(_last_use)


def em_uso() -> set[int]:
    """Os jobs com passo rodando no sandbox agora (a faxina do disco não apaga a pasta deles)."""
    with _lock:
        return {j for j, n in _em_uso.items() if n > 0}


def encerrar(jobs: list) -> list[int]:
    """Tira o sandbox dos jobs que o orquestrador diz terminados, menos o de um job com passo rodando agora."""
    feitos = []
    for j in jobs:
        try:
            job_id = int(j)
        except (TypeError, ValueError):
            continue
        with _lock:
            if job_id not in _last_use or job_id in _em_uso:
                continue
        try:
            remove(job_id)
            feitos.append(job_id)
        except Exception as e:
            print(f"[sandbox] não removi o sandbox do job {job_id}: {e}", flush=True)
    return feitos


def gc_loop() -> None:
    """Sandbox parado há mais de IDLE_S sai (a pasta do job fica; o próximo passo cria outro)."""
    while True:
        time.sleep(60)
        now = time.time()
        if int(now) // 60 % 60 == 0:  # uma vez por hora, a pasta de workspace que nenhum job usa há DIAS dias
            for n in workspace.faxina(now):
                print(f"[sandbox] workspace {n}: sem job há {workspace.DIAS} dias, removido", flush=True)
        with _lock:
            idle = ociosos(now)
        for job_id in idle:
            with _lock:
                if job_id in _em_uso:  # um passo começou desde a lista
                    continue
            try:
                remove(job_id)
            except Exception as e:
                print(f"[sandbox] não removi o sandbox do job {job_id}: {e}", flush=True)


# ---------------------------------------------------------------- o passo lá dentro

def run_step(task: dict, log: Callable[[str], None], upload: Callable[[str, str, str], None], report: Callable[[dict], None],
             tenant_token: Callable[[], str] | None) -> dict:
    """Roda o passo no sandbox do job e devolve o resultado. Cancelamento e tempo esgotado matam o contêiner."""
    job_id = int(task["job"]["id"])
    with _lock:
        _em_uso[job_id] = _em_uso.get(job_id, 0) + 1
    try:
        return _run_step(job_id, task, log, upload, report, tenant_token)
    finally:
        with _lock:
            if _em_uso.get(job_id, 0) <= 1:
                _em_uso.pop(job_id, None)
            else:
                _em_uso[job_id] -= 1
            _last_use[job_id] = time.time()


def linha_do_protocolo(line: str, nonce: str) -> tuple[str, dict | None]:
    """Separa a mensagem do protocolo (inside.emit) do que veio antes dela na mesma linha: um aviso sem fim de linha do
    stderr, que chega pelo mesmo cano, colava no começo e o resultado do passo se perdia (job #301). Devolve (o texto
    antes, a mensagem) ou (a linha, None) quando não há mensagem com o nonce."""
    marca = '{"n": "' + nonce + '"'
    i = line.find(marca)
    if i < 0:
        return line, None
    try:
        msg = json.loads(line[i:])
    except ValueError:
        return line, None
    if not isinstance(msg, dict) or msg.get("n") != nonce:
        return line, None
    return line[:i], msg


def medida(amostras: list[tuple[float, float, float]], cpus: float, segundos: float, amostrador=None,
           fila: dict | None = None) -> dict | None:
    """O que o passo usou, para a curva tempo × núcleos do orquestrador (curvas.py): os núcleos dados, o p90 e o máximo de
    CPU lidos, o pico de memória, a CPU da máquina e a fila no despacho. Sem amostras, None (nada a medir)."""
    if not amostras or not cpus:
        return None
    usos = sorted(a[0] for a in amostras)
    return {"cpus": cpus, "segundos": round(segundos, 1), "uso_p90": round(usos[min(len(usos) - 1, int(0.9 * len(usos)))], 2),
            "uso_max": round(usos[-1], 2), "mem_pico_mb": round(max(a[1] for a in amostras)), "amostras": len(amostras),
            "cpus_maquina": os.cpu_count(),
            **({"ocupacao": round(amostrador.ocupacao, 2)} if amostrador is not None and amostrador.ocupacao is not None else {}),
            # A série no tempo, para a forja (orchestrator/app/forja.py) atribuir CPU, memória, disco e GPU a cada ferramenta.
            **({"serie": [list(x) for x in amostrador.serie]} if amostrador is not None and getattr(amostrador, "serie", None) else {}),
            **({"na_fila": bool(fila.get("na_fila")), "fila_s": fila.get("fila_s")} if isinstance(fila, dict) else {})}


def _run_step(job_id: int, task: dict, log: Callable[[str], None], upload: Callable[[str, str, str], None],
              report: Callable[[dict], None], tenant_token: Callable[[], str] | None) -> dict:
    # O caderno do item (caderno.py) já existe na máquina antes de o contêiner o montar.
    cad = caderno.sub(task) if caderno.pasta(task) else None
    ajuste.definir_job(job_id, task.get("ajuste"))
    n = ensure(job_id, log, (task.get("repo") or {}).get("name") or task["job"].get("repo"), task.get("step"), cad)
    refresher = TokenRefresher(job_id, tenant_token)
    cpus = _cpus_float(limites(task.get("step"), job_id)[1])
    amostrador = ajuste.Amostrador(n, job_id, cpus).iniciar() if ajuste.ligado() and cpus else None
    nonce = secrets.token_hex(16)
    # A conta de forma direta (login_cli.ambiente_da_conta): o ambiente dela vai no pedido, e o sandbox alcança os hosts dela.
    amb, hosts_conta = login_cli.ambiente_da_conta(login_cli.conta_da_tarefa(task))
    if hosts_conta:
        gateway.liberar(job_id, hosts_conta, somar=True)
    payload = json.dumps({"nonce": nonce, "task": task, "agente_remoto": _com_agente.get(job_id, False), "ambiente_conta": amb})
    filtro = mecanismos.ligado(task, "filtro_saida")
    if filtro:
        filtro_saida.ligar(job_id)
    started = time.time()
    # -P e -s: nem a pasta atual nem o site do usuário (o HOME do job) entram no sys.path do passo.
    proc = subprocess.Popen(["docker", "exec", "-i", "-w", "/", n, "python3", "-P", "-s", "-m", "vvbuilder_worker.inside"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    outcome: dict[str, Any] = {}
    remoto = _com_agente.get(job_id, False)
    escrita = threading.Lock()

    def responder(msg: dict) -> None:
        try:
            with escrita:
                assert proc.stdin is not None
                proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
                proc.stdin.flush()
        except (OSError, ValueError):
            pass

    execucoes = agente_remoto.Execucoes(agente_remoto.nome(job_id, n), responder, log) if remoto else None

    def writer() -> None:
        try:
            with escrita:
                assert proc.stdin is not None
                proc.stdin.write(payload + "\n")
                proc.stdin.flush()
                if not remoto:  # com o agente em outro contêiner, a entrada leva a saída da CLI de volta ao passo
                    proc.stdin.close()
        except OSError:
            pass

    def reader() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.rstrip("\n")
            prefixo, msg = linha_do_protocolo(line, nonce)
            if prefixo.strip():
                log(f"[sandbox] {prefixo}")
            if msg is None:
                continue
            kind = msg.get("t")
            if kind == "log":
                log(str(msg.get("line", "")))
            elif kind == "upload":
                upload(str(msg["name"]), str(msg["kind"]), str(msg["content"]))
            elif kind == "agent_run":
                report(msg.get("run") or {})
            elif execucoes is not None and execucoes.tratar(msg):
                pass
            elif kind in ("result", "error", "cancelled", "pausado") and not outcome:
                outcome.update(msg)

    threading.Thread(target=writer, daemon=True).start()
    t = threading.Thread(target=reader, daemon=True)
    t.start()
    teto = clis.teto_do_passo(task, STEP_TIMEOUT_S)  # a CLI conduzida (o relay) ganha o teto dela
    deadline = time.monotonic() + teto
    stopped = None
    pausa_desde = None
    cancel_desde = None
    aviso_cancel = arquivo_de_cancelamento(job_id)
    _apagar(aviso_cancel)  # o de um cancelamento antigo do mesmo job (retomado depois)
    try:
        while proc.poll() is None:
            if pausa_desde is None and os.path.exists(arquivo_de_pausa(job_id)):
                pausa_desde = time.monotonic()
            if cancelled() and cancel_desde is None:
                cancel_desde = avisar_cancelamento(aviso_cancel)
            if cancel_desde is not None and time.monotonic() - cancel_desde > CANCEL_GRACA_S:
                stopped = "cancelado"
            elif time.monotonic() > deadline:
                stopped = f"tempo esgotado ({teto} s)"
            elif pausa_desde is not None and time.monotonic() - pausa_desde > PAUSA_GRACA_S:
                stopped = "pausado"
            if stopped:
                docker("kill", n, timeout=30)
                log(f"[sandbox] {stopped}: o contêiner do job foi parado")
                break
            time.sleep(0.3)
        proc.wait(30)
        t.join(10)
    finally:
        _apagar(aviso_cancel)
        if execucoes is not None:
            execucoes.encerrar()
        try:
            proc.stdin.close()  # type: ignore[union-attr]
        except OSError:
            pass
        refresher.stop()
        amostras = amostrador.parar() if amostrador else []
        corte = filtro_saida.desligar(job_id) if filtro else None
        with _lock:
            _last_use[job_id] = time.time()
    if amostras and not stopped:
        try:
            host = {**ajuste.carga.medir(), **({"ocupacao": amostrador.ocupacao} if amostrador and amostrador.ocupacao is not None else {})}
            ajuste.registrar(task.get("step") or "", amostras, cpus, task.get("fila"), host=host, log=log)
        except Exception as e:  # medir nunca derruba o passo
            log(f"[ajuste] não registrei o passo: {e}")
    if stopped == "cancelado" or cancel_desde is not None or outcome.get("t") == "cancelled":
        raise Cancelled("o job foi cancelado")
    if stopped == "pausado" or outcome.get("t") == "pausado":
        e = Pausado("o worker vai ser atualizado")
        e.session = outcome.get("sessao") if outcome.get("t") == "pausado" else None
        raise e
    if outcome.get("t") == "result":
        value = outcome.get("value") or {}
        if isinstance(value, dict) and (m := medida(amostras, cpus, time.time() - started, amostrador, task.get("fila"))):
            value["medida"] = m
        if isinstance(value, dict) and corte is not None:
            value["filtro_saida"] = corte
        if isinstance(value, dict) and (lidas := web.lidas_desde(job_id, started)):
            # O que o agente leu da internet neste passo (mecanismo "web"): fica no registro do job.
            value["web"] = lidas
        if task.get("step") == "gates" and not value.get("ok") and (hosts := gateway.refused_since(job_id, started)):
            # O teste ou a aplicação tentou sair para um host que o sandbox bloqueia: o Fixer não tem o que corrigir no
            # código (no job #186 ele mexeu no vite.config.ts do cliente para contornar).
            raise RuntimeError(f"infraestrutura: os gates falharam depois de o sandbox bloquear a saída para {', '.join(hosts)} "
                               "(fora de VVBUILDER_EGRESS_ALLOW). Libere o host no worker, ou simule-o nos testes, e retome o "
                               "job; o Fixer não roda.")
        return value
    if outcome.get("t") == "error":
        raise RuntimeError(str(outcome.get("message") or "o passo falhou no sandbox"))
    raise RuntimeError(stopped or f"o sandbox saiu com {proc.returncode} sem devolver o resultado")


# ---------------------------------------------------------------- o .git que volta do sandbox

def sanitize_git(repo: str, origin_url: str) -> None:
    """O agente pode escrever no .git dentro do sandbox. Antes de o worker usar o git (com o token do GitHub), o que
    executa código ou muda o destino sai: hooks, config (refeita com a origem que o worker conhece), atributos,
    alternates e config por worktree. Refs, índice, objetos e o merge em andamento ficam."""
    gd = os.path.join(repo, ".git")
    if not os.path.isdir(gd):
        return
    hooks = os.path.join(gd, "hooks")
    if os.path.isdir(hooks):
        shutil.rmtree(hooks, ignore_errors=True)
        os.makedirs(hooks, exist_ok=True)
    for rel in ("info/attributes", "objects/info/alternates", "objects/info/http-alternates", "config.worktree", "commondir"):
        p = os.path.join(gd, rel)
        if os.path.lexists(p):
            os.remove(p)
    with open(os.path.join(gd, "config"), "w", encoding="utf-8") as f:
        f.write("[core]\n\trepositoryformatversion = 0\n\tfilemode = true\n\tbare = false\n\tlogallrefupdates = true\n"
                f"[remote \"origin\"]\n\turl = {origin_url}\n\tfetch = +refs/heads/*:refs/remotes/origin/*\n")


def avisar_cancelamento(caminho: str) -> float:
    """Grava o aviso de cancelamento que o passo lê dentro do contêiner; devolve quando (para o prazo de CANCEL_GRACA_S)."""
    try:
        os.makedirs(os.path.dirname(caminho), exist_ok=True)
        with open(caminho, "w") as f:
            f.write("cancelado\n")
    except OSError:
        return time.monotonic() - CANCEL_GRACA_S - 1  # sem o aviso, para o contêiner na hora, como antes
    return time.monotonic()


def _apagar(caminho: str) -> None:
    try:
        os.remove(caminho)
    except OSError:
        pass
