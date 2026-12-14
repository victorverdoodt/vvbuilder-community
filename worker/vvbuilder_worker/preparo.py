"""O preparo do repositório: o que é caro e não muda de um job para o outro sai do job e fica pronto na máquina.

O caso é o DW3: cada tentativa de item recompilava a recomp e refazia a análise do Ghidra, e por isso reservava 8 GB.
O repositório declara no vvbuilder.json o que preparar, a partir da branch principal:

    "preparar": [{"nome": "ghidra", "command": ["tools/ghidra/analisar.sh"], "depende": ["tools/ghidra/**"],
                  "timeoutSeconds": 3600},
                 {"nome": "build", "command": ["make", "-j4"], "depende": ["src/**", "Makefile"]}],
    "ccache": true

Antes de um passo do job no sandbox, o worker (fora do sandbox, com o token) atualiza uma cópia da principal em
<WORKER_DATA>/preparo/<repo>/fonte e, para cada item cuja chave mudou, roda o comando num contêiner próprio: sem rede,
com a fonte em /fonte, a saída em /saida (VVBUILDER_PREPARO_SAIDA), a entrada (ROM e BIOS) só leitura e os preparos
anteriores em /preparo. A chave junta o item, a imagem, a entrada e os arquivos do `depende` (sem `depende`, o commit
da principal). Com "ferramentas" no item (globs absolutos de arquivos da imagem, como
"/opt/ghidra/Ghidra/application.properties"), esses arquivos entram no lugar do nome da imagem. O que sai vira uma geração nova e o nome passa a apontar para ela de uma vez: um passo que já lia a
geração anterior não perde os arquivos (as velhas saem depois de GUARDA_H horas).

Nos passos do job, /preparo/<nome> é só leitura: o agente não muda o que os gates leem, e o comando que prepara vem
da principal, nunca da branch do job. Falhou: o passo segue sem aquele preparo (como antes), e a mesma chave não é
tentada de novo.

`ccache: true` liga o cache de compilação, com o mesmo formato nas três pontas (o armazenamento "file:" do ccache):
o preparo grava em /preparo/ccache (o confiável); os agentes leem dele e gravam no próprio, em /ccache; os gates leem
só o confiável (CCACHE_REMOTE_ONLY), porque o dos agentes passou pela mão do agente. A build precisa chamar o
ccache: o CMAKE_C_COMPILER_LAUNCHER e o CMAKE_CXX_COMPILER_LAUNCHER já vêm definidos.

O CCACHE_BASEDIR padrão é a pasta da fonte de cada ponta (/fonte no preparo, a pasta do repositório no job), com
CCACHE_NOHASHDIR e CCACHE_SLOPPINESS=locale nas duas pontas: o que está dentro da fonte casa entre o preparo e os gates,
mesmo com o locale diferente entre os sandboxes. `"debug": true` no ccache grava o .ccache-input-text de cada compilação
(em <geração>/.ccache-debug no preparo e em $TMPDIR/ccache-debug nos gates) para comparar as chaves. `ccache: {"basedir": "/build-cache"}` usa um só
para as três pontas (o ccache aceita uma pasta só), para a build feita em /build-cache/<nome> no preparo e no job. "/" é
recusado no manifesto: o ccache não reescreve caminho nenhum com ele.
Nos gates, o worker zera a estatística antes e registra a taxa de acerto no fim (estatistica_ccache).

Todo passo do job e todo preparo têm /build-cache gravável (VVBUILDER_BUILD_CACHE). No preparo, /build-cache/<nome> é a
própria saída (a mesma pasta de /saida); no job, é uma pasta do job. Com `"semear": true` no item (ou
"/build-cache/<nome>"), o worker copia a geração pronta para /build-cache/<nome> do job antes do passo, se ainda não
existir: a build feita no preparo nesse caminho volta a valer no job sem refazer (o CMakeCache guarda o caminho).

`"bloqueia": false` no item (o de otimização: cache, build que só acelera) tira a chave nova da frente do passo: o
preparo roda em segundo plano, numa cópia própria da principal e numa das FUNDO vagas, e o passo segue com a geração
anterior (ou sem nenhuma) até a nova ficar pronta. O padrão (true) espera, como antes. Item que depende de um item
que não bloqueia lê a geração que estiver pronta na hora.
"""

from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
from typing import Callable

from . import entrada

DATA = os.environ.get("WORKER_DATA", "/data")
DIR = os.path.join(DATA, "preparo")
SANDBOX_DIR = "/preparo"
CCACHE_AGENTES = "/ccache"
MEMORIA = "4g"
CPUS = "2"
GUARDA_H = 6.0
PASSOS_AGENTE = ("plan", "code", "fix", "analyze", "critique", "conversa")
PASSOS_GATES = ("gates", "evidence", "oracle")
Log = Callable[[str], None]

