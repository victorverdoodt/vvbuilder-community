"""A entrada do repositório: arquivos do usuário que o agente lê e que nunca vão para o repositório.

O caso é o benchmark de engenharia reversa: a ROM e a BIOS do PlayStation que o usuário tem, um dump, um binário de
fora. Ficam na máquina do worker, em <WORKER_DATA>/entrada/<repositório>/, copiados por quem opera a máquina (são grandes
demais para passar pelo painel: uma imagem de CD de PS1 tem uns 650 MB). O sandbox do job os vê só para leitura em
/entrada (sandbox.py); no modo processo, o agente lê a própria pasta.

O prompt diz o que há na entrada (nome, tamanho e sha256) e que nada dela entra no commit. A guarda confirma: arquivo
novo ou mudado no repositório com o mesmo tamanho e o mesmo sha256 de um da entrada sai da rodada antes do patch, e a
rodada perde a aprovação automática, como quem mexe nos gates.

Repositórios ligados (ligar_repositorios): quando o gerente registra um recurso "repositorio" no projeto (orquestrador
faltantes.py), o worker clona o repositório, raso e só leitura, em <entrada>/repos/<dono__nome>, com o token do passo (a
instalação do GitHub precisa alcançá-lo), antes do sandbox subir; o agente o vê em /entrada/repos/<dono__nome>. É a entrega
que precisa ver outro produto (gravar um app para um vídeo) sem o sandbox ganhar saída nem segredo.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
from typing import Callable

DATA = os.environ.get("WORKER_DATA", "/data")
DIR = os.path.join(DATA, "entrada")
SANDBOX_DIR = "/entrada"

_hashes: dict[tuple[str, int, float], str] = {}


def nome(repo: str) -> str:
    """O nome da pasta do repositório na entrada: "dono/repo" vira "dono__repo"."""
    return re.sub(r"[^A-Za-z0-9._-]", "_", repo.replace("/", "__"))


def pasta_repo(repo: str | None) -> str | None:
    """A pasta da entrada do repositório na máquina do worker, quando existe e tem algum arquivo (ou um repositório ligado)."""
    if not repo:
        return None
    d = os.path.join(DIR, nome(repo))
    try:
        return d if any(os.path.isfile(os.path.join(d, f)) for f in os.listdir(d)) or repositorios(d) else None
    except OSError:
        return None


REPOS = "repos"


def repositorios(pasta: str | None) -> list[str]:
    """Os repositórios ligados na entrada (as subpastas de repos/ com um .git)."""
    if not pasta:
        return []
    d = os.path.join(pasta, REPOS)
    try:
        return sorted(f for f in os.listdir(d) if os.path.isdir(os.path.join(d, f, ".git")))
    except OSError:
        return []


def ligar_repositorios(task: dict, git: Callable[..., str], log: Callable[[str], None]) -> list[str]:
    """Clona (ou atualiza) na entrada do repositório do job cada recurso "repositorio" que o orquestrador mandou no passo
    (task["recursos"]), raso, com o token do passo. Devolve os que ficaram prontos; o que falhar fica no log, não para o passo."""
    refs = [str(r.get("ref")) for r in task.get("recursos") or [] if isinstance(r, dict) and r.get("tipo") == "repositorio" and r.get("ref")]
    if not refs:
        return []
    repo = (task.get("repo") or {}).get("name") or (task.get("job") or {}).get("repo")
    base = os.path.join(DIR, nome(repo or ""), REPOS)
    os.makedirs(base, exist_ok=True)
    prontos = []
    for ref in refs:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", ref) or any(set(parte) <= {"."} for parte in ref.split("/")):
            log(f"[entrada] repositório ligado com nome inválido: {ref}")
            continue
        destino = os.path.join(base, nome(ref))
        try:
            if os.path.isdir(os.path.join(destino, ".git")):
                git(["-C", destino, "fetch", "-q", "--depth", "1", "origin"], base, task.get("repo"))
                git(["-C", destino, "reset", "-q", "--hard", "FETCH_HEAD"], base, None)
            else:
                git(["clone", "-q", "--depth", "1", f"https://github.com/{ref}.git", destino], base, task.get("repo"))
            prontos.append(nome(ref))
        except RuntimeError as e:
            log(f"[entrada] repositório {ref} não ligado: {str(e).splitlines()[-1][:200]}")
    return prontos


def local(task: dict) -> str | None:
    """Onde o passo lê a entrada: /entrada no sandbox (quando foi montada), a pasta do worker no modo processo."""
    if os.environ.get("VVBUILDER_INSIDE_SANDBOX"):
        return os.environ.get("VVBUILDER_ENTRADA") or None
    return pasta_repo((task.get("repo") or {}).get("name") or (task.get("job") or {}).get("repo"))


def sha256(path: str) -> str:
    st = os.stat(path)
    key = (path, st.st_size, st.st_mtime)
    if key not in _hashes:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        _hashes[key] = h.hexdigest()
    return _hashes[key]


def arquivos(pasta: str | None) -> list[dict]:
    """Os arquivos da entrada (sem subpastas), com tamanho e sha256."""
    if not pasta:
        return []
    out = []
    for f in sorted(os.listdir(pasta)):
        p = os.path.join(pasta, f)
        if os.path.isfile(p) and not f.startswith("."):
            out.append({"nome": f, "caminho": p, "tamanho": os.path.getsize(p), "sha256": sha256(p)})
    return out


def nota(itens: list[dict], repos: list[str] | None = None, local_: str | None = None) -> str:
    """O parágrafo do prompt sobre a entrada (os arquivos e os repositórios ligados), ou "" sem nada nela."""
    if not itens and not repos:
        return ""
    linhas = "\n".join(f"- {i['caminho']} ({i['tamanho']} bytes, sha256 {i['sha256']})" for i in itens)
    texto = ""
    if itens:
        texto = ("Entrada do usuário, só para leitura: os arquivos abaixo são dele e o projeto precisa deles, mas nenhum "
                 "deles nem pedaço extraído deles (setores, arquivos de dentro do disco, código desmontado copiado inteiro) "
                 "entra no repositório. O código lê o caminho em tempo de execução; os testes que dependem deles pulam quando "
                 "o arquivo não está lá.\n" + linhas)
    if repos:
        onde = os.path.join(local_ or SANDBOX_DIR, REPOS)
        texto += ("\n\n" if texto else "") + ("Repositórios ligados ao projeto pelo gerente, só para leitura, em " + onde + ": "
                                                + ", ".join(repos) + ". Leia, suba e grave o que precisar deles; nada deles entra "
                                                "neste repositório além do que a entrega exige (e com a origem anotada).")
    return texto


def guarda(repo: str, itens: list[dict], log: Callable[[str], None]) -> list[str]:
    """Tira da rodada o arquivo novo ou mudado que é cópia de um da entrada. Devolve os caminhos tirados."""
    if not itens:
        return []
    tamanhos = {i["tamanho"]: [] for i in itens}
    for i in itens:
        tamanhos[i["tamanho"]].append(i)
    r = subprocess.run(["git", "status", "--porcelain", "-z", "--untracked-files=all"], cwd=repo, capture_output=True, text=True)
    campos = r.stdout.split("\0")
    caminhos, k = [], 0
    while k < len(campos):
        c = campos[k]
        k += 1
        if len(c) < 4:
            continue
        if c[0] in "RC":
            k += 1  # o caminho de origem do renome vem no campo seguinte
        caminhos.append(c[3:])
    tirados = []
    for rel in caminhos:
        p = os.path.join(repo, rel)
        if not os.path.isfile(p) or os.path.islink(p):
            continue
        iguais = tamanhos.get(os.path.getsize(p))
        if not iguais or sha256(p) not in {i["sha256"] for i in iguais}:
            continue
        subprocess.run(["git", "rm", "-q", "--cached", "--ignore-unmatch", "--", rel], cwd=repo, capture_output=True)
        os.remove(p)
        tirados.append(rel)
    if tirados:
        log(f"[worker] a rodada copiou arquivo da entrada do usuário para o repositório; saiu do patch: {', '.join(tirados)}")
    return tirados
