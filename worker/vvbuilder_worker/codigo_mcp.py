"""O MCP codigo (stdio): buscar_codigo pelo índice do commit no orquestrador, e simbolos, definicao e referencias na pasta
do job, como ela está agora.

Roda dentro do sandbox, iniciado pela CLI do agente (mcps.CATALOGO["codigo"]), com o python de /opt/codigo (o tree-sitter)
quando a imagem tem. A busca vai ao portão (VVBUILDER_CODIGO_URL, com o token do job), que repassa ao orquestrador: um job
só busca no repositório dele. O resto não sai do sandbox: lê os arquivos da pasta (VVBUILDER_CODIGO_RAIZ ou a pasta
atual) com o tree-sitter (codigo.py) e o `git grep`.
"""

from __future__ import annotations

import fnmatch
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request

from . import codigo

RESULTADOS_MAX = 60
DEFINICAO_LINHAS = 40

FERRAMENTAS = [
    {"name": "buscar_codigo",
     "description": ("Busca no repositório pelo sentido e pelas palavras (\"onde o frete é calculado\", \"validação do CPF\"): "
                     "devolve os trechos mais parecidos, com caminho:linhas e o símbolo. Use antes de listar pastas ou abrir "
                     "arquivos para se achar. O índice é o do commit do job: o que você mudou depois não aparece."),
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["consulta"],
                     "properties": {"consulta": {"type": "string", "description": "o que você procura, em palavras ou com nomes"},
                                    "n": {"type": "integer", "description": "quantos trechos (padrão 8, até 20)"}}}},
    {"name": "simbolos",
     "description": ("As definições (funções, classes, métodos) de um arquivo, com as linhas, ou as do repositório cujo nome "
                     "casa com um filtro (* e ?). Lê a pasta como está agora."),
     "inputSchema": {"type": "object", "additionalProperties": False,
                     "properties": {"caminho": {"type": "string", "description": "arquivo relativo à raiz do repositório"},
                                    "filtro": {"type": "string", "description": "nome com * e ?, como calcular*"}}}},
    {"name": "definicao",
     "description": "Onde um nome é definido, com o começo do código de cada definição. Lê a pasta como está agora.",
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["nome"],
                     "properties": {"nome": {"type": "string"}}}},
    {"name": "referencias",
     "description": "Quem usa um nome: as linhas (caminho:linha) que o citam, fora as definições. Lê a pasta como está agora.",
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["nome"],
                     "properties": {"nome": {"type": "string"},
                                    "n": {"type": "integer", "description": f"teto de linhas (padrão 40, até {RESULTADOS_MAX})"}}}},
]


def _git(args: list[str], raiz: str, timeout: float = 60) -> str:
    try:
        return subprocess.run(["git", *args], cwd=raiz, capture_output=True, text=True, timeout=timeout, errors="replace").stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def arquivos_da_pasta(raiz: str) -> list[str]:
    """Os arquivos da pasta (rastreados e novos, sem os ignorados) em linguagem com símbolos."""
    lista = _git(["ls-files", "-co", "--exclude-standard"], raiz).splitlines()
    return sorted(p for p in lista if os.path.splitext(p)[1].lower() in codigo.LINGUAS and codigo.indexavel(p))


_cache: dict[str, tuple[float, int, list[dict]]] = {}


def _simbolos_do_arquivo(raiz: str, caminho: str) -> list[dict]:
    alvo = dentro(raiz, caminho)
    try:
        st = os.stat(alvo)
        if st.st_size > codigo.ARQUIVO_MAX_BYTES:
            return []
        if (c := _cache.get(caminho)) and c[0] == st.st_mtime and c[1] == st.st_size:
            return c[2]
        with open(alvo, encoding="utf-8", errors="replace") as f:
            defs = codigo.simbolos(caminho, f.read())
    except OSError:
        return []
    _cache[caminho] = (st.st_mtime, st.st_size, defs)
    return defs


def dentro(raiz: str, caminho: str) -> str:
    raiz = os.path.realpath(raiz)
    alvo = os.path.realpath(os.path.join(raiz, caminho))
    if os.path.commonpath([raiz, alvo]) != raiz:
        raise ValueError(f"{caminho} está fora do repositório")
    return alvo


def simbolos(args: dict, raiz: str) -> str:
    caminho, filtro = (args.get("caminho") or "").strip(), (args.get("filtro") or "").strip()
    if caminho:
        if not os.path.isfile(dentro(raiz, caminho)):
            raise ValueError(f"{caminho} não existe")
        defs = _simbolos_do_arquivo(raiz, caminho)
        return "\n".join(f"{d['inicio']}-{d['fim']} {d['tipo']} {d['nome']}" for d in defs) or f"{caminho}: nenhuma definição"
    if not filtro:
        raise ValueError("diga o caminho ou o filtro")
    achados = []
    for p in arquivos_da_pasta(raiz):
        for d in _simbolos_do_arquivo(raiz, p):
            if fnmatch.fnmatchcase(d["nome"], filtro) or fnmatch.fnmatch(d["nome"].lower(), filtro.lower()):
                achados.append(f"{p}:{d['inicio']}-{d['fim']} {d['tipo']} {d['nome']}")
                if len(achados) >= RESULTADOS_MAX:
                    return "\n".join(achados) + f"\n(parou em {RESULTADOS_MAX}; afine o filtro)"
    return "\n".join(achados) or f"nenhuma definição casa com {filtro}"


