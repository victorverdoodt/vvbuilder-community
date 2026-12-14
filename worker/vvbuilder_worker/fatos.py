"""Fatos do ambiente: o que uma execução descobriu falhando e que a próxima não precisa descobrir de novo.

A ideia é a das micro-skills do TokenEconomizer (Microsoft Research, microskills/envfacts.py), sem chamada de modelo: o
agente tenta uma forma de um comando, ela falha por causa do ambiente (o comando não existe, falta um módulo) e uma forma
diferente da mesma intenção funciona depois; ou toda tentativa de baixar de um host falha por rede. Cada execução manda o
que viu (observar) junto do registro dela (observe.py); o orquestrador conta por repositório e só põe o fato no prompt
depois de 3 jobs confirmarem, e o tira quando um job o contradiz (orchestrator/app/memory.py).

Duas famílias:

    forma  na mesma execução, a forma A de uma intenção (rodar os testes, o build, o gerenciador de pacotes, o
           interpretador) falha por erro de ambiente e uma forma B da mesma intenção funciona depois.
           Fato: "`A` falha aqui (comando não encontrado); use `B`." Contradiz: A funcionou numa execução.
    rede   toda chamada a um host falhou por erro de conexão e nenhuma funcionou.
           Fato: "Conexões a `host` falham no sandbox." Contradiz: uma chamada ao host funcionou.

O texto do fato só preenche esses modelos com a forma do comando (o programa e o subcomando, nunca os argumentos) e o
host: a saída do comando, que o repositório controla, não entra no prompt.
"""

from __future__ import annotations

import json
import re

SHELL = {"Bash", "bash", "shell", "run_shell_command"}

# Intenção de um trecho de comando: o que o agente queria fazer, para comparar formas diferentes da mesma coisa.
INTENCOES = (
    ("testes", re.compile(r"(^|\s)(pytest|jest|vitest|mocha|phpunit|rspec)\b|\b(npm|yarn|pnpm|bun)\s+(run\s+)?test\b|\b(dotnet|go|cargo|mvn|gradle|mix)\s+test\b|"
                          r"\bpython3?\s+-m\s+(pytest|unittest)\b|\bnode\s+--test\b")),
    ("build", re.compile(r"(^|\s)(tsc|make)\b|\b(npm|yarn|pnpm|bun)\s+(run\s+)?(build|typecheck|lint)\b|\b(dotnet|cargo|go|mvn|gradle)\s+build\b")),
    ("ferramenta", re.compile(r"\bdotnet\s+(ef|tool)\b|\bnpx\s+\S+|\b(yarn|pnpm)\s+dlx\b")),
    ("pacotes", re.compile(r"(^|\s)(npm|yarn|pnpm|bun|pip3?|poetry|uv|dotnet\s+(restore|add)|composer|bundle|go\s+mod)\b")),
    ("interpretador", re.compile(r"(^|\s|/)(python3?|node|deno|ruby|php)\b")),
)

# Erro de ambiente: o comando ou o módulo não existe aqui. Erro de teste ou de compilação não é fato do ambiente.
AMBIENTE = (
    ("comando não encontrado", re.compile(r"command not found|: not found\b|is not recognized as|Could not execute because the specified command or file was not found|"
                                          r"No such file or directory|ENOENT|executable file not found", re.I)),
    ("módulo ausente", re.compile(r"Cannot find module|ModuleNotFoundError|No module named|ERR_MODULE_NOT_FOUND|Cannot find package|could not determine executable to run", re.I)),
)
CONEXAO = re.compile(r"ECONNREFUSED|ENOTFOUND|EAI_AGAIN|ETIMEDOUT|Could not resolve host|Connection refused|getaddrinfo|Failed to connect|"
                     r"CONNECT tunnel failed|Network is unreachable|403 Forbidden|Temporary failure in name resolution", re.I)
HOST = re.compile(r"https?://([A-Za-z0-9.-]+\.[A-Za-z]{2,})")
HOST_ERRO = re.compile(r"(?:Could not resolve host:?|ENOTFOUND|getaddrinfo \w+)\s+([A-Za-z0-9.-]+\.[A-Za-z]{2,})")
LOCAL = ("localhost", "127.0.0.1", "0.0.0.0")
# Nomes reservados para teste (os mocks atendem; sandbox.py): uma falha neles é do teste, não do ambiente.
RESERVADOS = (".test", ".example", ".invalid", ".localhost")


def _comando(raw: str) -> str:
    """O comando do evento tool_use: o input vem em JSON (às vezes cortado no meio, por observe.clip)."""
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
        if isinstance(value, dict) and isinstance(value.get("command"), (str, list)):
            cmd = value["command"]
            return " ".join(cmd) if isinstance(cmd, list) else cmd
    except ValueError:
        pass
    m = re.search(r'"command"\s*:\s*"((?:[^"\\]|\\.)*)', str(raw))
    return _texto_json(m.group(1)) if m else ""