# Os preparos em segundo plano ("bloqueia": false): vagas próprias, e (repo, nome) -> geração em andamento.
FUNDO = 1
_vagas_fundo = threading.BoundedSemaphore(FUNDO)
_fundo: dict[tuple[str, str], str] = {}
_locks: dict[str, threading.Lock] = {}
_locks_lock = threading.Lock()
# Desde que o worker subiu: vai no heartbeat (painel).
totais = {"preparados": 0, "reaproveitados": 0, "falhas": 0, "segundos": 0.0}


def nome(repo: str) -> str:
    return entrada.nome(repo)


def sub(repo: str) -> str:
    return f"preparo/{nome(repo)}"


def sub_pronto(repo: str) -> str:
    return f"{sub(repo)}/pronto"


def sub_agentes(repo: str) -> str:
    return f"{sub(repo)}/ccache-agentes"


def pasta(repo: str) -> str:
    return os.path.join(DATA, sub(repo))


def existe(repo: str) -> bool:
    """O repositório tem preparo nesta máquina (o sandbox monta /preparo e /ccache)."""
    return os.path.isdir(os.path.join(DATA, sub_pronto(repo)))


def _lock(repo: str) -> threading.Lock:
    with _locks_lock:
        return _locks.setdefault(repo, threading.Lock())


def chave(fonte: str, item: dict, entrada_dir: str | None) -> str:
    from . import cache_gates
    h = hashlib.sha256()
    # "bloqueia" diz quando o passo espera, não o que se prepara: ligar ou desligar não refaz o preparo.
    h.update(json.dumps({k: v for k, v in item["raw"].items() if k != "bloqueia"}, sort_keys=True).encode())
    ferramentas = item["raw"].get("ferramentas") if isinstance(item.get("raw"), dict) else None
    if isinstance(ferramentas, list) and ferramentas:
        # O item diz de que arquivos da imagem o preparo depende (a versão do Ghidra, a do loader): a imagem nova do
        # VVBuilder, com as mesmas ferramentas, não refaz o preparo (4,5 min no primeiro passo de cada item do DW3).
        h.update(_ferramentas(ferramentas).encode())
    else:
        h.update((os.environ.get("VVBUILDER_SANDBOX_IMAGE") or os.environ.get("VVBUILDER_WORKER_IMAGE") or "").encode())
    for i in cache_gates._entrada(entrada_dir):
        h.update(i.encode())
    if item.get("depende"):
        for rel in cache_gates._arquivos(fonte, [str(p) for p in item["depende"]]):
            h.update(f"\0{rel}\0{cache_gates._sha_arquivo(os.path.join(fonte, rel))}".encode())
    else:
        h.update(subprocess.run(["git", "rev-parse", "HEAD"], cwd=fonte, capture_output=True, text=True).stdout.strip().encode())
    return h.hexdigest()


def _ferramentas(padroes: list) -> str:
    """A impressão dos arquivos da imagem que o item declara em "ferramentas" (globs absolutos): caminho e sha de cada
    um. A imagem do sandbox é a do worker, então o worker lê os da própria imagem. Padrão que não acha nada entra como
    ausente, para a chave mudar quando a ferramenta aparece ou some."""
    from . import cache_gates
    partes = []
    for p in sorted(str(x) for x in padroes if isinstance(x, str) and x.startswith("/")):
        achados = sorted(glob.glob(p, recursive=True))
        arquivos = [a for a in achados if os.path.isfile(a)][:200]
        partes.append(f"{p}\0" + ("\0".join(f"{a}={cache_gates._sha_arquivo(a)}" for a in arquivos) if arquivos else "(ausente)"))
    return "\n".join(partes)


