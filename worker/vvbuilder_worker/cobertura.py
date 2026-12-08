"""A cobertura da issue (mecanismo "cobertura"): os nomes que a issue cita e que não aparecem no repositório.

A ideia é do check_answerable do Auto-Ontology da NVIDIA: antes de gastar o passo caro, conferir de graça se o que o
pedido nomeia existe na base. Aqui sem modelo: os nomes saem da issue por forma (o que vem entre crases, caminhos de
arquivo, rotas, identificadores em CamelCase ou snake_case) e cada um é procurado com git grep. O que não aparece vai no
fim do prompt do Planner, que decide se é coisa nova a criar, outro nome para algo que existe (e qual) ou uma dúvida que
muda o resultado, que vira "Decisão:". Sem nome descoberto, o prompt fica igual.
"""

from __future__ import annotations

import re
import subprocess

# Tetos: a issue longa não vira uma busca longa, e a seção não pesa no prompt.
MAX_NOMES = 30
MAX_MOSTRADOS = 12
MIN_TAMANHO = 4

_CRASES = re.compile(r"`([^`\n]{2,80})`")
_CAMINHO = re.compile(r"(?<![\w/.-])((?:[\w.-]+/)+[\w.-]+\.[A-Za-z]{1,6})(?![\w/])")
_ROTA = re.compile(r"(?<![\w/])(/[A-Za-z][\w-]*(?:/(?:\{[\w]+\}|:[\w]+|[\w-]+))+)")
_IDENT = re.compile(r"(?<![\w.])([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)(?![\w])")
# CamelCase com duas partes (ExigePaciente, getApiCatalog) ou snake_case (plan_step); palavra comum não entra.
_FORMA_DE_CODIGO = re.compile(r"^(?:[A-Za-z]*[a-z][A-Z][A-Za-z0-9]*|[A-Za-z0-9]+(?:_[A-Za-z0-9]+)+|[A-Z][a-z]+[A-Z][A-Za-z0-9]*)$")
_PARAM = re.compile(r"^(?:\{[\w]+\}|:[\w]+)$")


def nomes_da_issue(issue: str) -> list[str]:
    """Os nomes que a issue cita com cara de código, na ordem em que aparecem, sem repetir."""
    texto = issue or ""
    vistos: list[str] = []

    def add(nome: str) -> None:
        nome = nome.strip().strip(".,;:()[]'\"")
        if len(nome) >= MIN_TAMANHO and nome not in vistos and len(vistos) < MAX_NOMES:
            vistos.append(nome)

    for m in _CRASES.finditer(texto):
        trecho = m.group(1).strip()
        # Um comando ou uma frase entre crases não é um nome: só a palavra solta, o caminho ou a rota.
        if " " not in trecho:
            add(trecho)
    sem_crases = _CRASES.sub(" ", texto)
    for m in _CAMINHO.finditer(sem_crases):
        add(m.group(1))
    for m in _ROTA.finditer(sem_crases):
        add(m.group(1))
    for m in _IDENT.finditer(sem_crases):
        if _FORMA_DE_CODIGO.match(m.group(1).split(".")[-1]):
            add(m.group(1))
    return vistos


def _termo(nome: str) -> str:
    """O que procurar de um nome: da rota, o pedaço literal mais longo sem parâmetro (/pacientes/{id}/medicoes procura
    "medicoes"); de uma chamada com ponto, o último nome; de um caminho, ele inteiro."""
    if nome.startswith("/"):
        partes = [p for p in nome.split("/") if p and not _PARAM.match(p)]
        return max(partes, key=len) if partes else nome
    if "/" not in nome and "." in nome and not re.search(r"\.[A-Za-z]{1,6}$", nome):
        return nome.split(".")[-1]
    return nome


def _git(args: list[str], repo: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, timeout=60)


def descobertos(repo: str, nomes: list[str]) -> list[str]:
    """Os nomes que nem um arquivo versionado (pelo caminho) nem o conteúdo do repositório têm. Sem git, nada."""
    if not nomes:
        return []
    try:
        arquivos = _git(["ls-files"], repo)
        if arquivos.returncode != 0:
            return []
        caminhos = arquivos.stdout.splitlines()
        termos = {nome: _termo(nome) for nome in nomes}
        unicos = sorted(set(termos.values()))
        args = ["grep", "-I", "-F", "-o", "-h", "-i"]
        for t in unicos:
            args += ["-e", t]
        achados = _git(args, repo)
    except (OSError, subprocess.SubprocessError):
        return []
    if achados.returncode not in (0, 1):
        return []
    presentes = {linha.strip().lower() for linha in achados.stdout.splitlines()}
    fora: list[str] = []
    for nome, termo in termos.items():
        if termo.lower() in presentes:
            continue
        if "/" in termo and any(c == termo or c.endswith("/" + termo) for c in caminhos):
            continue
        fora.append(nome)
    return fora


def secao(fora: list[str], total: int) -> str:
    """O que vai no fim do prompt do Planner; vazio quando tudo o que a issue cita aparece no repositório."""
    if not fora:
        return ""
    mostrados = ", ".join(f"`{n}`" for n in fora[:MAX_MOSTRADOS]) + (f" e mais {len(fora) - MAX_MOSTRADOS}" if len(fora) > MAX_MOSTRADOS else "")
    return ("\n\n## Cobertura da issue\n\n"
            f"Dos {total} nomes com cara de código que a issue cita, estes não aparecem no repositório (nem como arquivo, "
            f"nem no conteúdo): {mostrados}.\n"
            "Antes de planejar, decida para cada um: é coisa nova que a issue pede para criar, é outro nome para algo que "
            "já existe (diga qual, no plano), ou é uma dúvida que muda o resultado. Só no último caso, e se o código não "
            "responder, termine com `Decisão: <pergunta>`.\n")


def com_cobertura(prompt: str, repo: str, issue: str, ligado: bool, log=None) -> str:
    """O prompt do Planner com a seção de cobertura no fim, quando o mecanismo está ligado e algum nome falta."""
    if not ligado:
        return prompt
    nomes = nomes_da_issue(issue)
    fora = descobertos(repo, nomes)
    if log and nomes:
        log(f"[worker] cobertura da issue: {len(nomes) - len(fora)} de {len(nomes)} nomes aparecem no repositório"
            + (f"; fora: {', '.join(fora[:MAX_MOSTRADOS])}" if fora else ""))
    return prompt + secao(fora, len(nomes))
