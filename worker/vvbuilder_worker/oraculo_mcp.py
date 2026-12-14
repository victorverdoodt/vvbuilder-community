"""O MCP oraculo (stdio): as ferramentas ghidra, recomp e rodar_jogo, que perguntam ao oráculo do projeto (ext_oraculo.py) pelo portão.

Roda dentro do sandbox, iniciado pela CLI do agente (mcps.CATALOGO["oraculo"]). O endereço do portão, com o token do job,
vem em VVBUILDER_ORACULO_URL. O PNG da captura é gravado dentro da pasta do job (VVBUILDER_VISAO_RAIZ), nunca fora dela.
"""

from __future__ import annotations

import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request

FERRAMENTAS = [
    {"name": "ghidra",
     "description": ("Consulta o projeto do Ghidra já analisado do jogo: decompilar (o C da função), desmontar (n instruções), "
                     "xrefs (quem referencia o endereço) ou simbolos (filtro com * e ?)."),
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["modo", "alvo"],
                     "properties": {"modo": {"type": "string", "enum": ["decompilar", "desmontar", "xrefs", "simbolos"]},
                                    "alvo": {"type": "string", "description": "0x80012345, nome de função ou filtro"},
                                    "n": {"type": "integer", "description": "limite de linhas (padrão 40)"},
                                    "programa": {"type": "string", "description": (
                                        "um overlay do projeto (CARDGAME.PRO); sem ele, o executável principal e os "
                                        "overlays que cobrem o endereço, cada resposta com o nome do programa")}}}},
    {"name": "recomp",
     "description": ("O C gerado da recompilação que de fato roda: a função f_<SEG>_<ENDEREÇO> (do executável principal ou "
                     "de um overlay), com quem a chama (direto e por dw3_call) e o que ela chama. Use quando o Ghidra não "
                     "tiver a rotina, ou para ver o código que o override vai substituir."),
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["alvo"],
                     "properties": {"alvo": {"type": "string", "description": "0x800A387C ou f_CARDGAME_800A387C"},
                                    "segmento": {"type": "string", "description": "MAIN, CARDGAME, FIGHTSTG... (filtra)"},
                                    "corpo": {"type": "boolean", "description": "false: só chamadores e chamados"}}}},
    {"name": "rodar_jogo",
     "description": ("Roda o jogo no emulador do oráculo a partir de um save state do caderno do item (ou do boot): quadros "
                     "Vsync, o seu Lua antes (pode definir vvQuadro(n)), e no último quadro lê a RAM, captura a tela e salva um "
                     "state novo."),
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["quadros"],
                     "properties": {"state": {"type": "string", "description": "nome do arquivo em states/ do caderno"},
                                    "quadros": {"type": "integer", "description": "quantos Vsync rodar (60 = 1 s de jogo)"},
                                    "lua": {"type": "string", "description": "trecho Lua do PCSX-Redux que roda antes"},
                                    "ler": {"type": "array", "items": {"type": "object", "properties": {
                                        "endereco": {"type": "string"}, "tamanho": {"type": "integer"}}}},
                                    "capturar": {"type": "boolean", "description": "grava a tela do último quadro como PNG"},
                                    "png": {"type": "string", "description": "caminho do PNG na pasta do job"},
                                    "salvar": {"type": "string", "description": "nome .sstate para gravar no caderno do item"}}}},
]


