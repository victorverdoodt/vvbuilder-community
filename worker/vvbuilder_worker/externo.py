"""Rodada externa: um comando de fora da esteira (o juiz do ReviewBench, por exemplo) num contêiner descartável, com as
chaves do painel pelo portão, sem que elas saiam do worker.

O orquestrador manda a imagem, o comando, os arquivos de entrada e o que guardar da saída (orchestrator/app/externo.py).
O worker grava a entrada em <pasta do job>/externo/in, sobe a imagem como sobe o sandbox (rede interna só do job, usuário
sem privilégio, sem capabilities, limites de memória, CPU e processos) com /work/in e /work/out montados e o token do
job no lugar de cada chave, e devolve os arquivos que o comando deixou em /work/out. O portão mede o uso de cada chamada
ao modelo (medidor.py): o custo vira uma execução do passo, entra no uso e nos tetos do painel e, com teto_usd, o
contêiner para quando a estimativa passa dele.

Só imagens da lista VVBUILDER_EXTERNAL_IMAGES (padrões separados por vírgula, como "reviewbench-judge:*") rodam: vazia,
a rodada externa fica desligada nesta máquina. A saída é a do sandbox (VVBUILDER_EGRESS_ALLOW) mais
VVBUILDER_EXTERNAL_EGRESS, só para o contêiner da rodada.
"""

from __future__ import annotations

import fnmatch
import glob
import os
import re
import shutil
import subprocess
import threading
import time
from typing import Callable

from . import gateway, medidor, observe, sandbox
from .util import Cancelled, cancelled

Log = Callable[[str], None]

IMAGES = os.environ.get("VVBUILDER_EXTERNAL_IMAGES", "")
# Hosts que o contêiner da rodada alcança além dos do sandbox (o juiz do ReviewBench clona os espelhos no github.com).
EGRESS = os.environ.get("VVBUILDER_EXTERNAL_EGRESS", "")
# O teto de cada arquivo de saída que volta para o orquestrador.
SAIDA_MAX = 8 << 20
WORK = "/work"


def permitida(imagem: str, lista: str | None = None) -> bool:
    padroes = [p.strip() for p in (IMAGES if lista is None else lista).split(",") if p.strip()]
    return any(fnmatch.fnmatchcase(imagem, p) for p in padroes)


def nome(job_id: int) -> str:
    return sandbox.name(job_id).replace("vvb-sbx-", "vvb-ext-", 1)


def pasta(job_id: int) -> str:
    return os.path.join(sandbox.job_dir(job_id), "externo")


def gravar_entrada(base: str, arquivos: dict[str, str]) -> int:
    """Os arquivos de entrada em base/in, sem sair dela (caminho com .. ou absoluto é recusado)."""
    entrada = os.path.join(base, "in")
    for rel, content in arquivos.items():
        path = os.path.normpath(os.path.join(entrada, rel))
        if os.path.isabs(rel) or not path.startswith(entrada + os.sep):
            raise RuntimeError(f"arquivo de entrada fora da pasta: {rel}")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
    return len(arquivos)


def ambiente(job_id: int, extra: dict[str, str]) -> dict[str, str]:
    """O ambiente do contêiner: o que o pedido mandou (sem nada com cara de segredo), o token do job no lugar das chaves,
    a URL do portão como endereço de cada API e o portão como proxy de saída."""
    base = sandbox.gateway_base()
    proxy = gateway.proxy_url(base, job_id)
    no_proxy = f"localhost,127.0.0.1,::1,{sandbox.GATEWAY_HOST or '127.0.0.1'}"
    env = {k: str(v) for k, v in sandbox.clean_env(dict(extra)).items()}
    env.update({"HOME": "/tmp/home", "VVBUILDER_IN": f"{WORK}/in", "VVBUILDER_OUT": f"{WORK}/out",
                "HTTP_PROXY": proxy, "HTTPS_PROXY": proxy, "http_proxy": proxy, "https_proxy": proxy,
                "NO_PROXY": no_proxy, "no_proxy": no_proxy, "NODE_USE_ENV_PROXY": "1"})
    env.update(gateway.sandbox_env(job_id, base))
    # O comando de fora lê a chave da Anthropic por este nome, mesmo quando a do worker veio por outro.
    if "ANTHROPIC_BASE_URL" in env and "ANTHROPIC_API_KEY" not in env:
        env["ANTHROPIC_API_KEY"] = gateway.issue(job_id)
    return env


