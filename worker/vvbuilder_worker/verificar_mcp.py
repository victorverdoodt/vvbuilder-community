"""O MCP verificar (stdio): o agente roda, enquanto edita, só os testes ligados ao que mudou e a forma do código, com a
saída curta, em vez de esperar os gates para saber se quebrou.

Roda dentro do sandbox, iniciado pela CLI do agente (mcps.CATALOGO["verificar"]), na pasta do job (VVBUILDER_VERIFICAR_RAIZ
ou a pasta atual). Lê o vvbuilder.json (manifest.py) como os gates: os grupos de `test.grupos` cujo `depende` casa com um
arquivo mudado (o diff contra o HEAD e os novos), cada um com o comando e o ambiente dele, e o `forma` (forma.py). O que
precisa de serviço dos gates (o Postgres) fica de fora, com o aviso; a porta e os segredos ({{port}}, {{secret.x}}) são
gerados aqui, como numa rodada dos gates. Os gates rodam tudo de novo depois do passo: isto só encurta o ciclo.

O ambiente dos comandos é o da CLI que abriu o servidor (o do sandbox: o PATH das ferramentas, o ccache dos agentes), que
os clientes MCP não repassam inteiro.
"""

from __future__ import annotations

import fnmatch
import json
import os
import subprocess
import sys
import time

from . import forma as forma_mod
from . import manifest

TETO_S = 540  # abaixo dos 10 min que o Gemini espera uma ferramenta
LINHAS = 60
MAX_GRUPOS = 6

FERRAMENTAS = [
    {"name": "verificar",
     "description": ("Roda os grupos de teste do vvbuilder.json ligados aos arquivos que você mudou (ou os grupos que você "
                     "nomear) e confere a forma do código (tamanho e mapa). Devolve passou ou falhou por grupo, com o fim da "
                     "saída. Use depois de cada mudança que pode quebrar algo, antes de terminar o passo."),
     "inputSchema": {"type": "object", "additionalProperties": False,
                     "properties": {"grupos": {"type": "array", "items": {"type": "string"},
                                               "description": "nomes dos grupos (padrão: os ligados ao que mudou)"},
                                    "tudo": {"type": "boolean", "description": "a suíte inteira (test do vvbuilder.json); demora"}}}},
    {"name": "grupos",
     "description": "Os grupos de teste do vvbuilder.json, com o comando, o que cada um exercita e se o que você mudou os afeta.",
     "inputSchema": {"type": "object", "additionalProperties": False, "properties": {}}},
]


def ambiente() -> dict[str, str]:
    """O ambiente da CLI que abriu este servidor (o do sandbox), por cima do nosso."""
    env = dict(os.environ)
    try:
        with open(f"/proc/{os.getppid()}/environ", "rb") as f:
            for par in f.read().split(b"\0"):
                k, sep, v = par.decode("utf-8", "replace").partition("=")
                if sep and k:
                    env.setdefault(k, v)
    except OSError:
        pass
    return env


def _git(args: list[str], raiz: str) -> str:
    try:
        return subprocess.run(["git", *args], cwd=raiz, capture_output=True, text=True, timeout=60, errors="replace").stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def mudados(raiz: str) -> list[str]:
    """Os arquivos mudados na pasta: o diff contra o HEAD (preparado ou não) e os novos fora do .gitignore."""
    lista = _git(["diff", "--name-only", "HEAD"], raiz).splitlines() + _git(["ls-files", "-o", "--exclude-standard"], raiz).splitlines()
    return list(dict.fromkeys(a for a in lista if a.strip()))


def afetados(grupos: list[dict], arquivos: list[str]) -> list[dict]:
    return [g for g in grupos if any(fnmatch.fnmatchcase(a, d) for a in arquivos for d in g.get("depende") or [])]


def _fim(texto: str, n: int = LINHAS) -> str:
    linhas = texto.rstrip().splitlines()
    return "\n".join(([f"… ({len(linhas) - n} linhas antes)"] if len(linhas) > n else []) + linhas[-n:])


