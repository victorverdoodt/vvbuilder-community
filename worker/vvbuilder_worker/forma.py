"""A forma do código que o repositório declara no vvbuilder.json (`forma`): teto de tamanho por arquivo e o mapa das áreas.

Arquivo pequeno, um por caso de uso, e um mapa que diz em qual arquivo está cada coisa: o agente abre só o que interessa
em vez de ler um arquivo grande inteiro ou listar pastas para se achar. No benchmark do acme-api (três
tarefas, três rodadas cada), os slices divididos em até 10 KB com o mapa no AGENTS.md custaram de 19% a 73% menos que o
DDD e de 3% a 41% menos que os slices sem divisão. Sem gate, a regra se perde no primeiro arquivo que cresce ou na
primeira área nova fora do mapa; com ele, o Fixer recebe a lista do que dividir ou mapear.

    "forma": {
      "tetoKb": 10,
      "pastas": ["src", "tests"],
      "extensoes": [".cs"],
      "ignorar": ["/Infra/Migrations/"],
      "mapa": { "arquivo": "AGENTS.md", "areas": "src/Api/Features" }
    }

`mapa` é opcional: cada pasta de `areas` tem uma linha no arquivo que começa com `- <Área>: ` e cita cada arquivo dela
entre crases (`` `Arquivo.cs` ``).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

# Saída de build, dependências e código gerado: ninguém lê nem escreve à mão.
_SEMPRE_FORA = {"bin", "obj", "node_modules", ".git", "dist", "build", "out", ".next", "gen", "generated", "__pycache__"}


@dataclass
class Forma:
    teto_kb: int
    pastas: list[str]
    extensoes: list[str]
    ignorar: list[str] = field(default_factory=list)
    mapa_arquivo: str | None = None
    mapa_areas: str | None = None


def parse(raw: Any, arquivo: str) -> Forma | None:
    """O bloco `forma` do vvbuilder.json, ou None sem ele. Erro de formato vira ValueError com a mensagem para o painel."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError(f"{arquivo}: forma deve ser um objeto")

    def textos(nome: str, padrao: list[str]) -> list[str]:
        v = raw.get(nome, padrao)
        if not isinstance(v, list) or not all(isinstance(x, str) and x for x in v):
            raise ValueError(f"{arquivo}: forma.{nome} deve ser uma lista de textos")
        return v

    teto = raw.get("tetoKb")
    if not isinstance(teto, int) or isinstance(teto, bool) or teto <= 0:
        raise ValueError(f"{arquivo}: forma.tetoKb deve ser um inteiro positivo (o teto de cada arquivo, em KB)")
    extensoes = textos("extensoes", [])
    if not extensoes:
        raise ValueError(f"{arquivo}: forma.extensoes deve dizer quais arquivos contam (ex.: [\".cs\"])")
    mapa = raw.get("mapa")
    if mapa is not None and not (isinstance(mapa, dict) and isinstance(mapa.get("arquivo"), str) and isinstance(mapa.get("areas"), str)):
        raise ValueError(f"{arquivo}: forma.mapa deve ter arquivo (ex.: AGENTS.md) e areas (a pasta com uma pasta por área)")
    return Forma(teto, textos("pastas", ["."]), [e if e.startswith(".") else "." + e for e in extensoes], textos("ignorar", []),
                 mapa["arquivo"] if mapa else None, mapa["areas"] if mapa else None)


def descrever(f: Forma) -> str:
    """A regra em uma linha, para o prompt do Coder e do Fixer."""
    onde = ", ".join(f"`{p}`" for p in f.pastas)
    fora = f" (fora {', '.join(f'`{i}`' for i in f.ignorar)})" if f.ignorar else ""
    texto = (f"- Forma do código: arquivo {'/'.join(f'`{e}`' for e in f.extensoes)} em {onde} tem no máximo {f.teto_kb} KB{fora}; "
             "passou, divida por caso de uso (um arquivo por fluxo)")
    if f.mapa_arquivo:
        texto += (f". Cada arquivo de `{f.mapa_areas}/<Área>/` aparece entre crases na linha `- <Área>: ` do `{f.mapa_arquivo}`: "
                  "arquivo novo ou área nova entra no mapa")
    return texto


def _rel(repo: str, caminho: str) -> str:
    return "/" + os.path.relpath(caminho, repo).replace(os.sep, "/")


def grandes(repo: str, f: Forma) -> list[str]:
    teto = f.teto_kb * 1024
    achados: list[str] = []
    for pasta in f.pastas:
        for raiz, dirs, nomes in os.walk(os.path.join(repo, pasta)):
            dirs[:] = sorted(d for d in dirs if d not in _SEMPRE_FORA)
            for nome in sorted(nomes):
                caminho = os.path.join(raiz, nome)
                rel = _rel(repo, caminho)
                if os.path.splitext(nome)[1] not in f.extensoes or any(i in rel for i in f.ignorar):
                    continue
                tamanho = os.path.getsize(caminho)
                if tamanho > teto:
                    achados.append(f"{rel[1:]} ({tamanho / 1024:.1f} KB)")
    return achados


def fora_do_mapa(repo: str, f: Forma) -> list[str]:
    if not f.mapa_arquivo or not f.mapa_areas:
        return []
    caminho = os.path.join(repo, f.mapa_arquivo)
    if not os.path.exists(caminho):
        return [f"{f.mapa_arquivo} não existe"]
    linhas = open(caminho, encoding="utf-8").read().splitlines()
    base = os.path.join(repo, f.mapa_areas)
    if not os.path.isdir(base):
        return [f"{f.mapa_areas} não existe"]
    faltam: list[str] = []
    for area in sorted(d for d in os.listdir(base) if os.path.isdir(os.path.join(base, d)) and d not in _SEMPRE_FORA):
        linha = next((l for l in linhas if l.startswith(f"- {area}: ")), "")
        for nome in sorted(os.listdir(os.path.join(base, area))):
            if os.path.splitext(nome)[1] in f.extensoes and f"`{nome}`" not in linha:
                faltam.append(f"{area}/{nome}")
    return faltam


def conferir(repo: str, f: Forma) -> tuple[bool, str]:
    """O resultado do gate e o texto que vai para o Fixer: o que dividir e o que pôr no mapa."""
    partes: list[str] = []
    if g := grandes(repo, f):
        partes.append(f"Acima de {f.teto_kb} KB; divida por caso de uso (classe partial, um arquivo por fluxo): " + ", ".join(g))
    if m := fora_do_mapa(repo, f):
        partes.append(f"Fora do mapa no {f.mapa_arquivo} (na linha `- <Área>: `, entre crases): " + ", ".join(m))
    if not partes:
        return True, f"todo arquivo até {f.teto_kb} KB" + (f" e no mapa do {f.mapa_arquivo}" if f.mapa_arquivo else "")
    return False, "\n".join(partes)