def run_args(job_id: int, cfg: dict, network: str, env: dict[str, str]) -> list[str]:
    args = ["run", "--rm", "--init", "--name", nome(job_id), "--network", network,
            "--label", f"{sandbox.LABEL}={sandbox.WORKER}", "--label", f"vvbuilder.job={job_id}",
            "--user", "10002:10002", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--tmpfs", "/tmp:rw,exec,nosuid,size=1g",
            "--memory", sandbox.MEMORY, "--cpus", sandbox.CPUS, "--pids-limit", sandbox.PIDS]
    if sandbox.RUNTIME:
        args += ["--runtime", sandbox.RUNTIME]
    if cfg.get("workdir"):
        args += ["--workdir", str(cfg["workdir"])]
    if sandbox.VOLUME:
        args += ["--mount", f"type=volume,src={sandbox.VOLUME},dst={WORK},volume-subpath=work/job-{job_id}/externo"]
    else:
        args += ["--mount", f"type=bind,src={sandbox.DATA_HOST.rstrip('/')}/work/job-{job_id}/externo,dst={WORK}"]
    for k, v in env.items():
        args += ["-e", f"{k}={v}"]
    return args + [str(cfg["imagem"]), *[str(c) for c in cfg.get("comando") or []]]


def _nome_modelo(model: str) -> str:
    name = (model or "").lower().rsplit("/", 1)[-1]
    return re.sub(r"-preview(-[0-9-]+)?$", "", re.sub(r"-(20[0-9]{2}-?[0-9]{2}-?[0-9]{2})$", "", name))


def custo(uso: dict[str, dict[str, int]], precos: dict[str, list[float]]) -> float | None:
    """A estimativa pela tabela de preços do orquestrador (a mesma de observability.price); None se um modelo não tem preço."""
    total = 0.0
    for model, u in uso.items():
        p = precos.get(_nome_modelo(model))
        if not p:
            return None
        total += sum((u.get(k) or 0) * rate for k, rate in zip(("input", "cache_read", "cache_creation", "output"), p)) / 1e6
    return round(total, 6)


def saidas(base: str, padroes: list[str]) -> dict[str, str]:
    """Os arquivos de base/out que casam com os padrões (relativos a /work/out), como texto."""
    out = os.path.join(base, "out")
    files: dict[str, str] = {}
    for pattern in padroes or ["*"]:
        for path in sorted(glob.glob(os.path.join(out, pattern), recursive=True)):
            real = os.path.realpath(path)
            if not real.startswith(os.path.realpath(out) + os.sep) or not os.path.isfile(real):
                continue
            rel = os.path.relpath(real, os.path.realpath(out))
            if rel in files:
                continue
            if os.path.getsize(real) > SAIDA_MAX:
                files[rel] = f"(arquivo de {os.path.getsize(real)} bytes, acima de SAIDA_MAX)"
                continue
            with open(real, encoding="utf-8", errors="replace") as f:
                files[rel] = f.read()
    return files