_LEITOR = json.JSONDecoder(strict=False)


def _texto_json(corpo: str) -> str:
    """O conteúdo de uma string JSON sem as aspas, talvez cortado no meio de um escape (\\u00): lido como JSON, que
    mantém o UTF-8. O unicode_escape de antes lia cada byte como Latin-1 ("Reunião" virava "ReuniÃ£o", 14/12)."""
    for corte in range(6):
        try:
            return _LEITOR.decode('"' + corpo[:len(corpo) - corte] + '"')
        except ValueError:
            continue
    return re.sub(r"\\(.)", lambda e: {"n": "\n", "t": "\t", "r": "\r"}.get(e.group(1), e.group(1)), corpo)


def forma(segmento: str) -> str:
    """O programa e o subcomando, sem argumentos nem caminhos: `npx tsc`, `dotnet ef`, `python3 -m pytest`."""
    tokens = segmento.strip().split()
    while tokens and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[0]):  # VAR=valor na frente do comando
        tokens = tokens[1:]
    if not tokens:
        return ""
    tokens[0] = tokens[0].rsplit("/", 1)[-1]
    if len(tokens) >= 3 and (tokens[1] == "-m" or tokens[:2] in (["npm", "run"], ["yarn", "run"], ["pnpm", "run"])):
        return " ".join(tokens[:3])
    if len(tokens) >= 2 and re.match(r"^(--)?[a-z][\w:-]*$", tokens[1]):
        return " ".join(tokens[:2])
    return tokens[0]


def intencao(segmento: str) -> str | None:
    for nome, rx in INTENCOES:
        if rx.search(segmento):
            return nome
    return None


def _segmento(comando: str) -> tuple[str, str] | None:
    """O trecho do comando com intenção (o último, que é o que costuma falhar: `cd x && npm test`)."""
    achado = None
    for seg in re.split(r"&&|\|\||;|\|", comando):
        if (i := intencao(seg)) is not None:
            achado = (i, seg)
    return achado


def observar(events: list[dict]) -> dict:
    """O que a execução mostra do ambiente: fatos que ela confirma (forma e rede), as formas que funcionaram e os hosts
    alcançados, para o orquestrador confirmar ou contradizer os fatos que já tem."""
    usos = {e.get("id"): e for e in events if e.get("kind") == "tool_use" and e.get("name") in SHELL}
    chamadas = []
    for e in events:
        if e.get("kind") != "tool_result" or e.get("id") not in usos:
            continue
        comando = _comando(usos[e["id"]].get("input") or "")
        if comando:
            chamadas.append((comando, str(e.get("output") or ""), bool(e.get("error"))))
    falhas: dict[tuple[str, str], str] = {}  # (intenção, forma) → classe do erro de ambiente
    fatos: dict[str, str] = {}
    funcionou: set[str] = set()
    hosts_falha: set[str] = set()
    hosts_ok: set[str] = set()
    for comando, saida, erro in chamadas:
        hosts = {h.lower() for h in HOST.findall(comando)} | {h.lower() for h in HOST_ERRO.findall(saida)}
        hosts = {h for h in hosts if h not in LOCAL and not h.endswith(RESERVADOS)}
        if erro and CONEXAO.search(saida):
            hosts_falha |= hosts
        elif not erro:
            hosts_ok |= hosts
        achado = _segmento(comando)
        if achado is None:
            continue
        intent, seg = achado
        f = forma(seg)
        if not f:
            continue
        classe = next((nome for nome, rx in AMBIENTE if rx.search(saida)), None) if erro else None
        if classe:
            falhas.setdefault((intent, f), classe)
        elif not erro:
            funcionou.add(f"forma:{intent}:{f}")
            for (i, a), c in list(falhas.items()):
                if i == intent and a != f:
                    fatos[f"forma:{i}:{a}"] = f"`{a}` falha aqui ({c}); use `{f}`."
                    del falhas[(i, a)]
    # A forma que falhou e também funcionou na mesma execução não é fato do ambiente (a falha foi de outra coisa).
    fatos = {k: t for k, t in fatos.items() if k not in funcionou}
    for h in sorted(hosts_falha - hosts_ok):
        fatos[f"rede:{h}"] = f"Conexões a `{h}` falham no sandbox: não dependa de baixar nada de lá."
    return {"confirma": [{"chave": k, "texto": t} for k, t in fatos.items()], "funcionou": sorted(funcionou),
            "hosts_ok": sorted(hosts_ok)}