# Só com a esteira nova explorador (o worker inicia o MCP com --explorador; o portão confere o job de novo).
EXPLORAR = {"name": "explorar",
            "description": ("Descobre qual entrada move o jogo, sem escrever código: a partir de um save state do caderno do "
                            "item, roda até 8 sequências curtas de botões (tocar ou segurar por N quadros, e espera) e compara "
                            "cada uma com a mesma rodada sem entrada. Devolve, por sequência, os bytes que mudaram nas regiões "
                            "da RAM pedidas e quanto da tela mudou, com o PNG do último quadro. Use antes de mais uma rodada de "
                            "tentativa: por exemplo tocar DOWN contra segurar DOWN 20 quadros, para ver se o cursor anda pelo "
                            "toque ou pelo botão segurado."),
            "inputSchema": {"type": "object", "additionalProperties": False, "required": ["state", "ler", "sequencias"],
                            "properties": {"state": {"type": "string", "description": "nome do arquivo em states/ do caderno"},
                                           "ler": {"type": "array", "items": {"type": "object", "properties": {
                                               "endereco": {"type": "string"}, "tamanho": {"type": "integer"}}}},
                                           "sequencias": {"type": "array", "maxItems": 8, "items": {"type": "object", "properties": {
                                               "nome": {"type": "string"},
                                               "passos": {"type": "array", "items": {"type": "object", "properties": {
                                                   "botao": {"description": "UP DOWN LEFT RIGHT CROSS CIRCLE SQUARE TRIANGLE L1 L2 R1 R2 START SELECT (ou uma lista)"},
                                                   "modo": {"type": "string", "enum": ["tocar", "segurar"]},
                                                   "quadros": {"type": "integer", "description": "quanto tempo segurar"},
                                                   "espera": {"type": "integer", "description": "quadros sem entrada"}}}}}}},
                                           "capturar": {"type": "boolean", "description": "o PNG do último quadro de cada uma (padrão sim)"}}}}


def ferramentas(argv: list[str]) -> list[dict]:
    return [*FERRAMENTAS, EXPLORAR] if "--explorador" in argv else list(FERRAMENTAS)


# A rodada do jogo responde antes de o cliente MCP da CLI desistir (60 s no OpenCode): o oráculo para o emulador em
# ORACULO_RODAR_TIMEOUT (50 s) e esta espera é um pouco maior. Passou dela, o pedido é largado e o oráculo solta o emulador.
RODAR_ESPERA_S = 57