def step_external(task: dict, log: Log, upload: Callable[[str, str, str], None]) -> dict:
    job_id = int(task["job"]["id"])
    cfg = task.get("externo") or {}
    imagem = str(cfg.get("imagem") or "")
    if sandbox.mode() != "docker":
        raise RuntimeError(f"a rodada externa precisa do sandbox em Docker ({sandbox.describe()})")
    if not permitida(imagem):
        raise RuntimeError(f"imagem {imagem!r} fora de VVBUILDER_EXTERNAL_IMAGES neste worker")
    base = pasta(job_id)
    shutil.rmtree(base, ignore_errors=True)
    os.makedirs(os.path.join(base, "out"))
    os.makedirs(os.path.join(base, "in"), exist_ok=True)
    log(f"[externo] {gravar_entrada(base, cfg.get('arquivos') or {})} arquivo(s) de entrada em {WORK}/in")
    network = sandbox.job_network(job_id, log)
    env = ambiente(job_id, cfg.get("env") or {})
    if EGRESS.strip():
        gateway.liberar(job_id, EGRESS.split(","), somar=True)
    timeout = int(cfg.get("timeout_s") or 3600)
    # O menor entre o teto da rodada e o que sobra nos tetos do painel (budget.check, por job e por mês).
    tetos = [float(t) for t in (cfg.get("teto_usd"), (task.get("limits") or {}).get("budget_usd")) if isinstance(t, (int, float))]
    teto = min(tetos) if tetos else None
    precos = cfg.get("precos") or {}
    sandbox.docker("rm", "-f", nome(job_id), timeout=60)
    medidor.ligar(job_id)
    started = time.time()
    log(f"[externo] {imagem} {' '.join(cfg.get('comando') or [])} (até {timeout} s" + (f", teto US$ {teto}" if teto else "") + ")")
    proc = subprocess.Popen(["docker", *run_args(job_id, cfg, network, env)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, bufsize=1)

    def reader() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            log(line.rstrip("\n"))

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    deadline = time.monotonic() + timeout
    stopped = None
    try:
        while proc.poll() is None:
            gasto = custo(medidor.uso(job_id), precos) if teto else None
            if cancelled():
                stopped = "cancelado"
            elif time.monotonic() > deadline:
                stopped = f"tempo esgotado ({timeout} s)"
            elif gasto is not None and gasto > float(teto):
                stopped = f"limite: teto de US$ {teto} passado (estimativa US$ {gasto:.2f})"
            if stopped:
                sandbox.docker("kill", nome(job_id), timeout=30)
                log(f"[externo] {stopped}: o contêiner foi parado")
                break
            time.sleep(1)
        proc.wait(60)
        t.join(10)
    finally:
        uso = medidor.desligar(job_id)
        sandbox.docker("rm", "-f", nome(job_id), timeout=60)
        sandbox.remove(job_id)  # a rede do job e o token no portão
        _report(cfg, uso, started, proc.returncode, stopped)
    if stopped == "cancelado":
        raise Cancelled("o job foi cancelado")
    files = saidas(base, list(cfg.get("saidas") or ["*"]))
    for name, content in files.items():
        upload(name, "externo", content)
    gasto = custo(uso, precos)
    log(f"[externo] saiu com {proc.returncode}; {len(files)} arquivo(s) de saída; "
        + ", ".join(f"{m}: {u['calls']} chamada(s), {u['input'] + u['cache_read'] + u['cache_creation']} tokens de entrada e {u['output']} de saída" for m, u in uso.items())
        + (f"; estimativa US$ {gasto:.4f}" if gasto is not None else ""))
    if stopped:
        raise RuntimeError(f"{stopped}; {len(files)} arquivo(s) de saída guardados")
    return {"ok": proc.returncode == 0, "exit_code": proc.returncode, "arquivos": sorted(files), "uso": uso, "custo_usd": gasto}


def _report(cfg: dict, uso: dict, started: float, code: int | None, stopped: str | None) -> None:
    """O uso medido pelo portão como uma execução do passo: entra no uso, nos tetos e no Langfuse como as dos agentes."""
    if not uso:
        return
    models = {m: {k: u[k] for k in ("input", "output", "cache_read", "cache_creation")} for m, u in uso.items()}
    total = {k: sum(u[k] for u in uso.values()) for k in ("input", "output", "cache_read", "cache_creation")}
    observe.report({"agent": "externo", "model": next(iter(uso)) if len(uso) == 1 else None, "outcome": stopped or f"saiu com {code}",
                    "exit_code": code, "started": started, "ended": time.time(), "turns": sum(u["calls"] for u in uso.values()),
                    # Sem cost_usd: o orquestrador estima pela tabela dele e marca a estimativa (observability.record_run).
                    "usage": total, "models": models,
                    "prompt": f"{cfg.get('imagem')} {' '.join(cfg.get('comando') or [])}"})
