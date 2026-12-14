"""O serviço do projeto, do lado do worker: um contêiner de vida longa por projeto, nesta máquina, que as extensões usam
para o que é caro abrir em cada job, e onde ficam os MCPs que o núcleo põe lá (um para N jobs).

O caso que o criou é o oráculo do DW3 (ext_oraculo.py da ferramenta re, plugin vvpost-ferramenta-re): cada job de item pesado subia um sandbox de 8 GB para abrir o
Ghidra e o emulador sozinho. Com o serviço, as perguntas vão a um contêiner só, por projeto. O motor não sabe o que roda
lá dentro: cada extensão registra (extensoes.py)

    servico_config[nome]     (inner) -> a configuração dela para este projeto, ou None (a seção do vvbuilder.json)
    servico_modulos          os módulos que o servidor (servico_projeto_srv.py) importa, cada um com ROTAS e estado()
    servico_rotas[rota]      as rotas que o portão repassa, com o que o job precisa ter ("explorador", por exemplo)
    servico_versao           (config, repo) -> o que, mudando, recria o contêiner (a geração do preparo do Ghidra)

O contêiner sobe no primeiro passo de um item do projeto que tem configuração e cai depois de OCIOSO_MIN minutos sem
pedido, na drenagem ou quando a configuração, a versão ou a imagem mudam. Ele fica numa rede interna só dele e do worker,
sem rota para fora, com o preparo e a entrada só leitura e o caderno do projeto. Só o worker fala com ele, com a chave
que gerou ao subi-lo.

Os MCPs que o núcleo pôs no serviço (nucleo_mcp.py no orquestrador, que chegam no task em mcp_lugares): servir() o sobe
também sem extensão (o da máquina, para job fora de projeto), liga-o à rede do job, registra um token do job com os
servidores, e o agente os abre pela ponte (ponte_mcp.py) direto no serviço.

O sandbox chega pelo portão (gateway.py), na rota da extensão: o portão confere o token, a extensão chama atender(), que
acha o serviço e o item do job (registrados em garantir) e repassa. O item vai pelo worker, nunca pelo agente.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import secrets
import threading
import time
from typing import Callable

from . import caderno, entrada, extensoes, preparo

DATA = os.environ.get("WORKER_DATA", "/data")
MEMORIA = "4g"
CPUS = "2"
OCIOSO_MIN = 30.0
PORTA = 8500
LIGADO = (os.environ.get("VVBUILDER_ORACULO") or "1") != "0"  # o nome de quando só o oráculo o usava
Log = Callable[[str], None]

_lock = threading.Lock()
# projeto -> {"nome", "chave", "versao", "uso"}
_ativos: dict[str, dict] = {}
# job -> (projeto, item)
_jobs: dict[int, tuple[str, str]] = {}
# job -> o que o task liga e as rotas pedem (servico_rotas[rota]["exige"]): "explorador", por exemplo.
_marcas: dict[int, set[str]] = {}
totais = {"subidas": 0, "pedidos": 0, "erros": 0}
# job -> {rota: pedidos, "segundos"}: o que o passo pediu, para a linha do fim do passo (resumo_do_job).
_por_job: dict[int, dict] = {}


def _limpo(v) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "-", str(v))[:40]


def nome(projeto: str) -> str:
    from . import sandbox
    return f"vvb-orac-{re.sub(r'[^a-z0-9-]', '-', sandbox.WORKER.lower())[:30]}-p{_limpo(projeto)}"[:63]


def rede(projeto: str) -> str:
    return nome(projeto)


def config(inner: dict) -> dict:
    """A configuração de cada extensão para o projeto do passo ({nome: config}), só as que têm."""
    extensoes.carregar()
    out = {}
    for nome, ler in extensoes.servico_config.items():
        c = ler(inner)
        if c:
            out[nome] = c
    return out


def versao(config: dict, repo: str) -> str:
    """O que, mudando, recria o contêiner: a configuração, o que as extensões dizem (a geração do preparo) e a imagem."""
    from . import sandbox
    extra = [f(config, repo) for f in extensoes.servico_versao]
    return hashlib.sha256(json.dumps([config, extra, sandbox.IMAGE], sort_keys=True).encode()).hexdigest()[:16]


def modulos() -> tuple[list[str], list[str]]:
    """Os módulos do servidor e as pastas que o PYTHONPATH do contêiner precisa para achá-los (as dos kits)."""
    extensoes.carregar()
    nomes = [m for m, _ in extensoes.servico_modulos]
    pastas = [os.path.dirname(os.path.dirname(os.path.abspath(__file__)))]
    for _, p in extensoes.servico_modulos:
        if p and p not in pastas:
            pastas.append(p)
    return nomes, pastas


def run_args(projeto: str, repo: str, config: dict, chave: str, ver: str, net: str) -> list[str]:
    from . import sandbox
    n = nome(projeto)
    args = ["run", "-d", "--init", "--name", n, "--network", net, "--network-alias", n,
            "--label", f"{sandbox.LABEL}={sandbox.WORKER}", "--label", f"vvbuilder.oraculo={_limpo(projeto)}",
            "--label", f"vvbuilder.oraculo.versao={ver}",
            "--user", "10002:10002", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--read-only", "--tmpfs", "/tmp:rw,exec,nosuid,size=2g", "--memory", MEMORIA, "--cpus", CPUS,
            "--pids-limit", sandbox.PIDS]
    if sandbox.RUNTIME:
        args += ["--runtime", sandbox.RUNTIME]
    args += sandbox.monta(f"oraculo/p{_limpo(projeto)}", "/oraculo")
    args += sandbox.monta(f"cadernos/projeto-{_limpo(projeto)}", "/cadernos")
    if preparo.existe(repo):
        args += sandbox.monta(preparo.sub_pronto(repo), preparo.SANDBOX_DIR, readonly=True)
    if entrada.pasta_repo(repo):
        args += sandbox.monta(f"entrada/{entrada.nome(repo)}", entrada.SANDBOX_DIR, readonly=True)
    nomes, pastas = modulos()
    env = {"SERVICO_CHAVE": chave, "SERVICO_CONFIG": json.dumps(config), "SERVICO_PORTA": str(PORTA), "HOME": "/oraculo/home",
           "SERVICO_MODULOS": ",".join(nomes), "PYTHONPATH": ":".join(pastas),
           # O Java lê o user.home do passwd (/home/worker, só leitura), não o HOME: o Ghidra grava a configuração aqui.
           "XDG_CONFIG_HOME": "/oraculo/home/.config", "XDG_CACHE_HOME": "/oraculo/home/.cache",
           "TMPDIR": "/tmp", "VVBUILDER_PREPARO": preparo.SANDBOX_DIR, "VVBUILDER_ENTRADA": entrada.SANDBOX_DIR}
    for k, v in env.items():
        args += ["-e", f"{k}={v}"]
    return args + [sandbox.IMAGE, "python3", "-P", "-s", "-m", "vvbuilder_worker.servico_projeto_srv"]


def _rede(projeto: str, log: Log) -> str:
    """A rede só do oráculo e do contêiner de rede do worker (o portão); sem ATTACH, a rede comum dos sandboxes, e a
    chave segura o acesso."""
    from . import sandbox
    if not sandbox.ATTACH:
        return sandbox.NETWORK
    net = rede(projeto)
    if sandbox.docker("network", "inspect", net, timeout=20).returncode != 0:
        r = sandbox.docker("network", "create", "--internal", "--label", f"{sandbox.LABEL}={sandbox.WORKER}", net, timeout=60)
        if r.returncode != 0:
            log(f"[oraculo] rede própria não criada ({r.stderr.strip()[-200:]}); usando {sandbox.NETWORK}")
            return sandbox.NETWORK
    ligados = sandbox.docker("network", "inspect", "-f", "{{range .Containers}}{{.Name}} {{end}}", net, timeout=20).stdout.split()
    ident = sandbox.docker("inspect", "-f", "{{.Name}}", sandbox.ATTACH, timeout=20).stdout.strip().lstrip("/")
    if ident not in ligados:
        sandbox.docker("network", "connect", net, sandbox.ATTACH, timeout=60)
    return net


def _de_pe(projeto: str, repo: str, config: dict, log: Log) -> dict | None:
    """O contêiner do projeto de pé (sobe ou recria), com _lock tomado por quem chama. None se não subiu."""
    from . import sandbox
    os.makedirs(os.path.join(DATA, f"oraculo/p{_limpo(projeto)}", "home"), exist_ok=True)
    os.makedirs(os.path.join(DATA, f"cadernos/projeto-{_limpo(projeto)}"), exist_ok=True)
    ver = versao(config, repo)
    atual = _ativos.get(projeto)
    n = nome(projeto)
    estado = sandbox.docker("inspect", "-f", "{{.State.Status}} {{index .Config.Labels \"vvbuilder.oraculo.versao\"}}", n, timeout=30)
    de_pe = estado.returncode == 0 and estado.stdout.split()[:2] == ["running", ver]
    if not (atual and atual["versao"] == ver and de_pe):
        sandbox.docker("rm", "-f", n, timeout=60)
        chave = secrets.token_hex(24)
        r = sandbox.docker(*run_args(projeto, repo, config, chave, ver, _rede(projeto, log)), timeout=180)
        if r.returncode != 0:
            log(f"[oraculo] não subiu ({r.stderr.strip()[-400:]}); o passo segue sem ele")
            _ativos.pop(projeto, None)
            return None
        totais["subidas"] += 1
        atual = _ativos[projeto] = {"nome": n, "chave": chave, "versao": ver, "uso": time.time(), "redes": set()}
        log(f"[oraculo] {n} no ar (extensões: {', '.join(sorted(config)) or 'nenhuma'})")
    atual["uso"] = time.time()
    return atual


def garantir(task: dict, config: dict | None, log: Log) -> bool:
    """Antes do passo: o oráculo do projeto do job de pé (sobe ou recria) e o job registrado. False quando não há."""
    from . import sandbox
    projeto = str((task.get("projeto") or {}).get("id") or "")
    item = (task.get("projeto") or {}).get("item")
    if not LIGADO or not config or not projeto or not item or sandbox.mode() != "docker":
        return False
    caderno.pasta(task)  # o caderno do projeto existe antes de o contêiner montá-lo
    with _lock:
        if _de_pe(projeto, task["repo"]["name"], config, log) is None:
            return False
        _jobs[int(task["job"]["id"])] = (projeto, f"item-{_limpo(item)}")
        _marcas[int(task["job"]["id"])] = {m for m in ("explorador",) if task.get(m)}
    return True


# job -> (projeto, token) dos MCPs registrados no serviço
_no_servico: dict[int, tuple[str, str]] = {}


def servir(task: dict, config: dict | None, log: Log) -> dict | None:
    """Os MCPs que o núcleo pôs no serviço (task["mcp_lugares"]), registrados no contêiner do projeto para este job:
    {"host", "porta", "token", "mcps"} para o passo, ou None (nenhum, ou o serviço não subiu: eles rodam no job)."""
    from . import gateway, mcps, sandbox
    lugares = task.get("mcp_lugares") if isinstance(task.get("mcp_lugares"), dict) else {}
    nomes = sorted(n for n, lugar in lugares.items() if lugar == "servico" and (mcps.CATALOGO.get(n) or {}).get("compartilhavel"))
    if not LIGADO or not nomes or sandbox.mode() != "docker":
        return None
    job_id = int(task["job"]["id"])
    projeto = str((task.get("projeto") or {}).get("id") or "") or "maquina"
    repo = task["repo"]["name"] if projeto != "maquina" else ""
    base = sandbox.gateway_base()
    amb = gateway.sandbox_env(job_id, base)
    servidores = {n: {"command": mcps.CATALOGO[n]["command"], "args": [str(a) for a in mcps.CATALOGO[n].get("args") or []],
                      "env": {**{k: amb[k] for k in mcps.AMBIENTE if amb.get(k)},
                              **{k: str(v) for k, v in (mcps.CATALOGO[n].get("env") or {}).items()}}} for n in nomes}
    token = secrets.token_hex(24)
    with _lock:
        atual = _de_pe(projeto, repo, (config or {}) if projeto != "maquina" else {}, log)
        if atual is None:
            return None
        net = sandbox.job_network(job_id, log)
        if net not in atual["redes"]:
            # O agente e o sandbox do job alcançam o serviço pela rede do job, pelo nome do contêiner.
            r = sandbox.docker("network", "connect", net, atual["nome"], timeout=60)
            if r.returncode != 0 and "already exists" not in r.stderr:
                log(f"[oraculo] o serviço não entrou na rede do job ({r.stderr.strip()[-200:]}); os MCPs rodam no job")
                return None
            atual["redes"].add(net)
    status, resp = _chamar(atual, "/mcp/registrar", {"token": token, "servidores": servidores})
    if status != 200:
        log(f"[oraculo] o serviço recusou os MCPs ({resp.get('erro')}); eles rodam no job")
        return None
    _no_servico[job_id] = (projeto, token)
    log(f"[oraculo] {', '.join(nomes)} no serviço {atual['nome']} (um para N jobs, pelo núcleo)")
    return {"host": atual["nome"], "porta": PORTA + 1, "token": token, "mcps": nomes}


def _chamar(ativo: dict, rota: str, corpo: dict) -> tuple[int, dict]:
    try:
        c = http.client.HTTPConnection(ativo["nome"], PORTA, timeout=30.0)
        c.request("POST", rota, body=json.dumps(corpo).encode(),
                  headers={"X-Oraculo-Chave": ativo["chave"], "Content-Type": "application/json"})
        r = c.getresponse()
        data = json.loads(r.read() or b"{}")
        c.close()
        return r.status, data if isinstance(data, dict) else {}
    except (OSError, http.client.HTTPException, ValueError) as e:
        return 502, {"erro": str(e)}


def esquecer(job_id: int) -> None:
    """O job saiu: tira o token dele do serviço e o serviço da rede dele."""
    from . import sandbox
    with _lock:
        projeto, token = _no_servico.pop(job_id, (None, None))
        ativo = _ativos.get(projeto) if projeto else None
    if ativo and token:
        _chamar(ativo, "/mcp/remover", {"token": token})
        net = sandbox.name(job_id) if sandbox.ATTACH else None
        if net and net in ativo.get("redes", set()):
            sandbox.docker("network", "disconnect", "-f", net, ativo["nome"], timeout=60)
            ativo["redes"].discard(net)
    with _lock:
        _jobs.pop(job_id, None)
        _por_job.pop(job_id, None)
        _marcas.pop(job_id, None)


def resumo_do_job(job_id: int) -> dict | None:
    """O que o job pediu ao oráculo desde a última chamada (e zera): vai no log e no resultado do passo."""
    with _lock:
        conta = _por_job.pop(job_id, None)
    return {**conta, "segundos": round(conta["segundos"], 1)} if conta else None


def atender(job_id: int, rota: str, corpo: bytes) -> tuple[int, dict]:
    """O pedido de uma extensão, já com o token conferido pelo portão: vai ao serviço do projeto do job, com o item."""
    extensoes.carregar()
    regra = extensoes.servico_rotas.get(rota) if rota != "estado" else {}
    if regra is None:
        return 404, {"erro": "rota desconhecida"}
    exige = regra.get("exige")
    if exige and exige not in _marcas.get(job_id, set()):
        return 403, {"erro": regra.get("recusa") or f"a rota {rota} não está ligada neste projeto"}
    with _lock:
        alvo = _jobs.get(job_id)
        ativo = _ativos.get(alvo[0]) if alvo else None
        if ativo:
            ativo["uso"] = time.time()
    if not alvo or not ativo:
        return 503, {"erro": "o serviço do projeto não está no ar para este job"}
    try:
        pedido = json.loads(corpo or b"{}")
    except ValueError:
        return 400, {"erro": "o corpo deve ser JSON"}
    if not isinstance(pedido, dict):
        return 400, {"erro": "o corpo deve ser um objeto JSON"}
    pedido["item"] = alvo[1]  # o item é o do job, nunca o que o agente mandou
    totais["pedidos"] += 1
    inicio = time.time()
    try:
        c = http.client.HTTPConnection(ativo["nome"], PORTA, timeout=900.0)
        body = json.dumps(pedido).encode()
        c.request("GET" if rota == "estado" else "POST", f"/{rota}", body=None if rota == "estado" else body,
                  headers={"X-Oraculo-Chave": ativo["chave"], "Content-Type": "application/json"})
        r = c.getresponse()
        data = json.loads(r.read() or b"{}")
        c.close()
        with _lock:
            conta = _por_job.setdefault(job_id, {"segundos": 0.0})
            if rota != "estado":
                conta[rota] = conta.get(rota, 0) + 1
            conta["segundos"] += time.time() - inicio
        return r.status, data if isinstance(data, dict) else {"erro": "resposta inválida do serviço do projeto"}
    except (OSError, http.client.HTTPException, ValueError) as e:
        totais["erros"] += 1
        return 502, {"erro": f"o serviço do projeto não respondeu: {e}"}


def recolher(rodando: bool = True, drenando: bool = False) -> list[str]:
    """No heartbeat: derruba o oráculo sem pedido há OCIOSO_MIN minutos, e todos quando o worker drena sem passo."""
    from . import sandbox
    limite = time.time() - OCIOSO_MIN * 60
    with _lock:
        fora = [p for p, a in _ativos.items() if a["uso"] < limite or (drenando and not rodando)]
        for p in fora:
            _ativos.pop(p, None)
            for j in [j for j, (pj, _) in _jobs.items() if pj == p]:
                _jobs.pop(j, None)
    for p in fora:
        sandbox.docker("rm", "-f", nome(p), timeout=60)
    return fora


def estado() -> dict:
    with _lock:
        return {**totais, "ativos": len(_ativos)}


# O serviço é do motor: o esquecer, o recolher e o estado entram no mesmo registro das extensões (a chave "oraculo" na
# carga é a de quando só o oráculo o usava, que o painel já lê).
extensoes.ao_esquecer.append(esquecer)
extensoes.ao_recolher.append(lambda rodando=True, drenando=False: recolher(rodando=rodando, drenando=drenando))
extensoes.estados["oraculo"] = estado
