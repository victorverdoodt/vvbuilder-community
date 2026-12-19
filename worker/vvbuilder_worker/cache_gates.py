"""Cache dos testes dos gates, por grupo: num projeto longo, os testes dos marcos já provados não rodam de novo em todo
item quando nada do que eles exercitam mudou (no DW3, o gate do item 3 levou 207 s, a maior parte no emulador).

O repositório declara os grupos no vvbuilder.json, que só o job de planejamento muda (steps.restore_gate_files):

    "test": {"command": ["python3", "-m", "pytest", "tests"],
             "grupos": [{"nome": "m1-ram", "command": ["python3", "-m", "pytest", "tests/test_m1.py"],
                         "depende": ["tests/test_m1.py", "harness/**", "tools/ram/**"]}]}

Com o cache ligado (no projeto ou no repositório, graph.py) e grupos declarados, os gates rodam os grupos um a um, em
vez do comando inteiro. Quem decide o que pular é o worker, fora do sandbox, por uma chave que ele mesmo calcula:

    o vvbuilder.json inteiro (comandos, grupos, preparação), os arquivos que casam com o `depende` do grupo, a imagem
    do worker, o sha do emulador e os sha256 da entrada do repositório (a ROM e a BIOS).

O cache fica em <WORKER_DATA>/gate-cache.json, fora da pasta do job: o sandbox não o monta, e o agente não tem como
gravar nem forjar um acerto. Só resultado que passou entra. O item que fecha um marco e o último do projeto rodam o
comando inteiro, sem cache (o projeto manda gates_completos), e o vvbuilder.json mudado invalida tudo (está na chave).
"""

from __future__ import annotations

import glob
import hashlib
import json
import os
import threading
import time

DATA = os.environ.get("WORKER_DATA", "/data")
ARQUIVO = os.path.join(DATA, "gate-cache.json")
MAX_ENTRADAS = 2000
EMULADOR = "/opt/pcsx-redux/bin/pcsx-redux"

_lock = threading.Lock()
_emulador: str | None = None
# Desde que o worker subiu: vai no heartbeat (painel e /api/state).
totais = {"acertos": 0, "segundos_poupados": 0.0, "rodados": 0}


def _sha_arquivo(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for bloco in iter(lambda: f.read(1 << 20), b""):
            h.update(bloco)
    return h.hexdigest()


def _sha_emulador() -> str:
    global _emulador
    if _emulador is None:
        _emulador = _sha_arquivo(EMULADOR) if os.path.exists(EMULADOR) else "-"
    return _emulador


_shas: dict[tuple, str] = {}


def _entrada(pasta: str | None) -> list[str]:
    """"nome:sha256" dos arquivos da entrada; a ROM tem 650 MB, então o sha fica guardado por tamanho e data."""
    out = []
    for f in sorted(os.listdir(pasta)) if pasta and os.path.isdir(pasta) else []:
        p = os.path.join(pasta, f)
        if os.path.isfile(p):
            st = os.stat(p)
            k = (p, st.st_size, st.st_mtime_ns)
            if k not in _shas:
                _shas[k] = _sha_arquivo(p)
            out.append(f"{f}:{_shas[k]}")
    return out


def _arquivos(repo: str, padroes: list[str]) -> list[str]:
    out: set[str] = set()
    for p in padroes:
        for f in glob.glob(os.path.join(repo, p), recursive=True):
            rel = os.path.relpath(f, repo)
            if os.path.isfile(f) and not rel.startswith(".git" + os.sep):
                out.add(rel)
    return sorted(out)


def chave(repo: str, grupo: dict, entrada_dir: str | None) -> str:
    h = hashlib.sha256()
    h.update(_sha_arquivo(os.path.join(repo, "vvbuilder.json")).encode())
    h.update(json.dumps(grupo, sort_keys=True).encode())
    h.update((os.environ.get("VVBUILDER_SANDBOX_IMAGE") or os.environ.get("VVBUILDER_WORKER_IMAGE") or "").encode())
    h.update(_sha_emulador().encode())
    for i in _entrada(entrada_dir):
        h.update(i.encode())
    for rel in _arquivos(repo, [str(p) for p in grupo.get("depende") or []]):
        h.update(f"\0{rel}\0{_sha_arquivo(os.path.join(repo, rel))}".encode())
    return h.hexdigest()


def _ler() -> dict:
    try:
        with open(ARQUIVO, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def consultar(repo: str, grupos: list[dict], entrada_dir: str | None) -> tuple[dict[str, str], dict[str, dict]]:
    """(chave de cada grupo, os grupos já aprovados com essa chave: {nome: {"job", "segundos"}})."""
    chaves = {g["nome"]: chave(repo, g, entrada_dir) for g in grupos}
    with _lock:
        cache = _ler()
    return chaves, {n: cache[k] for n, k in chaves.items() if k in cache}


def gravar(chaves: dict[str, str], resultado: dict, job_id: int) -> None:
    """Depois dos gates: os grupos que rodaram e passaram entram no cache; conta acertos e o tempo poupado."""
    grupos = ((resultado.get("gates") or {}).get("tests") or {}).get("grupos") or {}
    with _lock:
        cache = _ler()
        for nome, g in grupos.items():
            if g.get("reaproveitado"):
                totais["acertos"] += 1
                totais["segundos_poupados"] += float(g.get("segundos") or 0)
            elif nome in chaves:
                totais["rodados"] += 1
                if g.get("ok"):
                    cache[chaves[nome]] = {"job": job_id, "segundos": round(float(g.get("segundos") or 0), 1), "em": time.time()}
        if len(cache) > MAX_ENTRADAS:
            for k in sorted(cache, key=lambda k: cache[k].get("em", 0))[: len(cache) - MAX_ENTRADAS]:
                del cache[k]
        os.makedirs(os.path.dirname(ARQUIVO), exist_ok=True)
        tmp = ARQUIVO + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cache, f)
        os.replace(tmp, ARQUIVO)


def consultar_cache(task: dict, log) -> tuple[dict[str, str], dict[str, dict]]:
    """As chaves dos grupos de teste e os já aprovados, lidos da pasta do job nesta máquina."""
    from . import entrada, manifest, steps
    repo = f"{steps.DATA}/work/job-{task['job']['id']}/repo"
    try:
        spec = manifest.load(repo)
    except manifest.ManifestError:
        return {}, {}
    if not spec.grupos:
        return {}, {}
    chaves, acertos = consultar(repo, [g["raw"] for g in spec.grupos], entrada.pasta_repo(task["repo"]["name"]))
    log(f"[worker] cache dos testes: {len(acertos)} de {len(chaves)} grupo(s) já aprovados com os mesmos arquivos")
    return chaves, acertos
