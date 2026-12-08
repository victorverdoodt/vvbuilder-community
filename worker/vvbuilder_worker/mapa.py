"""O mapa do repositório para o Planner (e para o Coder quando não há plano): cada arquivo de código com os símbolos de
primeiro nível e as rotas que ele declara, numa linha.

Sem o mapa, o agente gasta as primeiras voltas listando pastas e abrindo arquivos para se achar, e cada volta reenvia o
contexto inteiro. Com ele, vai direto ao arquivo certo. É o repo map do Aider, mais simples: expressões regulares por
linguagem em vez de tree-sitter (sem dependência nova na imagem) e ordem por caminho em vez de ranking, para o mapa ser
o mesmo em todo job do repositório e ficar no começo do prompt que o cache reaproveita.

Fica de fora o que o agente não precisa ler para se achar: testes, código gerado, migrations, dependências e build.
"""

import os
import re
import subprocess

MARK = "{{mapa}}"
MAP_MAX = 8000
FILE_MAX_BYTES = 300_000
SYMBOLS_MAX = 10

_SKIP = re.compile(r"(^|/)(node_modules|dist|build|out|bin|obj|vendor|\.next|coverage|gen|generated|Migrations|migrations|"
                   r"__pycache__|\.git|\.vvbuilder)/|(\.min\.js|\.d\.ts|\.gen\.ts|\.g\.cs|\.Designer\.cs|ModelSnapshot\.cs)$"
                   r"|(^|/)(tests?|__tests__|e2e|spec)/|\.(test|spec)\.\w+$|_test\.(go|py)$|(^|/)test_\w+\.py$|Tests?\.cs$")

_TS = [re.compile(r"^export\s+(?:default\s+)?(?:declare\s+)?(?:async\s+)?(?:abstract\s+)?(?:function\*?|class|const|let|interface|type|enum)\s+(\w+)", re.M),
       re.compile(r"^(?:async\s+)?(?:function\*?|class)\s+(\w+)", re.M)]
_ROUTES_JS = re.compile(r"\b(?:app|router|server|fastify)\.(get|post|put|patch|delete)\(\s*['\"`]([^'\"`]+)")
_PY = [re.compile(r"^(?:async\s+)?(?:def|class)\s+(\w+)", re.M)]
_ROUTES_PY = re.compile(r"^@\w+\.(get|post|put|patch|delete)\(\s*['\"]([^'\"]+)", re.M)
_CS = [re.compile(r"^\s*(?:public|internal)\s+(?:(?:static|sealed|abstract|partial|readonly)\s+)*(?:class|record|interface|enum|struct)\s+(\w+)", re.M),
       re.compile(r"^\s*public\s+(?:(?:static|async|override|virtual)\s+)*[\w<>\[\],.? ]+?\s+(\w+)\s*\(", re.M)]
_ROUTES_CS = re.compile(r"\.Map(Get|Post|Put|Patch|Delete)\(\s*\"([^\"]*)\"")
_GO = [re.compile(r"^func\s+(?:\([^)]*\)\s*)?(\w+)", re.M), re.compile(r"^type\s+(\w+)", re.M)]
_JAVA = [re.compile(r"^\s*public\s+(?:(?:static|final|abstract)\s+)*(?:class|interface|enum|record)\s+(\w+)", re.M),
         re.compile(r"^\s*public\s+(?:(?:static|final|synchronized)\s+)*[\w<>\[\],.? ]+?\s+(\w+)\s*\(", re.M)]

LANGS: dict[str, tuple[list[re.Pattern], re.Pattern | None]] = {
    **{ext: (_TS, _ROUTES_JS) for ext in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")},
    ".py": (_PY, _ROUTES_PY), ".cs": (_CS, _ROUTES_CS), ".go": (_GO, None), ".java": (_JAVA, None), ".kt": (_JAVA, None),
}


def files(repo: str) -> list[str]:
    try:
        out = subprocess.run(["git", "ls-files"], cwd=repo, capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    return sorted(p for p in out.splitlines() if os.path.splitext(p)[1] in LANGS and not _SKIP.search(p))


def symbols(path: str, text: str) -> list[str]:
    patterns, routes = LANGS[os.path.splitext(path)[1]]
    names: list[str] = []
    for p in patterns:
        names += [n for n in p.findall(text) if n not in names and n not in ("main", "constructor")]
    found = [f"{m.upper()} {r or '/'}" for m, r in routes.findall(text)] if routes else []
    return found + names


def build(repo: str, limit: int = MAP_MAX, per_file: int = SYMBOLS_MAX) -> str:
    entries: list[tuple[str, list[str]]] = []
    for path in files(repo):
        full = os.path.join(repo, path)
        try:
            if os.path.getsize(full) > FILE_MAX_BYTES:
                entries.append((path, []))
                continue
            with open(full, encoding="utf-8", errors="replace") as f:
                entries.append((path, symbols(path, f.read())))
        except OSError:
            continue
    if not entries:
        return ""

    def render(n: int) -> list[str]:
        return [f"{p}: {', '.join(s[:n])}{', …' if len(s) > n else ''}" if s and n else p for p, s in entries]

    for n in (per_file, 4, 0):
        lines = render(n)
        if sum(len(x) + 1 for x in lines) <= limit:
            return "\n".join(lines)
    # Nem só os caminhos cabem: os primeiros arquivos de cada pasta, e o resto contado.
    out, size, by_dir = [], 0, {}
    for p in lines:
        by_dir.setdefault(os.path.dirname(p), []).append(p)
    for d, ps in by_dir.items():
        line = f"{d or '.'}/: {', '.join(os.path.basename(p) for p in ps[:6])}{f' e mais {len(ps) - 6}' if len(ps) > 6 else ''}"
        if size + len(line) > limit:
            out.append(f"(mais {len(by_dir) - len(out)} pasta(s) fora do mapa)")
            break
        out.append(line)
        size += len(line) + 1
    return "\n".join(out)


def with_map(prompt: str, repo: str, ligado: bool = True) -> str:
    """Troca o {{mapa}} pelo mapa do repositório; sem arquivo de código, ou com o mecanismo desligado (mecanismos.py), a
    linha some."""
    if MARK not in prompt:
        return prompt
    text = build(repo) if ligado else ""
    if not text:
        return re.sub(r"\n*" + re.escape(MARK) + r"\n*", "\n", prompt)
    return prompt.replace(MARK, "Mapa do repositório (arquivos de código, sem testes nem gerados, com os símbolos e as rotas que "
                                "declaram; use para ir direto ao arquivo, sem listar pastas):\n```\n" + text + "\n```")
