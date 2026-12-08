"""Mídia da rodada de evidências: GIF, PNG, MP4 e WebM que o agente grava em evidencias/midia/ na pasta do job (por
exemplo com o ps1-gravar, o jogo rodando no PCSX-Redux) vão para as evidências do job no painel.

Nada disso entra no repositório nem sai para fora do painel: a pasta fica no .git/info/exclude do job, e a entrega tira
do commit o que estiver lá. Só passa o arquivo cuja extensão e cujos primeiros bytes são de um desses formatos (um dump
da ROM ou da BIOS não passa), até MAX_ARQUIVO por arquivo e MAX_JOB no total, na ordem de nome; o resto é recusado com
o motivo no log e no resultado do passo.

O repositório que entrega vídeo (90 s em 1080p passam de 20 MB) sobe os tetos no vvbuilder.json, até o teto da máquina:

    "midia": {"max_arquivo_mb": 150, "max_job_mb": 400, "max_arquivos": 30}

O teto da máquina é TETO_ARQUIVO (200 MB), TETO_JOB (600 MB) e TETO_ARQUIVOS (60): o repositório pede, o código limita. O
painel guarda a mídia como data URL no artefato do job, então o teto é também o do banco.
"""

from __future__ import annotations

import base64
import json
import os
from typing import Callable

PASTA = "evidencias/midia"
MAX_ARQUIVO = 20 * 1024 * 1024
MAX_JOB = 60 * 1024 * 1024
MAX_ARQUIVOS = 20
# O que um repositório pode pedir, no máximo (o operador da máquina decide).
TETO_ARQUIVO = 200 * 1024 * 1024
TETO_JOB = 600 * 1024 * 1024
TETO_ARQUIVOS = 60

TIPOS = {".gif": "image/gif", ".png": "image/png", ".mp4": "video/mp4", ".webm": "video/webm"}


def tipo(nome: str, inicio: bytes) -> str | None:
    """O tipo MIME quando a extensão e a assinatura do arquivo batem, senão None."""
    ext = os.path.splitext(nome)[1].lower()
    if ext == ".gif" and inicio[:6] in (b"GIF87a", b"GIF89a"):
        return TIPOS[ext]
    if ext == ".png" and inicio[:8] == b"\x89PNG\r\n\x1a\n":
        return TIPOS[ext]
    if ext == ".mp4" and inicio[4:8] == b"ftyp":
        return TIPOS[ext]
    if ext == ".webm" and inicio[:4] == b"\x1a\x45\xdf\xa3":
        return TIPOS[ext]
    return None


def limites(repo: str) -> tuple[int, int, int]:
    """(bytes por arquivo, bytes por job, arquivos) para este repositório: o "midia" do vvbuilder.json, cortado no teto da
    máquina; sem ele, os padrões."""
    try:
        with open(os.path.join(repo, "vvbuilder.json"), encoding="utf-8") as f:
            pedido = json.load(f).get("midia")
    except (OSError, ValueError, AttributeError):
        pedido = None
    if not isinstance(pedido, dict):
        return MAX_ARQUIVO, MAX_JOB, MAX_ARQUIVOS

    def mb(chave: str, padrao: int, teto: int) -> int:
        v = pedido.get(chave)
        return min(int(v) * 1024 * 1024, teto) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else padrao

    n = pedido.get("max_arquivos")
    arquivos = min(int(n), TETO_ARQUIVOS) if isinstance(n, int) and not isinstance(n, bool) and n > 0 else MAX_ARQUIVOS
    return mb("max_arquivo_mb", MAX_ARQUIVO, TETO_ARQUIVO), mb("max_job_mb", MAX_JOB, TETO_JOB), arquivos


def ignorar(repo: str) -> None:
    """A pasta de mídia fica fora do git do job (nem diff nem commit)."""
    path = os.path.join(repo, ".git", "info", "exclude")
    if not os.path.isdir(os.path.join(repo, ".git")):
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    atual = ""
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            atual = f.read()
    linha = f"/{PASTA}/"
    if linha not in atual.splitlines():
        with open(path, "a", encoding="utf-8") as f:
            f.write(("\n" if atual and not atual.endswith("\n") else "") + linha + "\n")


def coletar(repo: str, log: Callable[[str], None], upload: Callable[[str, str, str], None]) -> dict | None:
    """Manda a mídia válida da pasta para as evidências do job (artefato "midia", em data URL). None sem a pasta."""
    pasta = os.path.join(repo, PASTA)
    if not os.path.isdir(pasta) or os.path.islink(pasta):
        return None
    max_arquivo, max_job, max_arquivos = limites(repo)
    enviados, recusados, total = [], [], 0
    for nome in sorted(os.listdir(pasta)):
        caminho = os.path.join(pasta, nome)
        if os.path.islink(caminho) or not os.path.isfile(caminho):
            recusados.append({"nome": nome, "motivo": "não é um arquivo comum"})
            continue
        tamanho = os.path.getsize(caminho)
        with open(caminho, "rb") as f:
            mime = tipo(nome, f.read(16))
        if mime is None:
            recusados.append({"nome": nome, "motivo": "não é GIF, PNG, MP4 nem WebM"})
        elif tamanho > max_arquivo:
            recusados.append({"nome": nome, "motivo": f"{tamanho // 1024} KB, acima de {max_arquivo // 1024} KB por arquivo"})
        elif total + tamanho > max_job:
            recusados.append({"nome": nome, "motivo": f"passaria de {max_job // 1024} KB no job"})
        elif len(enviados) >= max_arquivos:
            recusados.append({"nome": nome, "motivo": f"mais de {max_arquivos} arquivos"})
        else:
            with open(caminho, "rb") as f:
                upload(nome, "midia", f"data:{mime};base64," + base64.b64encode(f.read()).decode())
            total += tamanho
            enviados.append({"nome": nome, "tipo": mime, "bytes": tamanho})
    for r in recusados:
        log(f"[evidências] mídia recusada: {r['nome']} ({r['motivo']})")
    if enviados:
        log(f"[evidências] {len(enviados)} mídia(s) nas evidências do job, {total // 1024} KB")
    return {"arquivos": enviados, "recusados": recusados, "bytes": total}
