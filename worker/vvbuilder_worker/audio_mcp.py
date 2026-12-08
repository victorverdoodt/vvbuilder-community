"""O MCP audio (stdio): vozes, voz e musica, que pedem ao portão (audio.py) e gravam o áudio na pasta do job.

Roda no contêiner de ferramentas do job (mcps.CATALOGO["audio"]), ligado pelo mecanismo "audio". O endereço do portão,
com o token do job, vem em VVBUILDER_AUDIO_URL; a pasta do job, em VVBUILDER_AUDIO_RAIZ. Só grava .mp3 dentro dela.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request

FERRAMENTAS = [
    {"name": "vozes", "description": "As vozes disponíveis na conta (id, nome e rótulos), para escolher a da narração.",
     "inputSchema": {"type": "object", "additionalProperties": False, "properties": {}}},
    {"name": "voz",
     "description": ("Gera a narração de um texto (ElevenLabs) num .mp3 da pasta do job. Até 5000 caracteres por chamada: uma por cena, "
                     "com o roteiro aprovado. Cada chamada custa e conta no teto do passo."),
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["texto", "saida"],
                     "properties": {"texto": {"type": "string", "maxLength": 5000}, "saida": {"type": "string", "description": ".mp3 dentro da pasta do job"},
                                    "voz": {"type": "string", "description": "nome ou id da voz (padrão: a do worker)"},
                                    "modelo": {"type": "string", "description": "modelo da ElevenLabs (padrão: o do worker)"}}}},
    {"name": "musica",
     "description": ("Gera uma trilha a partir de uma descrição (Suno; sem ele, a música da ElevenLabs) num .mp3 da pasta do job. "
                     "Pode levar minutos. Instrumental por padrão."),
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["descricao", "saida"],
                     "properties": {"descricao": {"type": "string", "maxLength": 1000}, "saida": {"type": "string", "description": ".mp3 dentro da pasta do job"},
                                    "duracao_s": {"type": "integer", "minimum": 10, "maximum": 300}, "instrumental": {"type": "boolean"}}}},
]


def _destino(raiz: str, caminho: str) -> str:
    if not caminho or not isinstance(caminho, str) or not caminho.lower().endswith(".mp3"):
        raise ValueError("saida: um .mp3 dentro da pasta do job")
    raiz = os.path.realpath(raiz)
    alvo = os.path.realpath(os.path.join(raiz, caminho))
    if os.path.commonpath([raiz, alvo]) != raiz:
        raise ValueError(f"{caminho} está fora da pasta do job")
    return alvo


def chamar(corpo: dict, timeout: float = 420) -> dict:
    url = os.environ.get("VVBUILDER_AUDIO_URL")
    if not url:
        raise ValueError("o áudio não está ligado neste worker (sem chave da ElevenLabs nem do Suno)")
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


def _duracao(caminho: str) -> float | None:
    if not shutil.which("ffprobe"):
        return None
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", caminho], capture_output=True, text=True, timeout=60)
    try:
        return round(float(r.stdout.strip()), 2)
    except ValueError:
        return None


def gravar(out: dict, destino: str) -> str:
    os.makedirs(os.path.dirname(destino), exist_ok=True)
    with open(destino, "wb") as f:
        f.write(base64.b64decode(out.get("audio") or ""))
    resumo = {k: out[k] for k in ("provedor", "modelo", "voz", "caracteres", "titulo") if out.get(k)}
    resumo.update({"saida": destino, "bytes": os.path.getsize(destino)})
    if (d := _duracao(destino)) is not None:
        resumo["duracao_s"] = d
    elif out.get("duracao_s"):
        resumo["duracao_s"] = out["duracao_s"]
    return json.dumps(resumo, ensure_ascii=False)


def executar(nome: str, args: dict, raiz: str) -> str:
    if nome == "vozes":
        out = chamar({"acao": "vozes"}, 90)
        return "\n".join(f"- {v.get('nome')} ({v.get('id')})" + (f" {json.dumps(v['rotulos'], ensure_ascii=False)}" if v.get("rotulos") else "")
                         for v in out.get("vozes") or []) or "nenhuma voz na conta"
    destino = _destino(raiz, args.get("saida"))
    if nome == "voz":
        texto = str(args.get("texto") or "").strip()
        if not texto:
            raise ValueError("texto vazio")
        for k in ("voz", "modelo"):
            if args.get(k) and not re.fullmatch(r"[A-Za-z0-9 ._-]{1,80}", str(args[k])):
                raise ValueError(f"{k}: nome simples")
        out = chamar({"acao": "voz", "texto": texto, "voz": args.get("voz"), "modelo": args.get("modelo")}, 240)
    else:
        out = chamar({"acao": "musica", "descricao": str(args.get("descricao") or ""), "duracao_s": args.get("duracao_s"),
                      "instrumental": args.get("instrumental", True)}, 420)
    return gravar(out, destino)


def responder(msg: dict, raiz: str) -> dict | None:
    metodo, mid = msg.get("method"), msg.get("id")
    if mid is None:
        return None
    if metodo == "initialize":
        versao = (msg.get("params") or {}).get("protocolVersion") or "2025-06-18"
        res = {"protocolVersion": versao, "capabilities": {"tools": {}}, "serverInfo": {"name": "audio", "version": "1"}}
    elif metodo == "tools/list":
        res = {"tools": FERRAMENTAS}
    elif metodo == "tools/call":
        p = msg.get("params") or {}
        nome = p.get("name")
        if nome not in ("vozes", "voz", "musica"):
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"ferramenta desconhecida: {nome}"}}
        try:
            res = {"content": [{"type": "text", "text": executar(nome, p.get("arguments") or {}, raiz)}]}
        except (ValueError, OSError) as e:
            res = {"content": [{"type": "text", "text": f"{nome}: {e}"}], "isError": True}
    elif metodo == "ping":
        res = {}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"método desconhecido: {metodo}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": res}


def main() -> None:
    raiz = os.environ.get("VVBUILDER_AUDIO_RAIZ") or os.getcwd()
    for linha in sys.stdin:
        if not linha.strip():
            continue
        try:
            msg = json.loads(linha)
        except ValueError:
            continue
        if isinstance(msg, dict) and (resposta := responder(msg, raiz)) is not None:
            sys.stdout.write(json.dumps(resposta, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