def _meta(base: str, n: str) -> dict:
    try:
        with open(os.path.join(base, f".{n}.json"), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _grava_meta(base: str, n: str, data: dict) -> None:
    tmp = os.path.join(base, f".{n}.json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, os.path.join(base, f".{n}.json"))


# main.py liga: (task) -> token novo do repositório do passo (GET /tasks/<id>/repo-token), ou None.
renovar_token: Callable[[dict], str | None] | None = None
_CREDENCIAL = ("could not read Username", "Authentication failed", "Invalid username or token", "returned error: 401",
               "returned error: 403")


def _recusa_de_credencial(erro: str) -> bool:
    return any(x in erro for x in _CREDENCIAL)


def _git_com_token(args: list[str], cwd: str, task: dict, log: Log, antes_de_repetir: Callable[[], None] | None = None) -> None:
    """Um git que fala com o remoto; recusado por credencial, pede um token novo uma vez e repete."""
    from . import steps
    cfg = task["repo"]
    try:
        steps.git(args, cwd, cfg)
    except RuntimeError as e:
        # O token do claim venceu durante a espera pelo lock (outro passo preparando o repositório; job 420): pede outro.
        if not (renovar_token and _recusa_de_credencial(str(e)) and (novo := renovar_token(task))):
            raise
        cfg["token"] = novo
        log(f"[preparo] o token do repositório venceu na espera; renovado, e o git {args[0]} de novo")
        if antes_de_repetir:
            antes_de_repetir()
        steps.git(args, cwd, cfg)


def _fonte(task: dict, log: Log) -> str:
    """A cópia da principal do worker, atualizada com o token: o agente nunca a toca."""
    from . import sandbox, steps
    cfg = task["repo"]
    url = steps.bench_repo(cfg) if cfg["kind"] == "bench" else cfg["clone_url"] if cfg["kind"] not in ("local", "vvpost") else f"{DATA}/repos/{cfg['name']}.git"
    fonte = os.path.join(pasta(cfg["name"]), "fonte")
    if not os.path.isdir(os.path.join(fonte, ".git")):
        shutil.rmtree(fonte, ignore_errors=True)
        os.makedirs(os.path.dirname(fonte), exist_ok=True)
        _git_com_token(["clone", "-q", "--branch", cfg["default_branch"], url, fonte], os.path.dirname(fonte), task, log,
                       antes_de_repetir=lambda: shutil.rmtree(fonte, ignore_errors=True))
    else:
        # O comando do preparo roda com a fonte gravável: o .git volta ao que o worker conhece antes do token.
        sandbox.sanitize_git(fonte, url)
        _git_com_token(["fetch", "-q", "origin", cfg["default_branch"]], fonte, task, log)
        steps.git(["checkout", "-q", "-f", "FETCH_HEAD"], fonte)
    steps.git(["clean", "-q", "-f", "-d", "-x"], fonte)
    return fonte


# O que o ccache põe na chave além do comando e dos arquivos e que muda entre o sandbox do preparo e o do job sem mudar
# o objeto: o locale (LANG, LC_ALL, LC_CTYPE, LC_MESSAGES só mudam as mensagens do compilador). DW3, 04/11: 3 a 4% de
# acerto nos gates com o mesmo comando em 672 de 674 unidades. A mesma lista nas duas pontas, senão a chave muda.
SLOPPINESS = "locale"
# Com ccache.debug no vvbuilder.json, onde cada ponta grava o .ccache-input-text de cada compilação.
DEBUG_PREPARO = "/saida/.ccache-debug"


def ambiente_preparo(item: dict, ccache: bool, basedir: str | None = None, debug: bool = False) -> dict[str, str]:
    env = {"HOME": "/tmp", "XDG_CONFIG_HOME": "/tmp/.config", "XDG_CACHE_HOME": "/tmp/.cache", "TMPDIR": "/tmp", "VVBUILDER_PREPARO_SAIDA": "/saida", "VVBUILDER_PREPARO": SANDBOX_DIR,
           "VVBUILDER_BUILD_CACHE": "/build-cache",
           "VVBUILDER_ENTRADA": entrada.SANDBOX_DIR, **item["step"].env}
    if ccache and shutil.which("ccache"):
        env.update({"CCACHE_DIR": "/tmp/ccache", "CCACHE_REMOTE_STORAGE": "file:/ccache-preparo", "CCACHE_REMOTE_ONLY": "true",
                    "CCACHE_BASEDIR": basedir or "/fonte", "CCACHE_NOHASHDIR": "true", "CCACHE_SLOPPINESS": SLOPPINESS,
                    "CMAKE_C_COMPILER_LAUNCHER": "ccache", "CMAKE_CXX_COMPILER_LAUNCHER": "ccache"})
        if debug:
            env.update({"CCACHE_DEBUG": "true", "CCACHE_DEBUGDIR": DEBUG_PREPARO})
    return env


def _rodar(repo: str, fonte: str, item: dict, ccache: bool, gen: str, log: Log, basedir: str | None = None,
           fonte_sub: str | None = None, debug: bool = False) -> tuple[bool, str]:
    from . import sandbox
    n = f"vvb-prep-{re.sub(r'[^a-z0-9-]', '-', sandbox.WORKER.lower())[:20]}-{nome(repo)[:30]}-{item['nome']}"[:63]
    sandbox.docker("rm", "-f", n, timeout=60)
    args = ["run", "--rm", "--init", "--name", n, "--network", "none", "--label", f"{sandbox.LABEL}={sandbox.WORKER}",
            "--user", "10002:10002", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--read-only", "--tmpfs", "/tmp:rw,exec,nosuid,size=4g", "--memory", MEMORIA, "--cpus", CPUS,
            "--pids-limit", sandbox.PIDS, "--workdir", "/fonte"]
    if sandbox.RUNTIME:
        args += ["--runtime", sandbox.RUNTIME]
    args += sandbox.monta(fonte_sub or f"{sub(repo)}/fonte", "/fonte")
    args += sandbox.monta(f"{sub_pronto(repo)}/{gen}", "/saida")
    # A saída também no caminho fixo do job (sandbox.BUILD_CACHE): a build feita ali vale copiada para o job (semear).
    args += sandbox.monta(f"{sub_pronto(repo)}/{gen}", f"{sandbox.BUILD_CACHE}/{item['nome']}")
    args += sandbox.monta(sub_pronto(repo), SANDBOX_DIR, readonly=True)
    if ccache:
        args += sandbox.monta(f"{sub_pronto(repo)}/ccache", "/ccache-preparo")
    if entrada.pasta_repo(repo):
        args += sandbox.monta(f"entrada/{entrada.nome(repo)}", entrada.SANDBOX_DIR, readonly=True)
    if item.get("baixar"):
        # Os downloads de sha fixo, feitos pelo worker (baixar.py): a compilação continua sem rede.
        from . import baixar
        if erro := baixar.garantir(os.path.join(DATA, sub(repo)), item["nome"], item["baixar"], log):
            return False, f"download: {erro}"
        args += sandbox.monta(f"{sub(repo)}/baixados/item-{item['nome']}", baixar.SANDBOX_DIR, readonly=True)
        args += ["-e", f"VVBUILDER_BAIXADOS={baixar.SANDBOX_DIR}"]
    for k, v in ambiente_preparo(item, ccache, basedir, debug).items():
        args += ["-e", f"{k}={v}"]
    args += [sandbox.IMAGE, *item["step"].command]
    log(f"[preparo] {item['nome']}: $ {' '.join(item['step'].command)[:300]}")
    try:
        r = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=item["step"].timeout)
    except subprocess.TimeoutExpired:
        sandbox.docker("rm", "-f", n, timeout=60)
        return False, f"{TRANSITORIA}tempo esgotado ({item['step'].timeout} s)"
    saida = (r.stdout + r.stderr).strip()
    for linha in saida.splitlines()[-40:]:
        log(f"[preparo] {item['nome']}: {linha[:400]}")
    if r.returncode == 0:
        return True, "ok"
    return False, (TRANSITORIA if transitoria(r.returncode, saida) else "") + f"saiu com {r.returncode}"


# A falha que não é do comando (o contêiner morto pela memória, por um sinal, pelo Docker; o disco cheio; o tempo
# esgotado): a mesma chave volta a ser tentada em RETRY_TRANSITORIA_S. A do comando, em RETRY_H horas.
TRANSITORIA = "infraestrutura: "
RETRY_TRANSITORIA_S = 600.0
RETRY_H = 6.0
_INFRA = re.compile(r"no space left on device|\bENOSPC\b|Cannot connect to the Docker daemon|OCI runtime", re.I)


def transitoria(codigo: int, saida: str) -> bool:
    """137 (SIGKILL: a memória do contêiner, o rm -f de uma troca do worker), 143 (SIGTERM), 125 (o docker run não
    subiu o contêiner) ou a saída que diz disco cheio."""
    return codigo in (125, 137, 143, -9, -15) or bool(_INFRA.search(saida[-20000:]))


def tentar_de_novo(meta: dict, agora: float | None = None) -> bool:
    """A chave que falhou volta a ser tentada: logo depois de uma falha de infraestrutura, e horas depois da do comando."""
    passou = (agora if agora is not None else time.time()) - float(meta.get("em") or 0)
    return passou >= (RETRY_TRANSITORIA_S if str(meta.get("erro") or "").startswith(TRANSITORIA) else RETRY_H * 3600)


def _troca(base: str, n: str, gen: str) -> None:
    """O nome passa a apontar para a geração nova de uma vez (link relativo, que vale dentro do contêiner)."""
    tmp = os.path.join(base, f".{n}.link")
    antiga = os.path.join(base, n)
    if os.path.islink(antiga) and os.path.isdir(os.path.join(base, os.readlink(antiga))):
        # A geração que sai marca a hora: as velhas são apagadas GUARDA_H depois de deixarem de ser a atual.
        os.utime(os.path.join(base, os.readlink(antiga)))
    if os.path.lexists(tmp):
        os.remove(tmp)
    os.symlink(gen, tmp)
    os.replace(tmp, os.path.join(base, n))


def _limpa(base: str, atuais: set[str]) -> None:
    limite = time.time() - GUARDA_H * 3600
    for e in os.listdir(base):
        p = os.path.join(base, e)
        if e.startswith("gen-") and e not in atuais and os.path.isdir(p) and os.path.getmtime(p) < limite:
            shutil.rmtree(p, ignore_errors=True)


# Quando a principal de cada repositório foi conferida por último. O job retomado (ou de um branch anterior ao preparo)
# não tem o preparo no vvbuilder.json da pasta dele: a principal é conferida de CONFERIR_S em CONFERIR_S assim mesmo.
_conferido: dict[str, float] = {}
CONFERIR_S = 600


def conferir(task: dict) -> bool:
    """O worker chama o garantir antes deste passo: já há preparo do repositório, a pasta do job o declara, ou faz
    tempo que a principal não é conferida."""
    repo = task["repo"]["name"]
    if existe(repo):
        return True
    if declarado(steps_workdir(task)):
        return True
    if time.monotonic() - _conferido.get(repo, float("-inf")) < CONFERIR_S:
        return False
    _conferido[repo] = time.monotonic()
    return declarado_na_principal(task)


def declarado_na_principal(task: dict) -> bool:
    """O vvbuilder.json da principal de agora fala em preparo? Lido pela pasta do job (um fetch da principal numa ref
    própria, sem clonar nada), para o job de um branch anterior ao preparo ganhá-lo também."""
    from . import steps
    cfg, repo_dir = task["repo"], steps_workdir(task)
    if not os.path.isdir(os.path.join(repo_dir, ".git")):
        return False
    ref = "refs/vvbuilder/principal"
    try:
        steps.git(["fetch", "-q", "origin", f"+{cfg['default_branch']}:{ref}"], repo_dir, cfg)
        data = json.loads(steps.git(["show", f"{ref}:vvbuilder.json"], repo_dir))
    except (RuntimeError, ValueError, KeyError):
        return False
    return isinstance(data, dict) and bool(data.get("preparar") or data.get("ccache") or _secao_de_extensao(data))


def _secao_de_extensao(data: dict) -> bool:
    """O vvbuilder.json traz a seção de uma extensão (extensoes.secoes; o oraculo, por exemplo)."""
    from . import extensoes
    extensoes.carregar()
    return any(data.get(k) is not None for k in extensoes.secoes)


def steps_workdir(task: dict) -> str:
    from . import steps
    return steps.workdir_path(task)


def declarado(repo_dir: str) -> bool:
    """O vvbuilder.json da pasta do job fala em preparo: só então o worker clona a principal para conferir (quem
    manda no que se prepara é sempre o da principal)."""
    try:
        with open(os.path.join(repo_dir, "vvbuilder.json"), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and bool(data.get("preparar") or data.get("ccache") or _secao_de_extensao(data))


def garantir(task: dict, log: Log) -> dict | None:
    """Antes do passo no sandbox: deixa pronto o que a principal declara em `preparar`. Devolve o que o passo usa
    ({"itens": [nomes prontos], "ccache": bool}) ou None quando o repositório não declara nada."""
    from . import manifest
    repo = task["repo"]["name"]
    with _lock(repo):
        try:
            fonte = _fonte(task, log)
        except Exception as e:
            _conferido[repo] = time.monotonic()
            if not existe(repo) and not declarado(steps_workdir(task)):
                return None  # repositório sem preparo (ou sem principal para clonar, como um local): nada a dizer
            erro = f"a principal não foi lida ({e}): o passo segue sem preparo, ccache e oráculo"
            log(f"[preparo] {erro}")
            return {"itens": [], "ccache": False, "erro": erro}
        try:
            m = manifest.load(fonte)
        except Exception as e:
            _conferido[repo] = time.monotonic()
            if not declarado(fonte) and not existe(repo):
                return None  # o vvbuilder.json inválido não fala em preparo: os gates acusam
            # À vista: o aviso vai para os eventos do job (o resultado do passo leva "avisos"), não só para o log.
            erro = f"o vvbuilder.json da principal não abriu ({e}): o passo segue sem preparo, ccache e oráculo"
            log(f"[preparo] {erro}")
            return {"itens": [], "ccache": False, "erro": erro}
        _conferido[repo] = time.monotonic()
        if not m.preparar and not m.ccache and not m.extras:
            return None
        base = os.path.join(DATA, sub_pronto(repo))
        os.makedirs(os.path.join(DATA, sub_agentes(repo)), exist_ok=True)
        if m.ccache:
            os.makedirs(os.path.join(base, "ccache"), exist_ok=True)
        prontos, atuais = [], set()
        entrada_dir = entrada.pasta_repo(repo)
        for item in m.preparar:
            n = item["nome"]
            k = chave(fonte, item, entrada_dir)
            gen = f"gen-{k[:16]}"
            meta = _meta(base, n)
            if meta.get("chave") == k and meta.get("ok") and os.path.isdir(os.path.join(base, gen)):
                totais["reaproveitados"] += 1
                prontos.append(n)
                atuais.add(gen)
                continue
            if meta.get("chave") == k and not meta.get("ok") and not tentar_de_novo(meta):
                log(f"[preparo] {n}: falhou com esta mesma chave ({meta.get('erro')}); o passo segue sem ele e a chave volta a "
                    "ser tentada " + ("em minutos" if str(meta.get("erro") or "").startswith(TRANSITORIA) else f"em {RETRY_H:g} h"))
                if os.path.lexists(os.path.join(base, n)):
                    atuais.add(os.readlink(os.path.join(base, n)))
                continue
            if item["raw"].get("bloqueia") is False:
                _sem_esperar(repo, fonte, item, m, base, gen, k, log, prontos, atuais)
                continue
            shutil.rmtree(os.path.join(base, gen), ignore_errors=True)
            os.makedirs(os.path.join(base, gen))
            inicio = time.time()
            ok, porque = _rodar(repo, fonte, item, m.ccache, gen, log, m.ccache_basedir, debug=m.ccache_debug)
            segundos = round(time.time() - inicio, 1)
            totais["segundos"] += segundos
            _grava_meta(base, n, {"chave": k, "ok": ok, "erro": None if ok else porque, "segundos": segundos, "em": time.time()})
            if ok:
                _grava_commit(base, gen, fonte)
                _troca(base, n, gen)
                totais["preparados"] += 1
                prontos.append(n)
                atuais.add(gen)
                log(f"[preparo] {n}: pronto em {segundos:g} s; os passos leem em {SANDBOX_DIR}/{n}")
            else:
                totais["falhas"] += 1
                shutil.rmtree(os.path.join(base, gen), ignore_errors=True)
                log(f"[preparo] {n}: falhou ({porque}) em {segundos:g} s; o passo segue sem ele")
                if os.path.lexists(os.path.join(base, n)):
                    atuais.add(os.readlink(os.path.join(base, n)))
        _limpa(base, atuais | {g for (r, _), g in list(_fundo.items()) if r == repo})
        semeia = [i["nome"] for i in m.preparar if i.get("semear") and i["nome"] in prontos]
        return {"itens": prontos, "ccache": m.ccache, **({"semear": semeia} if semeia else {}), **({"ccache_basedir": m.ccache_basedir} if m.ccache_basedir else {}),
                **({"ccache_debug": True} if m.ccache_debug else {}),
                **({"extras": m.extras} if m.extras else {})}


def _sem_esperar(repo: str, fonte: str, item: dict, m, base: str, gen: str, k: str, log: Log,
                 prontos: list[str], atuais: set[str]) -> None:
    """A chave nova de um item que não bloqueia: o passo usa a geração anterior (se houver) e o preparo novo roda em
    segundo plano. Chamado com o lock do repositório (a fonte não muda enquanto é copiada)."""
    n = item["nome"]
    anterior = os.path.join(base, n)
    if os.path.islink(anterior) and os.path.isdir(os.path.join(base, os.readlink(anterior))):
        prontos.append(n)
        atuais.add(os.readlink(anterior))
        segue = f"o passo usa o anterior ({os.readlink(anterior)})"
    else:
        segue = "o passo segue sem ele até o novo terminar"
    if (repo, n) in _fundo:
        log(f"[preparo] {n}: o novo já está em segundo plano ({_fundo[(repo, n)]}); {segue}")
        return
    copia = os.path.join(DATA, sub(repo), f"fundo-{n}")
    try:
        # Cópia própria da principal: o próximo passo atualiza a fonte (checkout e clean) enquanto este roda.
        shutil.rmtree(copia, ignore_errors=True)
        subprocess.run(["git", "clone", "-q", "--local", fonte, copia], check=True, capture_output=True, text=True, timeout=600)
    except (subprocess.SubprocessError, OSError) as e:
        log(f"[preparo] {n}: a cópia para o segundo plano falhou ({e}); {segue}")
        return
    _fundo[(repo, n)] = gen
    shutil.rmtree(os.path.join(base, gen), ignore_errors=True)
    os.makedirs(os.path.join(base, gen))
    log(f"[preparo] {n}: chave nova em segundo plano (não bloqueia); {segue}")
    threading.Thread(target=_fundo_rodar, args=(repo, item, m.ccache, m.ccache_basedir, base, gen, k, copia, log),
                     name=f"preparo-{n}", daemon=True).start()


def _fundo_rodar(repo: str, item: dict, ccache: bool, basedir: str | None, base: str, gen: str, k: str, copia: str,
                 log: Log) -> None:
    n = item["nome"]

    def registra(linha: str) -> None:
        try:
            log(linha)  # o log do passo que pediu; ele pode já ter terminado
        except Exception:
            pass
    try:
        with _vagas_fundo:
            inicio = time.time()
            ok, porque = _rodar(repo, copia, item, ccache, gen, registra, basedir,
                                fonte_sub=os.path.relpath(copia, DATA))
            segundos = round(time.time() - inicio, 1)
        with _lock(repo):
            totais["segundos"] += segundos
            _grava_meta(base, n, {"chave": k, "ok": ok, "erro": None if ok else porque, "segundos": segundos, "em": time.time(),
                                  "fundo": True})
            if ok:
                _grava_commit(base, gen, copia)
                _troca(base, n, gen)
                totais["preparados"] += 1
                registra(f"[preparo] {n}: o novo ficou pronto em segundo plano em {segundos:g} s")
            else:
                totais["falhas"] += 1
                shutil.rmtree(os.path.join(base, gen), ignore_errors=True)
                registra(f"[preparo] {n}: o novo falhou em segundo plano ({porque}); segue o anterior")
    except Exception as e:  # a thread não derruba o worker; a chave volta a ser tentada no próximo passo
        registra(f"[preparo] {n}: o segundo plano parou ({e})")
    finally:
        _fundo.pop((repo, n), None)
        shutil.rmtree(copia, ignore_errors=True)


def _grava_commit(base: str, gen: str, fonte: str) -> None:
    """O commit da principal de que a geração saiu (.<gen>.commit ao lado dela), para a ressemeadura antes dos gates."""
    r = subprocess.run(["git", "rev-parse", "HEAD"], cwd=fonte, capture_output=True, text=True)
    if r.returncode == 0:
        with open(os.path.join(base, f".{gen}.commit"), "w") as f:
            f.write(r.stdout.strip())


def _commit_da_geracao(base: str, gen: str) -> str | None:
    try:
        with open(os.path.join(base, f".{gen}.commit")) as f:
            return f.read().strip() or None
    except OSError:
        return None


def _semente(destino: str) -> str | None:
    try:
        with open(f"{destino}.semente") as f:
            return f.read().strip() or None
    except OSError:
        return None


def _atualizar_mtimes(repo_dir: str, commit: str | None) -> int | None:
    """Depois de ressemear: os arquivos do job que diferem da fonte da geração ficam mais novos que a build dela, para a
    build por data (make, ninja) refazer o que o job mudou e o que ele ainda não tem da principal. Sem o commit no
    repositório do job, todos os arquivos versionados. Devolve quantos, ou None se não deu para saber (não ressemeia)."""
    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", *args], cwd=repo_dir, capture_output=True, text=True, timeout=300)
    try:
        if commit and git("cat-file", "-e", f"{commit}^{{commit}}").returncode == 0:
            r = git("diff", "--name-only", "-z", commit)
        else:
            r = git("ls-files", "-z")
        novos = git("ls-files", "-z", "--others", "--exclude-standard")
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0 or novos.returncode != 0:
        return None
    agora = time.time()
    n = 0
    for nome in {*r.stdout.split("\0"), *novos.stdout.split("\0")} - {""}:
        p = os.path.join(repo_dir, nome)
        if os.path.isfile(p) and not os.path.islink(p):
            try:
                os.utime(p, (agora, agora))
                n += 1
            except OSError:
                pass
    return n


def semear(task: dict, preparo: dict | None, log: Log, antes_dos_gates: bool = False, repo_dir: str | None = None) -> list[str]:
    """Antes do passo: copia a geração pronta de cada item com "semear" para /build-cache/<nome> do job, se ainda não
    existir (a cópia é do job dali em diante; a build do job a atualiza). Devolve os nomes semeados agora.
    antes_dos_gates: a semente do começo do job que ficou velha (outra geração ficou pronta depois, como a do preparo
    com as variantes de GPU que o 388 e o 390 do DW3 não pegaram, e os gates compilavam tudo a frio) é trocada pela nova;
    os arquivos do job que diferem da fonte dela ficam com a data de agora (_atualizar_mtimes)."""
    from . import sandbox
    feitos = []
    if not preparo or not preparo.get("semear"):
        return feitos
    repo, job_id = task["repo"]["name"], int(task["job"]["id"])
    base = os.path.join(DATA, sub_pronto(repo))
    for n in preparo["semear"]:
        destino = os.path.join(sandbox.build_cache_dir(job_id), n)
        link = os.path.join(base, n)
        if not os.path.islink(link):
            continue
        gen = os.readlink(link)
        origem = os.path.join(base, gen)
        trocar = False
        if os.path.lexists(destino):
            semente = _semente(destino)
            if not antes_dos_gates or not repo_dir or semente == gen:
                continue
            if semente is None and os.path.getmtime(origem) <= os.path.getmtime(destino):
                continue  # semeado antes de existir o .semente, de uma geração que não é mais nova que a cópia
            trocar = True
        tmp = f"{destino}.semeando"
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(os.path.dirname(destino), exist_ok=True)
        inicio = time.time()
        r = subprocess.run(["cp", "-a", "--reflink=auto", origem, tmp], capture_output=True, text=True, timeout=1800)
        if r.returncode != 0:
            shutil.rmtree(tmp, ignore_errors=True)
            log(f"[preparo] {n}: não semeei {sandbox.BUILD_CACHE}/{n} ({r.stderr.strip()[-300:]}); o passo segue sem")
            continue
        if trocar:
            tocados = _atualizar_mtimes(repo_dir, _commit_da_geracao(base, gen))  # type: ignore[arg-type]
            if tocados is None:
                shutil.rmtree(tmp, ignore_errors=True)
                log(f"[preparo] {n}: não ressemeei com {gen} (o git do job não respondeu); os gates seguem com a semente do job")
                continue
            velho = f"{destino}.velho"
            shutil.rmtree(velho, ignore_errors=True)
            os.rename(destino, velho)
            os.replace(tmp, destino)
            shutil.rmtree(velho, ignore_errors=True)
            log(f"[preparo] {n}: {sandbox.BUILD_CACHE}/{n} ressemeado antes dos gates com {gen}, mais novo que a semente do "
                f"job ({_semente(destino) or 'sem registro'}), em {time.time() - inicio:.1f} s; {tocados} arquivo(s) do job "
                "com a data de agora")
        else:
            os.replace(tmp, destino)
            log(f"[preparo] {n}: {sandbox.BUILD_CACHE}/{n} semeado de {gen} em {time.time() - inicio:.1f} s")
        with open(f"{destino}.semente", "w") as f:
            f.write(gen)
        feitos.append(n)
    return feitos


def ambiente_do_passo(step: str, preparo: dict | None, repo_dir: str) -> dict[str, str]:
    """Dentro do sandbox, no começo do passo: as variáveis do ccache conforme quem roda (o agente ou os gates)."""
    if not preparo or not preparo.get("ccache") or not shutil.which("ccache"):
        return {}
    # Sem o diretório na chave (CCACHE_NOHASHDIR): com -g o ccache poria o cwd no hash, e a fonte do preparo (/fonte) e a
    # pasta do job nunca casariam.
    comum = {"CCACHE_REMOTE_STORAGE": f"file:{SANDBOX_DIR}/ccache|read-only", "CCACHE_BASEDIR": preparo.get("ccache_basedir") or repo_dir,
             "CCACHE_NOHASHDIR": "true", "CCACHE_SLOPPINESS": SLOPPINESS,
             "CMAKE_C_COMPILER_LAUNCHER": "ccache", "CMAKE_CXX_COMPILER_LAUNCHER": "ccache"}
    if step in PASSOS_GATES:
        # Os gates provam o código: só o cache que a principal gravou, nunca o que o agente pôde mexer.
        tmp = os.environ.get("TMPDIR") or "/tmp"
        debug = {"CCACHE_DEBUG": "true", "CCACHE_DEBUGDIR": os.path.join(tmp, "ccache-debug")} if preparo.get("ccache_debug") else {}
        return {**comum, "CCACHE_DIR": os.path.join(tmp, "ccache-gates"), "CCACHE_REMOTE_ONLY": "true", **debug}
    return {**comum, "CCACHE_DIR": CCACHE_AGENTES}


def zerar_ccache() -> None:
    """Antes dos gates: a estatística do CCACHE_DIR dos gates começa do zero (a taxa é a desta rodada)."""
    if os.environ.get("CCACHE_DIR") and shutil.which("ccache"):
        subprocess.run(["ccache", "--zero-stats"], capture_output=True, timeout=30)


def estatistica_ccache() -> dict | None:
    """Depois dos gates: acertos e faltas do ccache (ccache --print-stats), com a taxa. None sem ccache ou sem compilação."""
    if not os.environ.get("CCACHE_DIR") or not shutil.which("ccache"):
        return None
    try:
        r = subprocess.run(["ccache", "--print-stats"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    v = {}
    for linha in r.stdout.splitlines():
        k, _, n = linha.partition("\t")
        if n.strip().isdigit():
            v[k.strip()] = int(n)
    acertos = v.get("direct_cache_hit", 0) + v.get("preprocessed_cache_hit", 0)
    faltas = v.get("cache_miss", 0)
    if not acertos + faltas:
        return None
    return {"acertos": acertos, "faltas": faltas, "remoto": v.get("remote_storage_hit", 0),
            "taxa": round(acertos / (acertos + faltas), 3)}
