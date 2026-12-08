"""Os anexos do canal do job (orchestrator/app/canal.py; vvpost/docs/decisoes/0002-canal-do-job.md), do lado do worker.

A mídia da evidência (evidencias/midia/, fora do git: captura do jogo) não vai para o repositório, mas o JSON de
evidência versionado a cita, e o teste do item confere que ela existe. Numa pasta limpa ou em outra máquina o arquivo
não está lá (job 532 do DW3: o teste do item 70 virou skipTest para caber nisso). Aqui:

- publicar: depois de code, fix e evidence, a mídia que um JSON de evidencias/ cita sobe para o canal do job, e o JSON
  ganha o sha256 ao lado do caminho: {"arquivo": "evidencias/midia/m6.gif", "sha256": "9f2c…"}.
- materializar: antes de cada passo, a mídia citada com sha256 que falta na pasta (ou que não confere) é baixada do
  canal para o mesmo caminho. O teste de hoje passa sem mudar uma linha. O que o canal não tem vira aviso com o motivo.

A mídia que o JSON já cita com o sha256 certo, gravada antes do canal (o DW3 já gravava o sha256 na evidência), também
sobe, uma vez por processo, da máquina que a tem: senão o canal nunca a recebe, e cada passo noutra pasta avisava que
ela não está lá (job 704: 48 avisos repetidos de m2-boot.gif e companhia).

Uma citação é um objeto JSON com exatamente um valor de texto em evidencias/midia/ (o "sha256", quando há, é dele).
"""

from __future__ import annotations

import hashlib
import json
import os
from typing import Callable, Iterator

PASTA = "evidencias"
MIDIA = "evidencias/midia/"
# O JSON de evidência que o worker lê e regrava (o resto é ignorado): o tamanho de um relatório, não de um dump.
JSON_MAX = 2 * 1024 * 1024
# Os sha256 que este processo já subiu ou viu chegar do canal: a mídia que confere não sobe de novo a cada passo.
_no_canal: set[str] = set()


def sha256(caminho: str) -> str:
    h = hashlib.sha256()
    with open(caminho, "rb") as f:
        for bloco in iter(lambda: f.read(1 << 20), b""):
            h.update(bloco)
    return h.hexdigest()


def _rel(valor: object) -> str | None:
    if not isinstance(valor, str):
        return None
    v = valor.strip()
    while v.startswith("./"):
        v = v[2:]
    if not v.startswith(MIDIA) or v.endswith("/") or ".." in v.split("/") or "\\" in v:
        return None
    return v


def _citacoes(valor: object) -> Iterator[tuple[dict, str]]:
    """(objeto, caminho) de cada objeto do JSON que cita uma mídia só."""
    if isinstance(valor, dict):
        caminhos = [c for c in (_rel(v) for k, v in valor.items() if k != "sha256") if c]
        if len(caminhos) == 1:
            yield valor, caminhos[0]
        for v in valor.values():
            yield from _citacoes(v)
    elif isinstance(valor, list):
        for v in valor:
            yield from _citacoes(v)


def jsons(repo: str) -> Iterator[tuple[str, object]]:
    """(caminho relativo, conteúdo) dos JSONs de evidencias/, fora da pasta de mídia."""
    raiz = os.path.join(repo, PASTA)
    if not os.path.isdir(raiz) or os.path.islink(raiz):
        return
    for pasta, dirs, arquivos in os.walk(raiz):
        dirs[:] = sorted(d for d in dirs if not os.path.islink(os.path.join(pasta, d)) and os.path.relpath(os.path.join(pasta, d), repo) + "/" != MIDIA)
        for nome in sorted(arquivos):
            caminho = os.path.join(pasta, nome)
            if not nome.lower().endswith(".json") or os.path.islink(caminho) or os.path.getsize(caminho) > JSON_MAX:
                continue
            try:
                with open(caminho, encoding="utf-8") as f:
                    yield os.path.relpath(caminho, repo), json.load(f)
            except (OSError, ValueError):
                continue


def _arquivo(repo: str, rel: str) -> str | None:
    """O caminho na pasta do job, se é um arquivo comum dentro dela."""
    caminho = os.path.join(repo, rel)
    real = os.path.realpath(caminho)
    if not real.startswith(os.path.realpath(repo) + os.sep) or os.path.islink(caminho) or not os.path.isfile(caminho):
        return None
    return caminho


def garantir(caminho: str, rel: str, sha: str, subir: Callable[[str, bytes], str] | None, log: Callable[[str], None]) -> bool:
    """A mídia que confere com o sha256 do JSON vai para o canal, se este processo ainda não a mandou. True se está lá."""
    if sha in _no_canal:
        return True
    if subir is None:
        return False
    with open(caminho, "rb") as f:
        devolvido = subir(os.path.basename(rel), f.read())
    if devolvido != sha:
        log(f"[canal] {rel}: o orquestrador guardou {str(devolvido)[:12]}, esperado {sha[:12]}")
        return False
    _no_canal.add(sha)
    return True


