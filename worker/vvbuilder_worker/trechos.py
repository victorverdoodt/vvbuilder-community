"""Os trechos de código que o plano cita, anexados ao prompt do Coder, e os que as falhas dos gates citam, no do Fixer.

O Planner já leu o repositório para escrever o plano e diz onde mexer como `caminho:início-fim`. Sem os trechos, o Coder
abre os mesmos arquivos de novo, e cada leitura é uma volta a mais com o contexto inteiro reenviado. Aqui o worker
copia essas linhas (com um pouco de margem) do repositório como está, no lugar do {{trechos}} do prompt.

Com o mecanismo "contexto" (mecanismos.py), o Fixer recebe também as linhas que as falhas citam (o {{trechos_falha}} do
fix.md): a linha do teste que quebrou e a do código na pilha, como estão no repositório, sem abrir os arquivos para
achá-las. A pilha cita o caminho absoluto do sandbox (`File "/work/repo/app/x.py", line 12`, `at ... in /src/A.cs:line 9`),
que vira relativo ao repositório; o que não é do repositório (a biblioteca, o runtime) fica de fora.

Fica de fora o que não é código do repositório: caminho fora da pasta, .git, .env e arquivos de chave ou certificado.
"""

import os
import re

MARK = "{{trechos}}"
# A parte do job no prompt (graph.JOB_MARKER do orquestrador): só ela é lida atrás de referências.
JOB_MARKER = "## Este job"
# Linhas de margem antes e depois de cada trecho, o maior trecho, e o teto do bloco todo (caracteres).
MARGIN = 3
SNIPPET_MAX_LINES = 120
BLOCK_MAX = 12_000
REFS_MAX = 12

_REF = re.compile(r"(?<![\w/.-])((?:[\w.-]+/)*[\w.-]+\.[A-Za-z0-9]+):(\d+)(?:\s*[-–]\s*(\d+))?")
_SKIP = re.compile(r"(^|/)(\.git|node_modules)(/|$)|(^|/)\.env|\.(pem|key|pfx|p12|crt|cer|jks|keystore)$", re.I)


def refs(text: str) -> list[tuple[str, int, int]]:
    """As referências `caminho:linha` ou `caminho:início-fim` do texto, na ordem, com os intervalos do mesmo arquivo
    que se tocam juntos."""
    found: dict[str, list[list[int]]] = {}
    for path, a, b in _REF.findall(text or ""):
        start, end = int(a), int(b or a)
        if start < 1 or end < start:
            continue
        found.setdefault(path[2:] if path.startswith("./") else path, []).append([start, end])
    out = []
    for path, ranges in found.items():
        ranges.sort()
        merged = [ranges[0]]
        for s, e in ranges[1:]:
            if s <= merged[-1][1] + 2 * MARGIN + 1:
                merged[-1][1] = max(merged[-1][1], e)
            else:
                merged.append([s, e])
        out += [(path, s, e) for s, e in merged]
    return out[:REFS_MAX]


def _inside(repo: str, path: str) -> str | None:
    if _SKIP.search(path) or os.path.isabs(path):
        return None
    root = os.path.realpath(repo)
    full = os.path.realpath(os.path.join(root, path))
    return full if full.startswith(root + os.sep) and os.path.isfile(full) else None


MARK_FALHA = "{{trechos_falha}}"
# A pilha do Python (File "x.py", line 12), a do .NET (in /x/A.cs:line 9) e o resto que já vem caminho:linha.
_PILHA = (re.compile(r'File "([^"]+)", line (\d+)'), re.compile(r"\bin (\S+\.\w+):line (\d+)"))
_ABS = re.compile(r"(?<![\w.-])(/[\w./-]+\.[A-Za-z0-9]+):(\d+)")


