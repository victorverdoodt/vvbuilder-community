"""O disco do worker: o que ocupa, a folga mínima e a faxina.

O caso é o PC do DW3: o disco do Docker chegou a 572 GB. A pasta de cada job (o repositório, a recompilação, o preparo
do Ghidra, o ccache, os quadros e os vídeos) nunca saía do volume, os sandboxes parados de workers de outro nome ficavam,
e cada atualização deixava a imagem anterior e o build cache.

- Retenção: o heartbeat manda as pastas de job que existem aqui (pastas); o orquestrador devolve as dos jobs terminados
  há mais que a retenção do orquestrador (limpar_pastas). A mídia da evidência (evidencias/midia e capturas) passa para
  evidencias/job-<id>/ antes; o resto sai. Um passo novo do job refaz a pasta (checkpoint ou clone).
- Docker (no boot, que é a atualização, e a cada FAXINA_S): sandboxes parados (só os com o rótulo do VVBuilder), as
  versões antigas das imagens do VVBuilder que nenhum contêiner usa (NOSSAS: worker, orquestrador e as montadas com os
  kits, com o nome de hoje ou um anterior), as imagens sem tag e o build cache acima de VVBUILDER_BUILD_CACHE_GB. Volume
  nenhum sai daqui (ROM, BIOS, Ghidra e os dados ficam).
- Folga: com menos de VVBUILDER_DISCO_FOLGA_GB livres, o worker não pega passo novo (os que rodam terminam) e o painel
  mostra o aviso. Sem a variável, 30 GB ou 15% do disco, o que for menor.
"""

from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
import threading
import time
from typing import Callable

GB = 1024 ** 3
DATA = os.environ.get("WORKER_DATA", "/data")
CACHE_GB = float(os.environ.get("VVBUILDER_BUILD_CACHE_GB") or "20")
FAXINA_S = 6 * 3600
# A tag nova da imagem do worker ainda não tem contêiner logo depois do build: a faxina não apaga tag com menos de
# IMAGEM_MIN_H horas nem a mais recente além da atual (a troca de máquina ia achar "imagem não existe").
IMAGEM_MIN_H = 24.0
# Os repositórios de imagem do VVBuilder, inclusive os nomes que o worker já teve: a faxina só pelo nome da imagem atual
# deixava para trás tudo o que veio antes de uma troca de nome, e o orquestrador nunca entrava.
NOSSAS = re.compile(r"^(?:ghcr\.io/victorverdoodt/)?vvbuilder-(?:worker|orchestrator)$|^vvpost-kits/vvbuilder[a-z0-9._-]*$")
MEDIR_S = 900
MIDIA = ("repo/evidencias/midia", "capturas")
JOB = re.compile(r"^job-(\d+)$")

_lock = threading.Lock()
_uso: dict = {}
_ultima_faxina = 0.0


def _total_livre() -> tuple[int, int]:
    d = shutil.disk_usage(DATA)
    return d.total, d.free


def folga() -> int:
    """Os bytes livres abaixo dos quais o worker não pega passo novo."""
    if v := os.environ.get("VVBUILDER_DISCO_FOLGA_GB"):
        return int(float(v) * GB)
    return int(min(30 * GB, _total_livre()[0] * 0.15))


def pouco() -> bool:
    try:
        return _total_livre()[1] < folga()
    except OSError:
        return False


def pastas() -> list[int]:
    """Os jobs com pasta neste worker."""
    try:
        nomes = os.listdir(os.path.join(DATA, "work"))
    except OSError:
        return []
    return sorted(int(m.group(1)) for n in nomes if (m := JOB.match(n)))[:5000]


def _guardar_midia(job_id: int) -> int:
    """Passa a mídia da evidência do job para evidencias/job-<id>/ (fica depois da faxina). Devolve os arquivos."""
    base = os.path.join(DATA, "work", f"job-{job_id}")
    destino = os.path.join(DATA, "evidencias", f"job-{job_id}")
    n = 0
    for sub in MIDIA:
        origem = os.path.join(base, sub)
        if not os.path.isdir(origem):
            continue
        for raiz, _, arquivos in os.walk(origem):
            for a in arquivos:
                de = os.path.join(raiz, a)
                if os.path.islink(de):
                    continue
                para = os.path.join(destino, os.path.basename(sub), os.path.relpath(de, origem))
                os.makedirs(os.path.dirname(para), exist_ok=True)
                shutil.move(de, para)
                n += 1
    return n


