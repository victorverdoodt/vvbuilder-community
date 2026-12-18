"""Os kits da imagem do worker: ferramental de uma operação específica (PS1, vídeo...) que o motor não conhece.

Um kit é como um plugin do VVPost: uma pasta com um manifesto. A imagem com kits parte da imagem do worker e acrescenta,
para cada um, as camadas dele e o manifesto em PASTA/<id>/kit.json:

    {"id": "ps1", "nome": "Kit de PS1", "versao": "1.0.0", "descricao": "...", "plugin": "vvpost-ferramenta-ps1",
     "ferramentas": {"pcsx-redux": "como usar, em uma linha", "vv-ps1 iso": "um subcomando", "/opt/ps1/bin/x": "um caminho"},
     "notas": {"rea": "o que o agente do MCP rea precisa saber com este kit na máquina"}}

Em "ferramentas", a chave é o executável: o nome no PATH ("pcsx-redux"), o nome com um subcomando ("vv-ps1 iso", que
junta o uso dos subcomandos no executável vv-ps1) ou um caminho absoluto ("/opt/ps1/bin/x", o executável x, que não está
no PATH). "plugin" é o id do plugin do VVPost que traz o kit: as regras da esteira (desenvolver.ferramentas,
plugin:<id>/* ou plugin:<id>/<executável>) liberam ou bloqueiam as ferramentas do kit por ele (permitido()).

O MCP kit (kit_mcp.py) oferece as ferramentas de todos os kits que estão no PATH, e a nota de um MCP do catálogo
(mcps.py) ganha o texto que um kit põe para ele. A imagem publicada do community não traz kit nenhum.
"""

from __future__ import annotations

import json
import os
import re

PASTA = "/opt/vvbuilder-kits"
_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
_NOME_FERRAMENTA = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")
_SUBCOMANDO = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
_PLUGIN = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")
# O padrão plugin: da esteira (o mesmo de orchestrator/app/relay_regras.py, PLUGIN).
_PADRAO_PLUGIN = re.compile(r"^plugin:([a-z0-9-]+)/(\*|[a-z0-9_-]+)$")
USO_MAX = 1200
# O prazo de uma chamada do kit (prazo_max_s no kit.json): sem ele, o do MCP kit (kit_mcp.PRAZO_MAX_S); com ele, entre
# PRAZO_MIN_S e PRAZO_TETO_S. Um render longo passa dos 14 minutos padrão: o kit diz quanto o executável dele pode levar.
PRAZO_MIN_S = 60
PRAZO_TETO_S = 3600


def executavel(chave: str) -> tuple[str, str | None, str | None] | None:
    """(nome, caminho, subcomando) de uma chave de "ferramentas"; None para a que não é um executável. "vv-x render" é o
    vv-x com o subcomando render; "/opt/x/bin/y" é o y nesse caminho. Uma chave com mais que o subcomando (opções,
    caminhos, "rm -rf /") fica de fora."""
    if not isinstance(chave, str):
        return None
    partes = chave.split()
    if not partes or len(partes) > 2:
        return None
    primeiro, sub = partes[0], (partes[1] if len(partes) == 2 else None)
    if sub is not None and not _SUBCOMANDO.match(sub):
        return None
    caminho = None
    if primeiro.startswith("/"):
        caminho = os.path.normpath(primeiro)
        if caminho != primeiro.rstrip("/") or ".." in caminho.split("/"):
            return None
        primeiro = os.path.basename(caminho)
    return (primeiro, caminho, sub) if _NOME_FERRAMENTA.match(primeiro) else None


def _texto(v, limite: int) -> str:
    return v.strip()[:limite] if isinstance(v, str) else ""


def _ler(caminho: str) -> dict | None:
    try:
        with open(caminho, encoding="utf-8") as f:
            bruto = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(bruto, dict) or not _ID.match(str(bruto.get("id", ""))):
        return None
    ferramentas = bruto.get("ferramentas") if isinstance(bruto.get("ferramentas"), dict) else {}
    notas = bruto.get("notas") if isinstance(bruto.get("notas"), dict) else {}
    return {
        "id": bruto["id"],
        "nome": _texto(bruto.get("nome"), 80) or bruto["id"],
        "versao": _texto(bruto.get("versao"), 40),
        "descricao": _texto(bruto.get("descricao"), 400),
        "ferramentas": {n: _texto(u, 400) for n, u in ferramentas.items() if executavel(n) and _texto(u, 400)},
        "notas": {m: _texto(t, 6000) for m, t in notas.items() if isinstance(m, str) and _texto(t, 6000)},
        "plugin": bruto["plugin"] if isinstance(bruto.get("plugin"), str) and _PLUGIN.match(bruto["plugin"]) else None,
        "prazo_s": _prazo(bruto.get("prazo_max_s")),
    }


