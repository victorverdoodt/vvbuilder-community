"""O MCP ambiente (stdio): rodar_no_ambiente, que roda um comando no ambiente do projeto de uma instância do SWE-bench
(ambiente_swe.py) pelo portão, com as mudanças atuais do job aplicadas.

Roda dentro do sandbox, iniciado pela CLI do agente (mcps.CATALOGO["ambiente"]) quando o job é uma instância do
SWE-bench, nos dois braços (a esteira e o puro, benchmark_swe.PURO). O endereço, com o token do job, vem em
VVBUILDER_AMBIENTE_URL.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

DESCRICAO = ("Roda um comando de shell no ambiente do projeto (o repositório em /testbed, com o Python e as dependências "
             "certas no conda 'testbed'), com as suas mudanças atuais aplicadas. Use para reproduzir o problema e rodar os "
             "testes (por exemplo: python -m pytest tests/test_x.py -x -q, ou ./tests/runtests.py modulo no Django). Cada "
             "chamada começa de um contêiner novo e sem rede: arquivos criados lá não voltam. O /testbed só existe lá dentro: "
             "mude o código na sua pasta (o diretório atual), nunca em /testbed. Se o comando passar de 45 s, a resposta "
             "traz um id: chame aguardar_ambiente(id) até o resultado.")
FERRAMENTAS = [
    {"name": "rodar_no_ambiente", "description": DESCRICAO,
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["comando"],
                     "properties": {"comando": {"type": "string", "description": "o comando, rodado com bash em /testbed"},
                                    "timeout": {"type": "integer", "description": "segundos (padrão 600, máximo 1800)"}}}},
    {"name": "aguardar_ambiente", "description": "Espera mais (até 45 s por chamada) o comando de rodar_no_ambiente que ainda está rodando.",
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["id"],
                     "properties": {"id": {"type": "string", "description": "o id que rodar_no_ambiente devolveu"}}}},
]


def chamar(corpo: dict) -> dict:
    url = os.environ.get("VVBUILDER_AMBIENTE_URL")
    if not url:
        raise ValueError("o ambiente do projeto não está ligado neste passo (sem VVBUILDER_AMBIENTE_URL)")
    req = urllib.request.Request(url, json.dumps(corpo).encode(), {"Content-Type": "application/json"}, method="POST")
    abrir = urllib.request.build_opener(urllib.request.ProxyHandler({})).open  # direto ao portão
    try:
        with abrir(req, timeout=120) as r:  # o portão responde em até 45 s (ambiente_swe.ESPERA_S)
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            raise ValueError(json.loads(e.read()).get("erro") or str(e)) from None
        except json.JSONDecodeError:
            raise ValueError(str(e)) from None


def texto(out: dict) -> tuple[str, bool]:
    if out.get("pendente"):
        return (f"[ainda rodando há {out.get('segundos')} s] Chame aguardar_ambiente(id=\"{out['pendente']}\") para esperar o "
                "resultado; não rode o mesmo comando de novo."), False
    if out.get("erro"):
        return f"rodar_no_ambiente: {out['erro']}", True
    cab = f"[saiu com {out.get('codigo')} em {out.get('segundos')} s" + ("" if out.get("diff_aplicado") else ", sem mudanças suas aplicadas") + "]\n"
    return cab + (out.get("saida") or ""), False


def responder(msg: dict) -> dict | None:
    metodo, mid = msg.get("method"), msg.get("id")
    if mid is None:
        return None
    if metodo == "initialize":
        versao = (msg.get("params") or {}).get("protocolVersion") or "2025-06-18"
        res = {"protocolVersion": versao, "capabilities": {"tools": {}}, "serverInfo": {"name": "ambiente", "version": "1"}}
    elif metodo == "tools/list":
        res = {"tools": FERRAMENTAS}
    elif metodo == "tools/call":
        p = msg.get("params") or {}
        nome, args = p.get("name"), p.get("arguments") or {}
        if nome not in ("rodar_no_ambiente", "aguardar_ambiente"):
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"ferramenta desconhecida: {nome}"}}
        corpo = {"comando": args.get("comando"), "timeout": args.get("timeout")} if nome == "rodar_no_ambiente" else {"id": str(args.get("id") or "")}
        try:
            t, erro = texto(chamar(corpo))
            res = {"content": [{"type": "text", "text": t}], **({"isError": True} if erro else {})}
        except (ValueError, OSError) as e:
            res = {"content": [{"type": "text", "text": f"rodar_no_ambiente: {e}"}], "isError": True}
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
