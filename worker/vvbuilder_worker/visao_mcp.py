"""O MCP visao (stdio): a ferramenta ver_frame, que manda um PNG do job ao portão (visao.py) e devolve a descrição.

Roda dentro do sandbox, iniciado pela CLI do agente (mcps.CATALOGO["visao"]). Só lê PNG de dentro da pasta de trabalho
(a do job, VVBUILDER_VISAO_RAIZ): nada fora dela, nada que não seja PNG. O endereço do portão, com o token do job, vem em VVBUILDER_VISAO_URL.
"""

from __future__ import annotations

import base64
import json
import os
import sys
import urllib.error
import urllib.request

from . import visao

FERRAMENTA = {
    "name": "ver_frame",
    "description": ("Descreve um frame PNG salvo na pasta do job (a tela do emulador): que tela é, o texto visível, o cursor "
                    "e se o jogador está num mapa. Use só para navegar e confirmar cenas; os dados vêm da RAM."),
    "inputSchema": {"type": "object", "additionalProperties": False, "required": ["caminho"],
                    "properties": {"caminho": {"type": "string", "description": "PNG dentro da pasta do job, até 640x480"},
                                   "pergunta": {"type": "string", "description": "o que você quer saber da tela"}}},
}


def ler_png(caminho: str, raiz: str) -> bytes:
    raiz = os.path.realpath(raiz)
    alvo = os.path.realpath(os.path.join(raiz, caminho))
    # O agente roda dentro do repo do job e passa o caminho relativo a ele (DW3, 05/11: na auditoria-9 do 421,
    # .vvbuilder/revisor-quadros/... deu ENOENT na pasta do job, e o quadro estava em repo/.vvbuilder/...).
    if not os.path.exists(alvo) and not os.path.isabs(caminho) and os.path.exists(no_repo := os.path.join(raiz, "repo", caminho)):
        alvo = os.path.realpath(no_repo)
    if os.path.commonpath([raiz, alvo]) != raiz:
        raise ValueError(f"{caminho} está fora da pasta do job")
    if not alvo.lower().endswith(".png"):
        raise ValueError("só PNG")
    with open(alvo, "rb") as f:
        png = f.read(visao.MAX_BYTES + 1)
    visao.validar(png)
    return png


def ver_frame(args: dict, raiz: str) -> str:
    url = os.environ.get("VVBUILDER_VISAO_URL")
    if not url:
        raise ValueError("a visão não está ligada neste worker (sem VVBUILDER_VISAO_URL)")
    png = ler_png(str(args.get("caminho") or ""), raiz)
    corpo = json.dumps({"imagem": base64.b64encode(png).decode(), "pergunta": str(args.get("pergunta") or "")}).encode()
    req = urllib.request.Request(url, corpo, {"Content-Type": "application/json"}, method="POST")
    # Direto ao portão: ele está na rede do sandbox, fora do proxy de saída.
    abrir = urllib.request.build_opener(urllib.request.ProxyHandler({})).open
    try:
        with abrir(req, timeout=120) as r:
            return json.loads(r.read())["texto"]
    except urllib.error.HTTPError as e:
        try:
            raise ValueError(json.loads(e.read()).get("erro") or str(e)) from None
        except json.JSONDecodeError:
            raise ValueError(str(e)) from None


def responder(msg: dict, raiz: str) -> dict | None:
    """A resposta JSON-RPC à mensagem (None para notificação)."""
    metodo, mid = msg.get("method"), msg.get("id")
    if mid is None:
        return None
    if metodo == "initialize":
        versao = (msg.get("params") or {}).get("protocolVersion") or "2025-06-18"
        res = {"protocolVersion": versao, "capabilities": {"tools": {}}, "serverInfo": {"name": "visao", "version": "1"}}
    elif metodo == "tools/list":
        res = {"tools": [FERRAMENTA]}
    elif metodo == "tools/call":
        p = msg.get("params") or {}
        if p.get("name") != "ver_frame":
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"ferramenta desconhecida: {p.get('name')}"}}
        try:
            res = {"content": [{"type": "text", "text": ver_frame(p.get("arguments") or {}, raiz)}]}
        except (ValueError, OSError) as e:
            res = {"content": [{"type": "text", "text": f"ver_frame: {e}"}], "isError": True}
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
        if isinstance(msg, dict) and (resposta := responder(msg, raiz)) is not None:
            sys.stdout.write(json.dumps(resposta) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