def _prazo(valor) -> int | None:
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        return None
    return min(max(int(valor), PRAZO_MIN_S), PRAZO_TETO_S)


def carregar(pasta: str | None = None) -> list[dict]:
    """Os manifestos válidos, em ordem de id. Pasta que falta ou manifesto quebrado só ficam de fora."""
    pasta = pasta or PASTA
    try:
        nomes = sorted(os.listdir(pasta))
    except OSError:
        return []
    kits = []
    for nome in nomes:
        kit = _ler(os.path.join(pasta, nome, "kit.json"))
        if kit and kit["id"] == nome:
            kits.append(kit)
    return kits


def executaveis(pasta: str | None = None) -> dict[str, dict]:
    """Os executáveis dos kits: nome -> {uso, kit, plugin, caminho, prazo_s}. Os subcomandos de um executável juntam o uso dele
    ("render: ... | script: ..."); o primeiro kit em ordem de id vence um nome repetido."""
    out: dict[str, dict] = {}
    for kit in carregar(pasta):
        for chave, uso in kit["ferramentas"].items():
            nome, caminho, sub = executavel(chave)  # type: ignore[misc]
            atual = out.get(nome)
            if atual is not None and atual["kit"] != kit["id"]:
                continue
            parte = f"{sub}: {uso}" if sub else uso
            if atual is None:
                out[nome] = {"uso": parte[:USO_MAX], "kit": kit["id"], "plugin": kit["plugin"], "caminho": caminho,
                             "prazo_s": kit["prazo_s"]}
            else:
                atual["uso"] = f"{atual['uso']} | {parte}"[:USO_MAX]
                atual["caminho"] = atual["caminho"] or caminho
    return out


def prazo_maior(pasta: str | None = None) -> int | None:
    """O maior prazo_max_s entre os kits desta máquina, ou None: o MCP kit espera ao menos esse tanto (mcps.para)."""
    return max((k["prazo_s"] for k in carregar(pasta) if k["prazo_s"]), default=None)


def ferramentas(pasta: str | None = None) -> dict[str, str]:
    """Nome e uso de cada executável dos kits (executaveis(), só o uso)."""
    return {nome: e["uso"] for nome, e in executaveis(pasta).items()}


def _casa_plugin(padrao: str, nome: str, plugin: str | None) -> bool:
    if padrao == "*":
        return True
    m = _PADRAO_PLUGIN.match(padrao)
    return bool(m and plugin and m[1] == plugin and (m[2] == "*" or m[2].replace("_", "-") == nome.replace("_", "-")))


def permitido(nome: str, plugin: str | None, regra: dict | None) -> bool:
    """A ferramenta de kit entra pela regra do passo (esteira.yaml, desenvolver.ferramentas)? Como as ferramentas de um
    MCP (relay_regras.kit_permitido no orquestrador), com o plugin do kit no lugar do nome: só liberada entra, por * ou
    plugin:<id>/* ou plugin:<id>/<executável> em permitir (um nome de ferramenta ou um perfil do VVPost não casa com
    kit), e bloquear vence. Sem regra, ou sem esses itens em permitir, nada: o plugin entra no passo quando a esteira o
    libera (desenvolver.ferramentas)."""
    if not isinstance(regra, dict) or not regra:
        return False
    de_ferramenta = lambda lista: [str(p) for p in lista or [] if not str(p).startswith("relay:")]  # noqa: E731
    if any(_casa_plugin(p, nome, plugin) for p in de_ferramenta(regra.get("bloquear"))):
        return False
    return any(_casa_plugin(p, nome, plugin) for p in de_ferramenta(regra.get("permitir")))


def nota(mcp: str, pasta: str | None = None) -> str:
    """O texto que os kits põem na nota do MCP `mcp`, um por kit, separados por espaço."""
    return " ".join(kit["notas"][mcp] for kit in carregar(pasta) if mcp in kit["notas"])