def _candidatos(raiz: str, nome: str) -> list[str]:
    """Os arquivos que citam o nome (o git grep poupa o parse do repositório inteiro)."""
    saida = _git(["grep", "-l", "-w", "-I", "--untracked", "-F", "-e", nome], raiz)
    return [p for p in saida.splitlines() if os.path.splitext(p)[1].lower() in codigo.LINGUAS and codigo.indexavel(p)]


def definicao(args: dict, raiz: str) -> str:
    nome = (args.get("nome") or "").strip()
    if not nome:
        raise ValueError("diga o nome")
    blocos = []
    for p in _candidatos(raiz, nome):
        for d in _simbolos_do_arquivo(raiz, p):
            if d["nome"] == nome:
                with open(dentro(raiz, p), encoding="utf-8", errors="replace") as f:
                    linhas = f.read().splitlines()[d["inicio"] - 1:d["fim"]]
                corpo = "\n".join(linhas[:DEFINICAO_LINHAS]) + (f"\n… (+{len(linhas) - DEFINICAO_LINHAS} linhas)" if len(linhas) > DEFINICAO_LINHAS else "")
                blocos.append(f"{p}:{d['inicio']}-{d['fim']} ({d['tipo']})\n```\n{corpo}\n```")
    return "\n\n".join(blocos[:10]) or f"nenhuma definição de {nome} (tente buscar_codigo ou referencias)"


def referencias(args: dict, raiz: str) -> str:
    nome = (args.get("nome") or "").strip()
    if not nome:
        raise ValueError("diga o nome")
    n = max(1, min(int(args.get("n") or 40), RESULTADOS_MAX))
    definidas = {(p, d["inicio"]) for p in _candidatos(raiz, nome) for d in _simbolos_do_arquivo(raiz, p) if d["nome"] == nome}
    saida = _git(["grep", "-n", "-w", "-I", "--untracked", "-F", "-e", nome], raiz)
    linhas = []
    for l in saida.splitlines():
        caminho, _, resto = l.partition(":")
        num, _, texto = resto.partition(":")
        if not num.isdigit() or not codigo.indexavel(caminho) or (caminho, int(num)) in definidas:
            continue
        linhas.append(f"{caminho}:{num}: {texto.strip()[:200]}")
    corte = f"\n(mais {len(linhas) - n}; peça n maior ou afine)" if len(linhas) > n else ""
    return "\n".join(linhas[:n]) + corte if linhas else f"ninguém cita {nome} fora da definição"


def buscar(args: dict, raiz: str) -> str:
    url = os.environ.get("VVBUILDER_CODIGO_URL")
    if not url:
        raise ValueError("a busca no índice não está ligada neste passo (sem VVBUILDER_CODIGO_URL); use simbolos, definicao ou referencias")
    consulta = (args.get("consulta") or "").strip()
    if not consulta:
        raise ValueError("diga o que procura")
    corpo = {"consulta": consulta[:2000], "n": max(1, min(int(args.get("n") or 8), 20)), "commit": _git(["rev-parse", "HEAD"], raiz).strip() or None}
    req = urllib.request.Request(url, json.dumps(corpo).encode(), {"Content-Type": "application/json"}, method="POST")
    abrir = urllib.request.build_opener(urllib.request.ProxyHandler({})).open  # direto ao portão, fora do proxy de saída
    try:
        with abrir(req, timeout=60) as r:
            res = json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            raise ValueError(json.loads(e.read()).get("erro") or str(e)) from None
        except json.JSONDecodeError:
            raise ValueError(str(e)) from None
    mudados = set(_git(["diff", "--name-only", "HEAD"], raiz).splitlines())
    partes = [f"Aviso: {res['aviso']}"] if res.get("aviso") else []
    for r in res.get("resultados") or []:
        marca = " (você mudou este arquivo depois do índice)" if r["caminho"] in mudados else ""
        partes.append(f"{r['caminho']}:{r['inicio']}-{r['fim']}" + (f" ({r['simbolo']})" if r.get("simbolo") else "") + marca
                      + f"\n```\n{r['trecho']}\n```")
    return "\n\n".join(partes) or "nada encontrado"


ACOES = {"buscar_codigo": buscar, "simbolos": simbolos, "definicao": definicao, "referencias": referencias}


def responder(msg: dict, raiz: str) -> dict | None:
    metodo, mid = msg.get("method"), msg.get("id")
    if mid is None:
        return None
    if metodo == "initialize":
        versao = (msg.get("params") or {}).get("protocolVersion") or "2025-06-18"
        res = {"protocolVersion": versao, "capabilities": {"tools": {}}, "serverInfo": {"name": "codigo", "version": "1"}}
    elif metodo == "tools/list":
        res = {"tools": FERRAMENTAS}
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
    raiz = os.environ.get("VVBUILDER_CODIGO_RAIZ") or os.getcwd()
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
