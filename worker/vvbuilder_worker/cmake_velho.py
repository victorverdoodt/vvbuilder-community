"""A configuração do CMake que aponta para ferramenta que não existe mais, consertada antes dos gates.

O CMakeCache.txt grava o caminho absoluto do gerador e dos compiladores. Quando o agente configura a build com uma
ferramenta de uma pasta temporária do passo dele (um venv em /tmp com o ninja), a pasta some no sandbox dos gates e a
build herdada falha sem nunca reconfigurar (DW3, job 471: CMAKE_MAKE_PROGRAM=/tmp/vbvenv/bin/ninja derrubou a suíte
inteira e gastou rodada de correção). O worker confere esses caminhos antes dos gates, no próprio sandbox deles. Cada
ferramenta sumida passa a apontar para a de mesmo nome no PATH (sem ela, a entrada sai do cache), e a detecção das
ferramentas (CMakeFiles/<versão>/) é apagada. O resto do cache fica, com os -D que o agente passou: como o
CMakeCache.txt ficou mais novo que o build.ninja ou o Makefile, até um `cmake --build` sozinho reconfigura antes de
compilar (testado com Ninja e Unix Makefiles no CMake 3.28), e os objetos (CMakeFiles/<alvo>.dir) e o ccache continuam
valendo. Só o que a build executa entra na conta; caminho de biblioteca opcional não reconfigura nada.
"""

from __future__ import annotations

import os
import re
import shutil
from typing import Callable

# As entradas que a build executa: gerador, compiladores, o launcher (ccache) e as ferramentas do link.
_FERRAMENTA = re.compile(
    r"^(CMAKE_MAKE_PROGRAM|CMAKE_[A-Z]+_COMPILER(?:_LAUNCHER|_AR|_RANLIB)?|CMAKE_LINKER|CMAKE_AR|CMAKE_RANLIB)(?::[A-Z]+)?=(/.*)$")
_PULAR = {".git", "node_modules", "CMakeFiles", ".venv", "venv", "__pycache__"}
_VERSAO = re.compile(r"^\d+\.\d+")  # CMakeFiles/3.28.3: o que o CMake detectou das ferramentas
PROFUNDIDADE = 4


def _ler(cache: str) -> list[str] | None:
    try:
        with open(cache, encoding="utf-8", errors="replace") as f:
            return f.read().splitlines()
    except OSError:
        return None


def sumidos(cache: str) -> list[str]:
    """As ferramentas do CMakeCache.txt cujo caminho absoluto não existe aqui ("NOME=caminho")."""
    out = []
    for linha in _ler(cache) or []:
        m = _FERRAMENTA.match(linha.strip())
        if m and not os.path.exists(m.group(2).strip()):
            out.append(f"{m.group(1)}={m.group(2).strip()}")
    return out


def consertar(cache: str) -> list[str]:
    """Troca cada ferramenta sumida pela de mesmo nome no PATH ou tira a entrada (com o comentário dela); devolve o que
    mudou ("NOME: velho -> novo")."""
    linhas, out, mudou = _ler(cache) or [], [], []
    for linha in linhas:
        m = _FERRAMENTA.match(linha.strip())
        if not m or os.path.exists(velho := m.group(2).strip()):
            out.append(linha)
            continue
        if novo := shutil.which(os.path.basename(velho)):
            out.append(linha.strip()[: m.start(2)] + novo)
        else:
            while out and out[-1].startswith("//"):  # a documentação da entrada sai junto, senão o CMake não lê
                out.pop()
            novo = "(redetectar)"
        mudou.append(f"{m.group(1)}: {velho} -> {novo}")
    if mudou:
        tmp = cache + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write("\n".join(out) + "\n")
        os.replace(tmp, cache)
    return mudou


def caches(raiz: str, profundidade: int = PROFUNDIDADE) -> list[str]:
    """Os CMakeCache.txt até `profundidade` pastas abaixo da raiz, sem seguir link (a geração do preparo é só leitura)."""
    if not os.path.isdir(raiz):
        return []
    out, base = [], raiz.rstrip(os.sep).count(os.sep)
    for pasta, dirs, arquivos in os.walk(raiz):
        if "CMakeCache.txt" in arquivos:
            out.append(os.path.join(pasta, "CMakeCache.txt"))
        if pasta.count(os.sep) - base >= profundidade:
            dirs[:] = []
        else:
            dirs[:] = sorted(d for d in dirs if d not in _PULAR)
    return out


def limpar(raizes: list[str], log: Callable[[str], None]) -> list[str]:
    """Conserta a configuração das builds com ferramenta sumida; devolve as pastas mexidas."""
    feitas = []
    for raiz in dict.fromkeys(r for r in raizes if r):
        for cache in caches(raiz):
            if not sumidos(cache):
                continue
            pasta = os.path.dirname(cache)
            try:
                mudou = consertar(cache)
                cmf = os.path.join(pasta, "CMakeFiles")
                for d in os.listdir(cmf) if os.path.isdir(cmf) else []:
                    if _VERSAO.match(d):
                        shutil.rmtree(os.path.join(cmf, d), ignore_errors=True)
            except OSError as e:
                log(f"[gates] a build em {pasta} aponta para ferramenta que não existe aqui ({', '.join(sumidos(cache))}) "
                    f"e não deu para consertar a configuração: {e}")
                continue
            log(f"[gates] a build em {pasta} apontava para ferramenta que não existe aqui ({'; '.join(mudou)}): o CMake "
                "reconfigura na próxima build com o resto do cache (os objetos e o ccache continuam)")
            feitas.append(pasta)
    return feitas
