"""O ambiente em que o Gate 3 roda os cenários do contrato, e as variáveis que apontam para a aplicação do job.

O `--var NOME=valor` do `vvpost run` troca o valor de uma variável só nos ambientes que a declaram, e o `{{VAR}}` dentro
do valor de um ambiente não é resolvido por ele. No teste de aceite da central (14/12) o gate rodava
`--env vvbuilder --var BASE_URL=...`, mas o workspace só tinha o ambiente `local`, e o conector usava `{{RESERVAS_URL}}`:
"environment doesn't exist", e, com o ambiente criado, os cenários iam para a porta fixa do `local` (ECONNREFUSED). O
Fixer gastou umas rodadas (US$ 11) corrigindo o que não estava no código.

Aqui: o ambiente do projeto quando ele existe; senão, o `local` (ou o primeiro) do workspace, sem gravar nada no
repositório. E o `--var` vai para cada variável que um conector ou fluxo usa na baseUrl, além do BASE_URL de sempre.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Callable, Iterator

PADRAO = "BASE_URL"
_VAR = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
_BASE = re.compile(r"base[_-]?url", re.I)
# No .obk o conector pode vir numa linha só (config={"baseUrl":"{{BASE_URL}}","auth":{"token":"{{API_TOKEN}}"}}, a
# conversão do passo spec): só o valor do baseUrl conta, não as outras variáveis da linha.
_BASE_VALOR = re.compile(r"""base[_-]?url["']?\s*[:=]?\s*["']?((?:\{\{[^}]*\}\}|[^"',\s{}])+)""", re.I)
_PULAR = {"node_modules", "environments", "docs"}


def escolher(ws: str, env_id: str, log: Callable[[str], None] | None = None) -> str:
    """O ambiente em que os cenários rodam: o do projeto, ou, quando o workspace não o tem, o `local` (ou o primeiro)."""
    from . import steps

    existentes = steps.ambientes_do_workspace(ws) if os.path.isdir(ws) else []
    if env_id in existentes or not existentes:
        return env_id
    outro = next((e for e in existentes if e == "local"), None) or next((e for e in existentes if "local" in e), existentes[0])
    if log is not None:
        log(f"[gates] o ambiente `{env_id}` não existe no workspace ({', '.join(existentes)}): os cenários rodam no `{outro}`, "
            "com as URLs dos conectores trocadas pela da aplicação do job")
    return outro


def _textos(valor: Any, chave: str = "") -> Iterator[str]:
    """Os valores de texto de campos baseUrl (em qualquer nível) de um JSON."""
    if isinstance(valor, dict):
        for k, v in valor.items():
            yield from _textos(v, str(k))
    elif isinstance(valor, list):
        for v in valor:
            yield from _textos(v, chave)
    elif isinstance(valor, str) and _BASE.fullmatch(chave):
        yield valor


def variaveis_de_url(ws: str) -> list[str]:
    """As variáveis que os conectores e fluxos do workspace usam na baseUrl ({{RESERVAS_URL}}), com o BASE_URL sempre."""
    nomes = {PADRAO}
    if not os.path.isdir(ws):
        return [PADRAO]
    for raiz, dirs, arquivos in os.walk(ws):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in _PULAR]
        for n in arquivos:
            caminho = os.path.join(raiz, n)
            try:
                if n.endswith(".json"):
                    with open(caminho, encoding="utf-8") as f:
                        textos = list(_textos(json.load(f)))
                elif n.endswith(".obk"):
                    with open(caminho, encoding="utf-8") as f:
                        textos = [m.group(1) for l in f.read().splitlines() for m in _BASE_VALOR.finditer(l)]
                else:
                    continue
            except (OSError, ValueError):
                continue
            for t in textos:
                nomes.update(_VAR.findall(t))
    return sorted(nomes)


def argumentos(ws: str, port: int, host: str = "127.0.0.1") -> list[str]:
    """Os --var do vvpost run/doctor: cada variável de URL aponta para a aplicação do job. Variável que o ambiente não
    declara o CLI ignora, então mandar a mais não muda nada."""
    out: list[str] = []
    for nome in variaveis_de_url(ws):
        out += ["--var", f"{nome}=http://{host}:{port}"]
    return out