def citacoes_das_falhas(repo: str, text: str) -> str:
    """As citações das falhas como `caminho:linha` relativo ao repositório, uma por linha, na ordem em que aparecem."""
    raiz = os.path.realpath(repo) + os.sep
    achados: list[tuple[int, str]] = []
    for rx in (*_PILHA, _ABS):
        achados += [(m.start(), f"{m.group(1)}:{m.group(2)}") for m in rx.finditer(text or "")]
    achados += [(m.start(), m.group(0)) for m in _REF.finditer(text or "") if not m.group(1).startswith("/")]
    out = []
    for _, ref in sorted(achados):
        caminho, _, linha = ref.rpartition(":")
        if os.path.isabs(caminho):
            real = os.path.realpath(caminho)
            # O caminho do sandbox pode não ser o do worker: o final que existe no repositório vale (/work/repo/a/b.py).
            caminho = real[len(raiz):] if real.startswith(raiz) else _sufixo(repo, caminho)
            if not caminho:
                continue
        out.append(_definicao(repo, caminho, int(linha)))
    return "\n".join(dict.fromkeys(out))


DEFINICAO_MAX = 60


def _definicao(repo: str, caminho: str, linha: int) -> str:
    """A função ou o método que contém a linha (codigo.simbolos), quando é curto; senão, a linha com a margem."""
    full = _inside(repo, caminho)
    if full and os.path.getsize(full) <= 512_000:
        from . import codigo
        try:
            with open(full, encoding="utf-8") as f:
                defs = codigo.simbolos(caminho, f.read())
        except (OSError, UnicodeDecodeError, ValueError):
            defs = []
        dentro = [d for d in defs if d["inicio"] <= linha <= d["fim"] and d["fim"] - d["inicio"] < DEFINICAO_MAX]
        if dentro:
            d = max(dentro, key=lambda d: d["inicio"])  # a mais interna
            return f"{caminho}:{d['inicio']}-{d['fim']}"
    return f"{caminho}:{linha}"


def _sufixo(repo: str, caminho: str) -> str | None:
    partes = caminho.strip("/").split("/")
    for i in range(1, len(partes)):
        rel = "/".join(partes[i:])
        if os.path.isfile(os.path.join(repo, rel)):
            return rel
    return None


def com_trechos_da_falha(prompt: str, repo: str, failures: str, ligado: bool) -> str:
    """Troca o {{trechos_falha}} pelas linhas que as falhas citam (com o mecanismo "contexto"); sem elas, a linha some."""
    if MARK_FALHA not in prompt:
        return prompt
    text = block(repo, citacoes_das_falhas(repo, failures), "Linhas que as falhas citam, como estão agora no repositório") if ligado else ""
    return prompt.replace(MARK_FALHA, text) if text else re.sub(r"\n*" + re.escape(MARK_FALHA) + r"\n*", "\n", prompt)


def block(repo: str, text: str, titulo: str = "Trechos que o plano cita, como estão agora no repositório") -> str:
    parts: list[str] = []
    size = 0
    left = 0
    for path, start, end in refs(text):
        full = _inside(repo, path)
        if not full:
            continue
        try:
            with open(full, encoding="utf-8") as f:
                lines = f.read().splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        a = max(1, start - MARGIN)
        b = min(len(lines), end + MARGIN, a + SNIPPET_MAX_LINES - 1)
        if a > len(lines):
            continue
        body = "\n".join(f"{n:>5}  {lines[n - 1]}" for n in range(a, b + 1))
        cut = " (cortado)" if b < min(len(lines), end + MARGIN) else ""
        part = f"`{path}` linhas {a}-{b}{cut}:\n```\n{body}\n```"
        if size + len(part) > BLOCK_MAX:
            left += 1
            continue
        parts.append(part)
        size += len(part)
    if not parts:
        return ""
    more = f"\n\n(Mais {left} trecho(s) ficaram de fora pelo limite de tamanho.)" if left else ""
    return f"{titulo} (leia mais só se precisar):\n\n" + "\n\n".join(parts) + more


def with_snippets(prompt: str, repo: str) -> str:
    """Troca o {{trechos}} pelos trechos que o texto depois dele cita (o plano); sem trecho, a linha some."""
    if MARK not in prompt:
        return prompt
    text = block(repo, prompt[prompt.find(JOB_MARKER):] if JOB_MARKER in prompt else prompt)
    return prompt.replace(MARK, text) if text else re.sub(r"\n*" + re.escape(MARK) + r"\n*", "\n", prompt)
