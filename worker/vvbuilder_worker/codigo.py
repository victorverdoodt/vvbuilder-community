"""O índice do código (mecanismo "codigo"): os trechos e os símbolos de cada arquivo, para o MCP codigo (codigo_mcp.py) e
para a busca por sentido no orquestrador (orchestrator/app/codigo.py).

Com o tree-sitter da imagem (/opt/codigo, worker/Dockerfile: o tree-sitter-language-pack com as gramáticas baixadas no
build), cada definição (função, classe, método, interface) sai pela consulta de tags da linguagem, com a linha de início
e de fim, e cada chamada como referência. Sem ele (testes, imagem antiga), as expressões do mapa (mapa.py) dão os nomes
e as linhas de início, e o fim é a linha antes da próxima definição.

Os trechos são as definições de até TRECHO_MAX linhas (as maiores, como uma classe inteira, ficam com as definições de
dentro) e janelas de JANELA linhas no que sobra do arquivo. Fora ficam dependências, build e gerados; os testes entram,
porque achar o teste certo é parte do trabalho.

O índice de um commit é montado fora do sandbox, pelo worker (garantir), numa thread: lista os arquivos com o blob de
cada um, o orquestrador responde os blobs que ainda não tem, e só esses são cortados (lidos do git, não da pasta, que
pode ter o que o agente mudou). `python -m vvbuilder_worker.codigo trechos <repo>` corta pelo python de /opt/codigo
(lê [[caminho, blob], ...] na entrada e escreve {blob: [trecho, ...]}).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
from typing import Any, Callable

from . import mapa

PY = "/opt/codigo/bin/python"
GRAMATICAS = "/opt/codigo/gramaticas"
TRECHO_MAX = 80
JANELA = 60
ARQUIVO_MAX_BYTES = 300_000
TEXTO_MAX = 4000
LOTE = 150

# Extensão -> linguagem do tree-sitter-language-pack.
LINGUAS = {
    ".py": "python", ".ts": "typescript", ".tsx": "tsx", ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript",
    ".cjs": "javascript", ".cs": "csharp", ".go": "go", ".java": "java", ".kt": "kotlin", ".rs": "rust", ".rb": "ruby",
    ".php": "php", ".c": "c", ".h": "c", ".cpp": "cpp", ".hpp": "cpp", ".cc": "cpp", ".swift": "swift", ".scala": "scala",
    ".lua": "lua",
}
# Texto que vale buscar sem tree-sitter (janelas).
OUTROS = {".md", ".sql", ".sh", ".yml", ".yaml", ".toml", ".css", ".scss", ".html", ".vue", ".svelte", ".proto", ".graphql"}

_FORA = re.compile(r"(^|/)(node_modules|dist|build|out|bin|obj|vendor|\.next|coverage|gen|generated|__pycache__|\.git|"
                   r"\.vvbuilder|target|\.venv|venv)/|(\.min\.js|\.d\.ts|\.gen\.ts|\.g\.cs|\.Designer\.cs|ModelSnapshot\.cs|\.lock)$"
                   r"|(^|/)(package-lock\.json|yarn\.lock|pnpm-lock\.yaml)$")


def indexavel(caminho: str) -> bool:
    ext = os.path.splitext(caminho)[1].lower()
    return (ext in LINGUAS or ext in OUTROS) and not _FORA.search(caminho)


# ------------------------------------------------------------------ tree-sitter (opcional)

_ts: dict[str, Any] = {}
_ts_lock = threading.Lock()


def _linguagem(caminho: str):
    """(parser, query de tags) da linguagem do arquivo, ou None sem o tree-sitter ou sem a gramática."""
    lingua = LINGUAS.get(os.path.splitext(caminho)[1].lower())
    if not lingua:
        return None
    with _ts_lock:
        if lingua in _ts:
            return _ts[lingua]
        try:
            import tree_sitter as ts
            import tree_sitter_language_pack as tslp

            if os.path.isdir(GRAMATICAS) and not _ts.get("_configurado"):
                tslp.configure(tslp.PackConfig(cache_dir=GRAMATICAS))
                _ts["_configurado"] = True
            lang = tslp.get_language(lingua)
            query = None
            # O tags do TypeScript só traz o que é dele (interface, assinatura): o resto herda o do JavaScript.
            herda = ["javascript"] if lingua in ("typescript", "tsx") else []
            for nomes in ([*herda, lingua], [lingua]):
                fonte = "\n".join(q for q in (tslp.get_tags_query(n) for n in nomes) if q)
                try:
                    query = ts.Query(lang, fonte) if fonte else None
                    break
                except Exception:
                    continue
            par = (tslp.get_parser(lingua), query, ts) if query is not None else None
        except Exception:  # sem o pacote, sem a gramática (e sem rede para baixar), consulta que não compila
            par = None
        _ts[lingua] = par
        return par


def _tags(caminho: str, texto: str) -> tuple[list[dict], list[dict]] | None:
    """Definições e referências pelo tree-sitter: [{nome, tipo, inicio, fim}], linhas a partir de 1."""
    par = _linguagem(caminho)
    if par is None:
        return None
    parser, query, ts = par
    try:
        arvore = parser.parse(texto.encode("utf-8", errors="replace"))
        cursor = ts.QueryCursor(query)
        matches = cursor.matches(arvore.root_node)
    except Exception:
        return None
    defs, refs = [], []
    for _, caps in matches:
        nome = (caps.get("name") or [None])[0]
        if nome is None:
            continue
        for cap, nos in caps.items():
            if cap.startswith("definition.") or cap.startswith("reference."):
                no = nos[0]
                item = {"nome": nome.text.decode("utf-8", errors="replace"), "tipo": cap.split(".", 1)[1],
                        "inicio": no.start_point[0] + 1, "fim": no.end_point[0] + 1}
                (defs if cap.startswith("definition.") else refs).append(item)
    defs.sort(key=lambda d: (d["inicio"], -d["fim"]))
    return defs, refs


# O mapa só olha o primeiro nível; aqui também os métodos (indentados) do Python.
_METODOS = {".py": [re.compile(r"^[ \t]+(?:async\s+)?def\s+(\w+)", re.M)]}


def _por_regex(caminho: str, texto: str) -> list[dict]:
    ext = os.path.splitext(caminho)[1]
    if ext not in mapa.LANGS:
        return []
    padroes = [*mapa.LANGS[ext][0], *_METODOS.get(ext, [])]
    achados: dict[int, str] = {}
    for p in padroes:
        for m in p.finditer(texto):
            linha = texto.count("\n", 0, m.start()) + 1
            achados.setdefault(linha, m.group(1))
    total = max(len(texto.splitlines()), 1)
    linhas = sorted(achados)
    return [{"nome": achados[l], "tipo": "definicao", "inicio": l, "fim": (linhas[i + 1] - 1 if i + 1 < len(linhas) else total)}
            for i, l in enumerate(linhas)]


def simbolos(caminho: str, texto: str) -> list[dict]:
    """As definições do arquivo: [{nome, tipo, inicio, fim}]. Sem o tree-sitter, ou quando a consulta da linguagem não
    acha nada, as expressões do mapa."""
    t = _tags(caminho, texto)
    return t[0] if t is not None and t[0] else _por_regex(caminho, texto)


def referencias(caminho: str, texto: str) -> list[dict] | None:
    """As referências (chamadas) pelo tree-sitter, ou None sem ele (quem chama usa o grep)."""
    t = _tags(caminho, texto)
    return t[1] if t is not None else None


def com_tree_sitter() -> bool:
    return _linguagem("x.py") is not None


# ------------------------------------------------------------------ trechos

def trechos(caminho: str, texto: str) -> list[dict]:
    """[{inicio, fim, simbolo, texto}]: as definições de até TRECHO_MAX linhas, e janelas no que nenhuma cobre."""
    linhas = texto.splitlines()
    if not linhas:
        return []
    out: list[dict] = []
    coberto = [False] * (len(linhas) + 2)
    if os.path.splitext(caminho)[1].lower() in LINGUAS:
        for d in simbolos(caminho, texto):
            ini, fim = max(1, d["inicio"]), min(len(linhas), d["fim"])
            if fim - ini + 1 > TRECHO_MAX or any(coberto[ini:fim + 1]):
                continue
            for i in range(ini, fim + 1):
                coberto[i] = True
            out.append({"inicio": ini, "fim": fim, "simbolo": d["nome"], "texto": "\n".join(linhas[ini - 1:fim])[:TEXTO_MAX]})
    i = 1
    while i <= len(linhas):
        if coberto[i]:
            i += 1
            continue
        ini = i
        while i <= len(linhas) and not coberto[i] and i - ini < JANELA:
            i += 1
        bloco = "\n".join(linhas[ini - 1:i - 1])
        if bloco.strip():
            out.append({"inicio": ini, "fim": i - 1, "simbolo": None, "texto": bloco[:TEXTO_MAX]})
    out.sort(key=lambda t: t["inicio"])
    return out


def arquivos(repo: str, ref: str = "HEAD") -> list[tuple[str, str]]:
    """[(caminho, blob)] do commit, só o indexável e até ARQUIVO_MAX_BYTES."""
    try:
        out = subprocess.run(["git", "ls-tree", "-r", "-l", "-z", ref], cwd=repo, capture_output=True, timeout=60).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    pares = []
    for entrada in out.decode("utf-8", errors="replace").split("\0"):
        meta, _, caminho = entrada.partition("\t")
        partes = meta.split()
        if len(partes) == 4 and partes[1] == "blob" and indexavel(caminho):
            tamanho = int(partes[3]) if partes[3].isdigit() else 0
            if 0 < tamanho <= ARQUIVO_MAX_BYTES:
                pares.append((caminho, partes[2]))
    return sorted(pares)


def ler_blobs(repo: str, blobs: list[str]) -> dict[str, str]:
    """O conteúdo de cada blob pelo `git cat-file --batch`."""
    if not blobs:
        return {}
    p = subprocess.run(["git", "cat-file", "--batch"], cwd=repo, input=("\n".join(blobs) + "\n").encode(), capture_output=True, timeout=300)
    dados, out, pos = p.stdout, {}, 0
    while pos < len(dados):
        fim = dados.index(b"\n", pos)
        cab = dados[pos:fim].decode().split()
        pos = fim + 1
        if len(cab) != 3:
            continue
        n = int(cab[2])
        out[cab[0]] = dados[pos:pos + n].decode("utf-8", errors="replace")
        pos += n + 1
    return out


def cortar(repo: str, pares: list[tuple[str, str]]) -> dict[str, list[dict]]:
    conteudo = ler_blobs(repo, [b for _, b in pares])
    return {b: trechos(c, conteudo[b]) for c, b in pares if b in conteudo}


def cortar_pela_imagem(repo: str, pares: list[tuple[str, str]]) -> dict[str, list[dict]]:
    """Corta pelo python de /opt/codigo (com o tree-sitter); sem ele, aqui mesmo (as expressões do mapa)."""
    if not os.path.exists(PY):
        return cortar(repo, pares)
    env = {**os.environ, "PYTHONPATH": os.path.dirname(os.path.dirname(os.path.abspath(__file__)))}
    p = subprocess.run([PY, "-P", "-s", "-m", "vvbuilder_worker.codigo", "trechos", repo], input=json.dumps(pares).encode(),
                       capture_output=True, timeout=1800, env=env)
    if p.returncode != 0:
        return cortar(repo, pares)
    return json.loads(p.stdout)


# ------------------------------------------------------------------ o índice do commit, pelo worker

_feitos: set[tuple[str, str]] = set()
_andando: set[tuple[str, str]] = set()
_lock = threading.Lock()


def indexar(repo_nome: str, repo: str, api: Callable[[str, str, Any], Any], log: Callable[[str], None]) -> dict:
    """Manda ao orquestrador o índice do HEAD da pasta: os arquivos, os trechos dos blobs que faltam e o fim."""
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, timeout=30).stdout.strip()
    if not commit:
        return {"erro": "sem commit"}
    pares = arquivos(repo, commit)
    r = api("POST", "/codigo/arquivos", {"repo": repo_nome, "commit": commit, "arquivos": [list(p) for p in pares]}) or {}
    if r.get("pronto"):
        return {"commit": commit, "novos": 0}
    faltam = set(r.get("faltam") or [])
    todo = [p for p in pares if p[1] in faltam]
    vistos: set[str] = set()
    unicos = [p for p in todo if not (p[1] in vistos or vistos.add(p[1]))]
    for i in range(0, len(unicos), LOTE):
        lote = unicos[i:i + LOTE]
        cortados = cortar_pela_imagem(repo, lote)
        api("POST", "/codigo/trechos", {"itens": [{"blob": b, "caminho": c, "trechos": cortados.get(b, [])} for c, b in lote]})
    api("POST", "/codigo/pronto", {"repo": repo_nome, "commit": commit})
    log(f"[codigo] índice de {commit[:12]}: {len(pares)} arquivo(s), {len(unicos)} cortado(s) agora")
    return {"commit": commit, "novos": len(unicos)}


def garantir(repo_nome: str, repo: str, api: Callable[[str, str, Any], Any], log: Callable[[str], None]) -> None:
    """O índice do HEAD da pasta do job, numa thread: o passo não espera (a busca responde do índice anterior, ou avisa)."""
    try:
        commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, timeout=30).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return
    chave = (repo_nome, commit)
    with _lock:
        if not commit or chave in _feitos or chave in _andando:
            return
        _andando.add(chave)

    def rodar() -> None:
        try:
            indexar(repo_nome, repo, api, log)
            with _lock:
                _feitos.add(chave)
        except Exception as e:  # o índice ajuda, mas não segura o passo
            log(f"[codigo] índice de {commit[:12]} não montado: {e}")
        finally:
            with _lock:
                _andando.discard(chave)

    threading.Thread(target=rodar, name=f"codigo-{repo_nome}", daemon=True).start()


def main() -> None:
    if len(sys.argv) == 3 and sys.argv[1] == "trechos":
        pares = [tuple(p) for p in json.load(sys.stdin)]
        json.dump(cortar(sys.argv[2], pares), sys.stdout)
        return
    print("uso: python -m vvbuilder_worker.codigo trechos <repo> < [[caminho, blob], ...]", file=sys.stderr)
    sys.exit(2)


if __name__ == "__main__":
    main()