def limpar_jobs(ids: list, ocupados: set[int]) -> list[int]:
    """Apaga a pasta dos jobs que o orquestrador devolveu, menos a de um job com passo rodando aqui."""
    feitos = []
    for j in ids:
        try:
            job_id = int(j)
        except (TypeError, ValueError):
            continue
        pasta = os.path.join(DATA, "work", f"job-{job_id}")
        if job_id in ocupados or not os.path.isdir(pasta):
            continue
        _guardar_midia(job_id)
        shutil.rmtree(pasta, ignore_errors=True)
        if not os.path.exists(pasta):
            feitos.append(job_id)
    return feitos


def _du(caminhos: list[str]) -> int:
    existentes = [c for c in caminhos if os.path.exists(c)]
    if not existentes:
        return 0
    try:
        r = subprocess.run(["du", "-sk", "-c", *existentes], capture_output=True, text=True, timeout=600)
        ultima = r.stdout.strip().splitlines()[-1] if r.stdout.strip() else "0"
        return int(ultima.split()[0]) * 1024
    except (OSError, subprocess.SubprocessError, ValueError):
        return 0


def medir(docker: Callable[..., subprocess.CompletedProcess] | None = None) -> dict:
    """O uso por categoria (GB): as pastas dos jobs, a mídia guardada, os repositórios e o resto do volume do worker; com
    o Docker, imagens, contêineres, volumes e build cache como o `docker system df` conta."""
    work, evid = os.path.join(DATA, "work"), os.path.join(DATA, "evidencias")
    repos = [os.path.join(DATA, d) for d in ("repos", "bench")]
    try:
        outros = [os.path.join(DATA, n) for n in os.listdir(DATA) if n not in ("work", "evidencias", "repos", "bench")]
    except OSError:
        outros = []
    uso = {"jobs_gb": _du([work]) / GB, "pastas_de_job": len(pastas()), "evidencias_gb": _du([evid]) / GB,
           "repos_gb": _du(repos) / GB, "outros_gb": _du(outros) / GB,
           # Dentro de jobs_gb: as cópias do build pronto (/build-cache), que saem com a pasta do job.
           "build_cache_gb": _du(glob.glob(os.path.join(work, "job-*", ".build-cache"))) / GB}
    if docker is not None:
        try:
            r = docker("system", "df", "--format", "{{json .}}", timeout=120)
            for linha in r.stdout.splitlines():
                d = json.loads(linha)
                uso["docker_" + re.sub(r"\W+", "_", str(d.get("Type", "")).lower()).strip("_")] = {
                    "tamanho": d.get("Size"), "recuperavel": d.get("Reclaimable")}
        except Exception:  # noqa: BLE001 - sem o Docker (ou outro formato), fica só o volume
            pass
    return {k: round(v, 2) if isinstance(v, float) else v for k, v in uso.items()}


def estado() -> dict:
    """O que vai no heartbeat (carga.disco) e no /api/state."""
    try:
        total, livre = _total_livre()
    except OSError:
        return {}
    with _lock:
        uso = dict(_uso)
    return {"livre_gb": round(livre / GB, 1), "total_gb": round(total / GB, 1), "folga_gb": round(folga() / GB, 1),
            "pouco": livre < folga(), "uso": uso}


def _rodar(docker: Callable[..., subprocess.CompletedProcess], *args: str) -> subprocess.CompletedProcess:
    return docker(*args, timeout=600)


def _criada(texto: str) -> float | None:
    """O CreatedAt do `docker images` ("2026-11-03 02:10:00 +0000 UTC") em segundos; None se não der para ler."""
    from datetime import datetime
    try:
        return datetime.strptime(texto.strip()[:25], "%Y-%m-%d %H:%M:%S %z").timestamp()
    except ValueError:
        return None


def _em_uso(docker: Callable[..., subprocess.CompletedProcess]) -> set[str]:
    """Os ids das imagens que algum contêiner usa, rodando ou parado."""
    ids = _rodar(docker, "ps", "-aq", "--no-trunc").stdout.split()
    return set(_rodar(docker, "inspect", "--format", "{{.Image}}", *ids).stdout.split()) if ids else set()


