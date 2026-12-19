"""O MCP kit (stdio): o ferramental de shell do problema, que não fica no contêiner do agente (vvpost/docs/decisoes/
0001-onde-roda-cada-mcp.md).

Roda no sandbox do job (o contêiner de ferramentas), que tem os kits da imagem do worker (kits.py) e as mesmas pastas do
agente (o job, a entrada só leitura, o caderno). O agente pede executar(ferramenta, argumentos) e recebe o código de
saída e o fim da saída; a ferramenta roda na pasta do job, e o que ela grava ali o agente vê. Só as ferramentas de KIT,
sem shell: nada de pipe, redirecionamento nem comando composto (o agente monta isso com os arquivos da pasta).

As regras do passo (esteira.yaml, desenvolver.ferramentas; o worker passa a do passo em VVBUILDER_KIT_REGRA, mcps.do_passo)
valem aqui por plugin: com permitir: ["plugin:vvpost-ferramenta-blender/*"], só as ferramentas do kit que esse plugin traz
aparecem e rodam (kits.permitido). O orquestrador confere de novo as ações do relay (relay_fila.conferir).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

from vvbuilder_worker import kits

# As ferramentas vêm dos manifestos dos kits da imagem (kits.py); a imagem do community não traz kit, e a lista fica vazia.
KIT = kits.executaveis()


def _regra() -> dict | None:
    try:
        regra = json.loads(os.environ.get("VVBUILDER_KIT_REGRA") or "null")
    except ValueError:
        # Uma regra que não se lê não libera nada: o passo fica sem as ferramentas do kit.
        return {"permitir": [], "bloquear": ["*"]}
    return regra if isinstance(regra, dict) else None


REGRA = _regra()
PRAZO_MAX_S = 840  # abaixo do timeout_s do catálogo (900); um kit com prazo_max_s (kits.py) vai até o dele
LINHAS = 200
CARACTERES = 20000

def _caminho(nome: str) -> str | None:
    e = KIT.get(nome) or {}
    if e.get("caminho"):
        return e["caminho"] if os.path.isfile(e["caminho"]) and os.access(e["caminho"], os.X_OK) else None
    return shutil.which(nome)


def permitida(nome: str) -> bool:
    e = KIT.get(nome)
    return e is not None and kits.permitido(nome, e.get("plugin"), REGRA)


def prazo_de(nome: str) -> int:
    """Quanto a ferramenta pode rodar: o prazo_max_s do kit dela, ou PRAZO_MAX_S."""
    return int((KIT.get(nome) or {}).get("prazo_s") or PRAZO_MAX_S)


def disponiveis() -> dict[str, str]:
    """As ferramentas do kit nesta máquina que a regra do passo deixa usar: nome -> uso."""
    return {n: e["uso"] for n, e in KIT.items() if permitida(n) and _caminho(n)}


def _ferramentas_mcp() -> list[dict]:
    return [
    {"name": "executar",
     "description": ("Roda uma ferramenta do kit na pasta do job e devolve o código de saída e o fim da saída. Sem shell: "
                     "ferramenta é o nome, argumentos é a lista. O que ela gravar na pasta do job fica para você."),
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["ferramenta"],
                     "properties": {"ferramenta": {"type": "string", "enum": sorted(disponiveis())},
                                    "argumentos": {"type": "array", "items": {"type": "string"}},
                                    "pasta": {"type": "string", "description": "subpasta do job onde rodar (padrão: o repositório)"},
                                    "prazo_s": {"type": "integer", "minimum": 1,
                                                "maximum": max([PRAZO_MAX_S, *map(prazo_de, disponiveis())]),
                                                "description": "segundos até parar a ferramenta (padrão: o prazo do kit dela)"}}}},
    {"name": "ferramentas", "description": "As ferramentas do kit desta máquina, com o uso de cada uma.",
     "inputSchema": {"type": "object", "additionalProperties": False, "properties": {}}},
    ]


def _dentro(raiz: str, pasta: str | None) -> str:
    if not pasta:
        return raiz
    destino = os.path.realpath(os.path.join(raiz, pasta))
    if destino != os.path.realpath(raiz) and not destino.startswith(os.path.realpath(raiz) + os.sep):
        raise ValueError("a pasta tem de ficar dentro do job")
    return destino


def executar(args: dict, raiz: str, *, obrigatoria: tuple[str, dict] | None = None) -> str:
    nome = args.get("ferramenta")
    if nome not in KIT:
        raise ValueError(f"ferramenta fora do kit: {nome}")
    if obrigatoria is not None:
        plugin, regra = obrigatoria
        if KIT[nome].get("plugin") != plugin or not kits.permitido(nome, plugin, regra):
            raise ValueError(f"{plugin}/{nome}: ferramenta indisponível ou bloqueada nesta etapa")
    elif not permitida(nome):
        plugin = KIT[nome].get("plugin")
        raise ValueError(f"{nome}{f' (do plugin {plugin})' if plugin else ''} está fora das regras deste passo (esteira.yaml, "
                         "desenvolver.ferramentas): libere com plugin:<id>/* em permitir")
    caminho = _caminho(nome)
    if not caminho:
        raise ValueError(f"{nome} não está nesta máquina")
    argumentos = args.get("argumentos") or []
    if not isinstance(argumentos, list) or not all(isinstance(a, str) for a in argumentos):
        raise ValueError("argumentos é uma lista de textos")
    teto = prazo_de(nome)
    prazo = min(int(args.get("prazo_s") or teto), teto)
    try:
        r = subprocess.run([caminho, *argumentos], cwd=_dentro(raiz, args.get("pasta")), stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", timeout=prazo)
        codigo, saida = r.returncode, r.stdout
    except subprocess.TimeoutExpired as e:
        codigo, saida = f"tempo esgotado ({prazo} s)", (e.stdout or "") if isinstance(e.stdout, str) else ""
    if obrigatoria is not None and codigo != 0:
        raise RuntimeError(f"{nome}: operação obrigatória falhou (saída {codigo})")
    linhas = saida.splitlines()[-LINHAS:]
    return f"saída {codigo}\n" + "\n".join(linhas)[-CARACTERES:]


def ferramentas(args: dict, raiz: str) -> str:
    def linha(n: str, uso: str) -> str:
        plugin = KIT[n].get("plugin")
        return f"- {n}{f' (plugin {plugin})' if plugin else ''}: {uso}"
    fora = sum(1 for n in KIT if not permitida(n) and _caminho(n))
    linhas = [linha(n, uso) for n, uso in sorted(disponiveis().items())] or ["nenhuma ferramenta do kit nesta máquina"]
    if fora:
        linhas.append(f"({fora} ferramenta(s) de kit fora das regras deste passo não aparecem e não podem ser chamadas.)")
    return "\n".join(linhas)


ACOES = {"executar": executar, "ferramentas": ferramentas}


def responder(msg: dict, raiz: str) -> dict | None:
    metodo, mid = msg.get("method"), msg.get("id")
    if mid is None:
        return None
    if metodo == "initialize":
        versao = (msg.get("params") or {}).get("protocolVersion") or "2025-06-18"
        res = {"protocolVersion": versao, "capabilities": {"tools": {}}, "serverInfo": {"name": "kit", "version": "1"}}
    elif metodo == "tools/list":
        res = {"tools": _ferramentas_mcp()}
    elif metodo == "tools/call":
        p = msg.get("params") or {}
        acao = ACOES.get(p.get("name"))
        if acao is None:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"ferramenta desconhecida: {p.get('name')}"}}
        try:
            res = {"content": [{"type": "text", "text": acao(p.get("arguments") or {}, raiz)}]}
        except (ValueError, OSError) as e:
            res = {"content": [{"type": "text", "text": f"{p.get('name')}: {e}"}], "isError": True}
    elif metodo == "ping":
        res = {}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"método desconhecido: {metodo}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": res}


def main() -> None:
    raiz = os.environ.get("VVBUILDER_KIT_RAIZ") or os.getcwd()
    for linha in sys.stdin:
        if not linha.strip():
            continue
        try:
            msg = json.loads(linha)
        except ValueError:
            continue
        if isinstance(msg, dict) and (resposta := responder(msg, raiz)) is not None:
            sys.stdout.write(json.dumps(resposta) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