def _intocado(rel_json: str, dados: object, versionado: Callable[[str], str | None] | None) -> bool:
    """O JSON é o mesmo da versão do commit (o agente não o mudou): o canal não o regrava. Job 704 do DW3 (26/11): o
    sha256 que o canal acrescentava em evidencias/recomp.json, já versionado na principal, aparecia no diff a cada gate e o
    Revisor cobrava a volta à principal sem fim."""
    if versionado is None:
        return False
    try:
        texto = versionado(rel_json)
        return texto is not None and json.loads(texto) == dados
    except (RuntimeError, ValueError, OSError):
        return False


def publicar(repo: str, subir: Callable[[str, bytes], str], log: Callable[[str], None],
             versionado: Callable[[str], str | None] | None = None) -> dict[str, str]:
    """Sobe a mídia citada que ainda não tem o sha256 certo no JSON e o grava lá. Devolve {caminho: sha256}.
    versionado(rel) dá o texto do JSON no commit da pasta (None se não existe): o JSON igual ao do commit só tem a mídia
    enviada ao canal, sem ganhar o sha256."""
    feitos: dict[str, str] = {}
    for rel_json, dados in list(jsons(repo)):
        if _intocado(rel_json, dados, versionado):
            for objeto, rel in _citacoes(dados):
                caminho = _arquivo(repo, rel)
                if caminho is not None:
                    garantir(caminho, rel, objeto.get("sha256") or sha256(caminho), subir, log)
            continue
        mudou = False
        for objeto, rel in _citacoes(dados):
            caminho = _arquivo(repo, rel)
            if caminho is None:
                continue
            sha = feitos.get(rel) or sha256(caminho)
            if objeto.get("sha256") == sha:
                garantir(caminho, rel, sha, subir, log)
                continue
            if rel not in feitos:
                with open(caminho, "rb") as f:
                    devolvido = subir(os.path.basename(rel), f.read())
                if devolvido != sha:
                    log(f"[canal] {rel}: o orquestrador guardou {str(devolvido)[:12]}, esperado {sha[:12]}; o JSON fica sem o sha256")
                    continue
                feitos[rel] = sha
                _no_canal.add(sha)
            objeto["sha256"] = sha
            mudou = True
        if mudou:
            with open(os.path.join(repo, rel_json), "w", encoding="utf-8") as f:
                json.dump(dados, f, ensure_ascii=False, indent=2)
                f.write("\n")
    if feitos:
        log(f"[canal] {len(feitos)} mídia(s) da evidência no canal do job; o sha256 foi gravado no JSON que as cita")
    return feitos


def materializar(repo: str, baixar: Callable[[str], bytes | None], log: Callable[[str], None],
                 subir: Callable[[str, bytes], str] | None = None) -> list[str]:
    """Baixa do canal a mídia citada com sha256 que falta ou não confere; a que já está na pasta e confere sobe, se o
    canal ainda não a recebeu deste processo. Devolve os avisos do que não deu."""
    avisos: list[str] = []
    vistos: set[str] = set()
    baixados = subidos = 0
    for rel_json, dados in jsons(repo):
        for objeto, rel in _citacoes(dados):
            sha = objeto.get("sha256")
            if not isinstance(sha, str) or len(sha) != 64 or rel in vistos:
                continue
            vistos.add(rel)
            caminho = os.path.join(repo, rel)
            if os.path.realpath(caminho) != os.path.join(os.path.realpath(repo), rel):
                avisos.append(f"{rel} (citado em {rel_json}) aponta para fora da pasta do job; não foi baixado")
                continue
            if os.path.isfile(caminho) and not os.path.islink(caminho) and sha256(caminho) == sha:
                try:
                    if sha not in _no_canal and garantir(caminho, rel, sha, subir, log):
                        subidos += 1
                except Exception as e:  # o canal fora do ar não para o passo: a mídia está na pasta
                    log(f"[canal] {rel}: não subiu para o canal: {e}")
                continue
            conteudo = baixar(sha)
            if conteudo is None:
                avisos.append(f"o anexo {sha[:12]} de {rel} (citado em {rel_json}) não está no canal de nenhum job deste repositório")
                continue
            if hashlib.sha256(conteudo).hexdigest() != sha:
                avisos.append(f"o anexo {sha[:12]} de {rel} veio do canal com outro conteúdo; não foi gravado")
                continue
            os.makedirs(os.path.dirname(caminho), exist_ok=True)
            if os.path.islink(caminho):
                os.remove(caminho)
            with open(caminho, "wb") as f:
                f.write(conteudo)
            baixados += 1
            _no_canal.add(sha)
    if subidos:
        log(f"[canal] {subidos} mídia(s) da evidência que já estava(m) na pasta foi(ram) para o canal")
    if baixados:
        log(f"[canal] {baixados} mídia(s) citada(s) na evidência baixada(s) do canal para a pasta do job")
    for a in avisos:
        log(f"[canal] {a}")
    return avisos