def chamar(rota: str, corpo: dict, timeout: float = 900) -> dict:
    url = os.environ.get("VVBUILDER_ORACULO_URL")
    if not url:
        raise ValueError("o oráculo não está ligado neste passo (sem VVBUILDER_ORACULO_URL)")
    req = urllib.request.Request(f"{url}/{rota}", json.dumps(corpo).encode(), {"Content-Type": "application/json"}, method="POST")
    # Direto ao portão: ele está na rede do sandbox, fora do proxy de saída.
    abrir = urllib.request.build_opener(urllib.request.ProxyHandler({})).open
    try:
        with abrir(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            raise ValueError(json.loads(e.read()).get("erro") or str(e)) from None
        except json.JSONDecodeError:
            raise ValueError(str(e)) from None
    except (TimeoutError, urllib.error.URLError) as e:
        if isinstance(e, urllib.error.URLError) and not isinstance(e.reason, TimeoutError):
            raise
        raise ValueError(f"o oráculo não respondeu em {timeout:g} s; o pedido foi largado e o emulador, parado") from None


def destino_png(pedido: str | None, raiz: str) -> str:
    raiz = os.path.realpath(raiz)
    nome = pedido or os.path.join(".vvbuilder", "oraculo", f"quadro-{int(time.time() * 1000)}.png")
    alvo = os.path.realpath(os.path.join(raiz, nome))
    if os.path.commonpath([raiz, alvo]) != raiz or not alvo.lower().endswith(".png"):
        raise ValueError("png: um caminho .png dentro da pasta do job")
    return alvo


def ghidra(args: dict) -> str:
    r = chamar("ghidra", {k: args[k] for k in ("modo", "alvo", "n", "programa") if k in args})
    return f"{r.get('texto', '')}\n(oráculo: {r.get('segundos', '?')} s)"


def recomp(args: dict) -> str:
    r = chamar("recomp", {k: args[k] for k in ("alvo", "segmento", "corpo") if k in args})
    return f"{r.get('texto', '')}\n(oráculo: {r.get('segundos', '?')} s)"


def rodar_jogo(args: dict, raiz: str) -> str:
    destino = destino_png(args.get("png"), raiz) if args.get("capturar") else None
    r = chamar("rodar", {k: args[k] for k in ("state", "quadros", "lua", "ler", "capturar", "salvar") if k in args}, RODAR_ESPERA_S)
    linhas = [f"rodou em {r.get('segundos', '?')} s"]
    for reg in r.get("ram") or []:
        linhas.append(f"RAM {reg['endereco']} ({reg['tamanho']} bytes): {reg['hex']}")
    if destino and r.get("png"):
        os.makedirs(os.path.dirname(destino), exist_ok=True)
        with open(destino, "wb") as f:
            f.write(base64.b64decode(r["png"]))
        linhas.append(f"tela do último quadro: {os.path.relpath(destino, os.path.realpath(raiz))}")
    if r.get("salvo"):
        linhas.append(f"save state gravado no caderno do item: states/{r['salvo']}")
    if (r.get("log") or "").strip():
        linhas.append("saída do emulador (fim):\n" + r["log"][-1500:])
    return "\n".join(linhas)


def explorar(args: dict, raiz: str) -> str:
    r = chamar("explorar", {k: args[k] for k in ("state", "ler", "sequencias", "capturar") if k in args}, RODAR_ESPERA_S)
    linhas = [f"rodou em {r.get('segundos', '?')} s; cada sequência comparada com a rodada sem entrada ({r.get('base', '?')} quadros)",
              "| sequência | quadros | bytes que mudaram na RAM | tela mudou | quadro |", "|---|---|---|---|---|"]
    marca = int(time.time() * 1000)
    for ln in r.get("linhas") or []:
        png = ""
        if ln.get("png"):
            destino = destino_png(os.path.join(".vvbuilder", "oraculo", f"explorar-{marca}-{ln['sequencia']}.png"), raiz)
            os.makedirs(os.path.dirname(destino), exist_ok=True)
            with open(destino, "wb") as f:
                f.write(base64.b64decode(ln["png"]))
            png = os.path.relpath(destino, os.path.realpath(raiz))
        ram = "; ".join(ln.get("ram") or []) or "nenhum"
        if ln.get("ram_mudou", 0) > len(ln.get("ram") or []):
            ram += f" (e mais {ln['ram_mudou'] - len(ln['ram'])})"
        tela = f"{ln['tela_mudou_pct']}%" if "tela_mudou_pct" in ln else "?"
        linhas.append(f"| {ln['sequencia']} | {ln['quadros']} | {ram} | {tela} | {png} |")
    return "\n".join(linhas)


def responder(msg: dict, raiz: str, argv: list[str] | None = None) -> dict | None:
    """A resposta JSON-RPC à mensagem (None para notificação)."""
    metodo, mid = msg.get("method"), msg.get("id")
    if mid is None:
        return None
    if metodo == "initialize":
        versao = (msg.get("params") or {}).get("protocolVersion") or "2025-06-18"
        res = {"protocolVersion": versao, "capabilities": {"tools": {}}, "serverInfo": {"name": "oraculo", "version": "1"}}
    elif metodo == "tools/list":
        res = {"tools": ferramentas(argv or [])}
    elif metodo == "tools/call":
        p = msg.get("params") or {}
        nome, args = p.get("name"), p.get("arguments") or {}
        if nome not in [f["name"] for f in ferramentas(argv or [])]:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"ferramenta desconhecida: {nome}"}}
        try:
            texto = (ghidra(args) if nome == "ghidra" else recomp(args) if nome == "recomp" else
                     explorar(args, raiz) if nome == "explorar" else rodar_jogo(args, raiz))
            res = {"content": [{"type": "text", "text": texto}]}
        except (ValueError, OSError, KeyError) as e:
            res = {"content": [{"type": "text", "text": f"{nome}: {e}"}], "isError": True}
    elif metodo == "ping":
        res = {}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"método desconhecido: {metodo}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": res}


def main() -> None:
    raiz = os.environ.get("VVBUILDER_VISAO_RAIZ") or os.getcwd()
    for linha in sys.stdin:
        if not linha.strip():
            continue
        try:
            msg = json.loads(linha)
        except ValueError:
            continue
        if isinstance(msg, dict) and (resposta := responder(msg, raiz, sys.argv[1:])) is not None:
            sys.stdout.write(json.dumps(resposta) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