def _imagens_velhas(docker: Callable[..., subprocess.CompletedProcess], imagem: str, mantidas: list[str]) -> list[str]:
    """As tags do VVBuilder que podem sair. Em cada repositório ficam a que está em uso, a mais recente além dela e as com
    menos de IMAGEM_MIN_H horas (vão para mantidas). Repositório de outro projeto não entra."""
    atual = _rodar(docker, "image", "inspect", "--format", "{{.Id}}", imagem).stdout.strip()
    if not atual:
        return []
    repo = imagem.rsplit(":", 1)[0] if ":" in imagem.rsplit("/", 1)[-1] else imagem
    usadas = _em_uso(docker) | {atual}
    lista = _rodar(docker, "images", "--no-trunc", "--format", "{{.Repository}}:{{.Tag}}\t{{.ID}}\t{{.CreatedAt}}").stdout
    por_repo: dict[str, list[tuple[str, float | None]]] = {}
    for linha in lista.split("\n"):
        partes = linha.strip().split("\t")
        if len(partes) < 2 or partes[0].endswith(":<none>") or partes[1].strip() in usadas:
            continue
        nome = partes[0].rsplit(":", 1)[0]
        # O "-agente" é a imagem do agente que acompanha a atual (agente_remoto.py).
        if (nome != repo and not NOSSAS.match(nome)) or partes[0] == f"{imagem}-agente":
            continue
        por_repo.setdefault(nome, []).append((partes[0], _criada(partes[2] if len(partes) > 2 else "")))
    agora, velhas = time.time(), []
    for tags in por_repo.values():
        # A mais recente fica (a de um build que ainda vai subir); sem data, conta como nova e fica.
        recente = max(tags, key=lambda t: t[1] if t[1] is not None else float("inf"))[0]
        for ref, criada in tags:
            nova = ref == recente or criada is None or agora - criada < IMAGEM_MIN_H * 3600
            (mantidas if nova else velhas).append(ref)
    return velhas


def faxina_docker(docker: Callable[..., subprocess.CompletedProcess], imagem: str, rotulo: str) -> list[str]:
    """Contêineres parados do sandbox, as versões antigas das imagens do VVBuilder sem contêiner, imagens sem tag e o
    build cache acima do limite. Nunca volume. Devolve o que fez, para o log."""
    feito = []
    r = _rodar(docker, "container", "prune", "-f", "--filter", f"label={rotulo}")
    if r.returncode == 0 and "Total reclaimed space" in r.stdout:
        feito.append("sandboxes parados: " + r.stdout.strip().splitlines()[-1].split(":", 1)[-1].strip())
    mantidas = []
    for ref in _imagens_velhas(docker, imagem, mantidas):
        # Sem -f: a imagem que algum contêiner usa (mesmo parado) fica.
        if _rodar(docker, "rmi", ref).returncode == 0:
            feito.append(f"imagem {ref}")
    if mantidas and feito:
        feito.append(f"mantidas (recentes): {', '.join(mantidas)}")
    r = _rodar(docker, "image", "prune", "-f")
    if r.returncode == 0 and "Total reclaimed space" in r.stdout:
        feito.append("imagens sem tag: " + r.stdout.strip().splitlines()[-1].split(":", 1)[-1].strip())
    limite = f"{int(CACHE_GB * 1024)}mb"
    r = _rodar(docker, "builder", "prune", "-f", "--max-used-space", limite)
    if r.returncode != 0:
        r = _rodar(docker, "builder", "prune", "-f", "--keep-storage", limite)
    if r.returncode == 0 and "Total" in r.stdout:
        feito.append(f"build cache acima de {CACHE_GB:g} GB: " + r.stdout.strip().splitlines()[-1].split(":", 1)[-1].strip())
    return feito


def loop(docker: Callable[..., subprocess.CompletedProcess] | None, imagem: str, rotulo: str, log: Callable[[str], None]) -> None:
    """Mede o uso a cada MEDIR_S e faz a faxina do Docker no começo, a cada FAXINA_S e logo que a folga acaba (no máximo
    uma vez por hora)."""
    global _ultima_faxina
    while True:
        agora = time.time()
        if docker is not None and (agora - _ultima_faxina > FAXINA_S or (pouco() and agora - _ultima_faxina > 3600)):
            _ultima_faxina = agora
            try:
                if feito := faxina_docker(docker, imagem, rotulo):
                    log("faxina do disco: " + "; ".join(feito))
            except Exception as e:  # noqa: BLE001
                log(f"faxina do disco falhou: {e}")
        try:
            uso = medir(docker)
            with _lock:
                _uso.clear()
                _uso.update(uso)
        except Exception as e:  # noqa: BLE001
            log(f"medir o disco falhou: {e}")
        time.sleep(MEDIR_S)