def rodar(nome: str, step: manifest.Step, raiz: str, prazo: float) -> str:
    """Um passo do vvbuilder.json, como nos gates, com a saída curta. prazo: o instante (monotonic) em que para."""
    ctx = manifest.Context(_porta())
    try:
        cmd, env = ctx.command(step), ctx.env(step)
    except manifest.ManifestError:
        faltam = sorted({m.group(1) for v in [*step.command, *step.env.values()] for m in manifest._VAR.finditer(v)} - {"port"})
        return f"{nome}: pulado, precisa de {', '.join('{{' + f + '}}' for f in faltam)}, que só os gates sobem"
    resta = min(step.timeout, prazo - time.monotonic())
    if resta < 5:
        return f"{nome}: pulado, o tempo desta chamada acabou (peça os grupos que faltam numa chamada nova)"
    inicio = time.monotonic()
    try:
        r = subprocess.run(cmd, cwd=raiz, env={**ambiente(), **env}, capture_output=True, text=True, timeout=resta, errors="replace",
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as e:
        saida = (e.stdout or "") + (e.stderr or "") if isinstance(e.stdout, str) else ""
        return f"{nome}: parou em {int(resta)} s sem terminar\n```\n{ctx.mask(_fim(saida))}\n```"
    except OSError as e:
        return f"{nome}: não rodou ({e})"
    s = time.monotonic() - inicio
    if r.returncode == 0:
        return f"{nome}: passou em {s:.0f} s"
    return f"{nome}: falhou (saiu com {r.returncode}) em {s:.0f} s\n```\n{ctx.mask(_fim(r.stdout + r.stderr))}\n```"


def _porta() -> int:
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _manifesto(raiz: str) -> manifest.Manifest:
    try:
        return manifest.load(raiz)
    except manifest.ManifestError as e:
        raise ValueError(str(e)) from None


def verificar(args: dict, raiz: str) -> str:
    spec = _manifesto(raiz)
    prazo = time.monotonic() + TETO_S
    partes = []
    if spec.forma:
        ok, texto = forma_mod.conferir(raiz, spec.forma)
        partes.append("forma: ok" if ok else f"forma: falhou\n{_fim(texto, 30)}")
    pedidos = [n for n in (args.get("grupos") or []) if isinstance(n, str)]
    if args.get("tudo"):
        if not spec.test:
            raise ValueError("o vvbuilder.json não tem test")
        partes.append(rodar("test", spec.test, raiz, prazo))
        return "\n\n".join(partes)
    if pedidos:
        por_nome = {g["nome"]: g for g in spec.grupos}
        if desconhecidos := [n for n in pedidos if n not in por_nome]:
            raise ValueError(f"grupo(s) desconhecido(s): {', '.join(desconhecidos)}; veja a ferramenta grupos")
        escolhidos = [por_nome[n] for n in pedidos]
    elif spec.grupos:
        arquivos = mudados(raiz)
        escolhidos = afetados(spec.grupos, arquivos)
        if not escolhidos:
            partes.append("nenhum grupo de teste é afetado pelo que você mudou"
                          + (f" ({', '.join(arquivos[:8])})" if arquivos else " (nada mudou)"))
    else:
        partes.append("o vvbuilder.json não divide os testes em grupos: rode a suíte inteira com tudo: true, ou o teste do "
                      "arquivo pelo shell")
        escolhidos = []
    for g in escolhidos[:MAX_GRUPOS]:
        partes.append(rodar(g["nome"], g["step"], raiz, prazo))
    if len(escolhidos) > MAX_GRUPOS:
        partes.append(f"(mais {len(escolhidos) - MAX_GRUPOS} grupo(s): {', '.join(g['nome'] for g in escolhidos[MAX_GRUPOS:])}; "
                      "peça pelo nome)")
    return "\n\n".join(partes)


def grupos(args: dict, raiz: str) -> str:
    spec = _manifesto(raiz)
    if not spec.grupos:
        return "o vvbuilder.json não divide os testes em grupos" + (f"; a suíte: `{' '.join(spec.test.command)}`" if spec.test else "")
    tocados = {g["nome"] for g in afetados(spec.grupos, mudados(raiz))}
    return "\n".join(f"- {g['nome']}{' (afetado)' if g['nome'] in tocados else ''}: `{' '.join(g['step'].command)}` "
                     f"exercita {', '.join(g['depende'])}" for g in spec.grupos)


ACOES = {"verificar": verificar, "grupos": grupos}


def responder(msg: dict, raiz: str) -> dict | None:
    metodo, mid = msg.get("method"), msg.get("id")
    if mid is None:
        return None
    if metodo == "initialize":
        versao = (msg.get("params") or {}).get("protocolVersion") or "2025-06-18"
        res = {"protocolVersion": versao, "capabilities": {"tools": {}}, "serverInfo": {"name": "verificar", "version": "1"}}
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
    raiz = os.environ.get("VVBUILDER_VERIFICAR_RAIZ") or os.getcwd()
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
