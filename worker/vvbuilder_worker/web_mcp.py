"""O MCP web (stdio): ler_pagina e buscar_web, que leem a internet pelo portão (web.py), sem saída no sandbox.

Roda dentro do sandbox, iniciado pela CLI do agente (mcps.CATALOGO["web"]) quando o mecanismo "web" está ligado. O endereço
do portão, com o token do job, vem em VVBUILDER_WEB_URL.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

FERRAMENTAS = [
    {"name": "buscar_web",
     "description": "Busca na internet e devolve até 8 resultados (título, URL e trecho). Só leitura; cada busca fica no registro.",
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["consulta"],
                     "properties": {"consulta": {"type": "string", "description": "o que procurar (até 300 caracteres)"}}}},
    {"name": "ler_pagina",
     "description": ("A página como texto limpo (sem script nem estilo, até 20 mil caracteres). Só GET a endereços públicos; "
                     "URL com chave ou token é recusada. Cada leitura fica no registro do job."),
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["url"],
                     "properties": {"url": {"type": "string", "description": "http:// ou https://"}}}},
]


def chamar(corpo: dict, timeout: float = 60) -> dict:
    url = os.environ.get("VVBUILDER_WEB_URL")
    if not url:
        raise ValueError("a leitura da web não está ligada neste passo (sem VVBUILDER_WEB_URL)")
    req = urllib.request.Request(url, json.dumps(corpo).encode(), {"Content-Type": "application/json"}, method="POST")
    abrir = urllib.request.build_opener(urllib.request.ProxyHandler({})).open  # direto ao portão
    try:
        with abrir(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            raise ValueError(json.loads(e.read()).get("erro") or str(e)) from None
        except json.JSONDecodeError:
            raise ValueError(str(e)) from None


def texto(nome: str, out: dict) -> tuple[str, bool]:
    if out.get("erro"):
        return f"{nome}: {out['erro']}", True
    if nome == "buscar_web":
        linhas = [f"- {r['titulo']}\n  {r['url']}\n  {r['trecho']}" for r in out.get("resultados") or []]
        return ("\n".join(linhas) or "nenhum resultado"), False
    cab = f"{out.get('titulo') or out.get('url')}\n{out.get('url')} ({out.get('status')}, {out.get('tipo')})\n\n"
    return cab + (out.get("texto") or ""), False


def responder(msg: dict) -> dict | None:
    metodo, mid = msg.get("method"), msg.get("id")
    if mid is None:
        return None
    if metodo == "initialize":
        versao = (msg.get("params") or {}).get("protocolVersion") or "2025-06-18"
        res = {"protocolVersion": versao, "capabilities": {"tools": {}}, "serverInfo": {"name": "web", "version": "1"}}
    elif metodo == "tools/list":
        res = {"tools": FERRAMENTAS}
    elif metodo == "tools/call":
        p = msg.get("params") or {}
        nome, args = p.get("name"), p.get("arguments") or {}
        if nome not in ("buscar_web", "ler_pagina"):
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"ferramenta desconhecida: {nome}"}}
        try:
            corpo = {"acao": "buscar", "consulta": args.get("consulta")} if nome == "buscar_web" else {"acao": "ler", "url": args.get("url")}
            t, erro = texto(nome, chamar(corpo))
            res = {"content": [{"type": "text", "text": t}], **({"isError": True} if erro else {})}
        except (ValueError, OSError) as e:
            res = {"content": [{"type": "text", "text": f"{nome}: {e}"}], "isError": True}
    elif metodo == "ping":
        res = {}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"método desconhecido: {metodo}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": res}


def main() -> None:
    for linha in sys.stdin:
        if not linha.strip():
            continue
        try:
            msg = json.loads(linha)
        except ValueError:
            continue
        if isinstance(msg, dict) and (resposta := responder(msg)) is not None:
            sys.stdout.write(json.dumps(resposta) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
