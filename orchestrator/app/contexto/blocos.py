"""O prompt de um passo partido em blocos, com o custo em tokens de cada um e o que o agente usou de cada um.

O prompt que chega ao agente é o modelo de prompts/<passo>.md com o que o orquestrador e o worker acrescentam: o mapa do
repositório, a memória, os jobs parecidos, os fatos, os trechos que o plano cita, a passagem das etapas, as falhas dos
gates, as notas do gerente. Cada um começa com uma linha conhecida (MARCAS), e o segmentador corta o prompt nessas
linhas, sem precisar que quem montou o prompt diga onde cada bloco começa. Por isso vale também para as execuções
antigas: o agent_runs guarda o prompt (até observe.PROMPT_MAX caracteres) e os eventos das ferramentas.

Por bloco:

    nome          o da tabela MARCAS (regras_papel é o que vem antes da primeira marca: o começo fixo do prompt)
    estabilidade  papel (muda com a versão do prompt), repo (com o commit), job, rodada: é a ordem que o cache premia
    chars, tokens o tamanho; tokens = chars / CPT da família (aproximado: o tokenizador de cada provedor é outro)
    classe        prefixo (antes do primeiro bloco que muda por job: pode vir do cache entre jobs) ou variavel
    citados       os caminhos de arquivo que o bloco cita
    usados        quantos deles o agente abriu, editou ou citou num comando (o uso medido do bloco)

E da execução: lidos (os arquivos que o agente tocou) e fora (os que ele tocou sem nenhum bloco citar: o que ele teve de
ir buscar; é a "falta" do replay de contexto).
"""

from __future__ import annotations

import re
from typing import Any, Iterable

VERSAO = 1

# A ordem de estabilidade: o que muda menos vem primeiro no prompt para o prefixo cachear (graph.JOB_MARKER).
ESTABILIDADE = ("papel", "repo", "job", "rodada")

# (nome, estabilidade, começo da linha). A primeira que casa vence; a linha que não casa fica no bloco corrente.
MARCAS: tuple[tuple[str, str, re.Pattern], ...] = tuple((n, e, re.compile(p)) for n, e, p in (
    ("job", "job", r"^## Este (job|item)\s*$"),
    ("mandato", "repo", r"^## Quem você é nesta esteira"),
    ("mapa", "repo", r"^Mapa do repositório \("),
    ("gates", "repo", r"^Os gates que o VVBuilder roda"),
    ("memoria", "job", r"^## O que a esteira aprendeu neste repositório"),
    ("similares", "job", r"^## Jobs parecidos já feitos"),
    ("indice", "job", r"^## Arquivos prováveis \(índice do projeto\)"),
    ("fatos", "job", r"^## Fatos do projeto"),
    ("provas", "job", r"^## Como o projeto já provou"),
    ("fluxo", "job", r"^## Mapa do fluxo validado"),
    ("criterio", "job", r"^## Critério como teste"),
    ("cobertura", "job", r"^## Cobertura da issue"),
    ("issue", "job", r"^Issue: "),
    ("plano", "job", r"^(Plano( aprovado)?:|## O plano do Planner)\s*$"),
    ("trechos", "job", r"^Trechos que o plano cita"),
    ("historico", "rodada", r"^O que as rodadas anteriores já fizeram"),
    ("falhas", "rodada", r"^Falhas dos gates:"),
    ("trechos_falha", "rodada", r"^Linhas que as falhas citam"),
    ("passagem", "rodada", r"^## Passagem das etapas anteriores"),
    ("replanejamento", "rodada", r"^## Replanejamento"),
    ("revisao_anterior", "rodada", r"^## Revisão anterior"),
    ("diff", "rodada", r"^(\(Diff do item|\(Só o que mudou desde a revisão anterior|Diff da mudança)"),
    ("visual", "rodada", r"^## Conferência visual"),
    ("smoke", "rodada", r"^## O smoke desta rodada"),
    ("notas", "rodada", r"^(Notas do gerente:|## Nota \d+)"),
    ("ciclo_curto", "job", r"^Ciclo curto:"),
    ("pausa", "rodada", r"^## Pausa da esteira"),
))

# As arestas do grafo que cada bloco carrega: o que um passo entrega ao seguinte (seção 4.3 do plano).
ARESTAS = {"plano": "planner→coder", "trechos": "planner→coder", "historico": "fixer→fixer", "passagem": "coder→seguinte",
           "falhas": "gates→fixer", "trechos_falha": "gates→fixer", "diff": "coder→revisor", "revisao_anterior": "revisor→revisor",
           "notas": "gerente→passo"}

# chars por token. A conta é aproximada (o tokenizador de cada provedor é outro); sobra_da_cli() mostra o resto do contexto
# que não é o nosso prompt, e a dispersão dela entre execuções do mesmo agente é o erro desta conta.
CPT = {"claude": 3.5, "padrao": 4.0}

CORTE = re.compile(r"\n… \((\d+) caracteres omitidos\) …\n")
_CAMINHO = re.compile(r"(?<![\w@/.:-])(/?(?:[\w.-]+/)+[\w.-]+\.[A-Za-z][A-Za-z0-9]{0,7}|[\w-]+\.(?:py|ts|tsx|js|jsx|mjs|cs|cpp|c|h|hpp|go|rs|"
                      r"java|kt|rb|php|md|json|yaml|yml|toml|sql|css|html|sh|ps1|lua))(?=$|[\s:`'\")\],;]|\.\s)")
_CAMPOS_CAMINHO = ("file_path", "path", "filePath", "notebook_path", "pattern", "command", "cmd", "query")


def familia(agent: str | None, model: str | None = None) -> str:
    """A família do tokenizador: o Claude Code e os modelos claude-* contam com o do Claude; o resto, o padrão."""
    nome = f"{agent or ''} {model or ''}".lower()
    return "claude" if "claude" in nome or "anthropic" in nome else "padrao"


def tokens(chars: int, fam: str = "padrao", cpt: dict[str, float] | None = None) -> int:
    return int(round(chars / (cpt or CPT).get(fam, CPT["padrao"])))


def segmentar(prompt: str) -> list[dict[str, Any]]:
    """Os blocos do prompt, na ordem em que aparecem. Dois trechos seguidos com o mesmo nome viram um."""
    out: list[dict[str, Any]] = []
    nome, estab, inicio = "regras_papel", "papel", 0
    pos = 0
    for linha in prompt.splitlines(keepends=True):
        texto = linha.rstrip("\n")
        for n, e, rx in MARCAS:
            if rx.match(texto):
                if pos > inicio:
                    out.append({"nome": nome, "estabilidade": estab, "inicio": inicio, "fim": pos})
                nome, estab, inicio = n, e, pos
                break
        pos += len(linha)
    if pos > inicio or not out:
        out.append({"nome": nome, "estabilidade": estab, "inicio": inicio, "fim": pos})
    juntos: list[dict[str, Any]] = []
    for b in out:
        if juntos and juntos[-1]["nome"] == b["nome"]:
            juntos[-1]["fim"] = b["fim"]
        else:
            juntos.append(b)
    for b in juntos:
        b["chars"] = b["fim"] - b["inicio"]
    return juntos


def caminhos(texto: str) -> set[str]:
    """Os caminhos de arquivo que o texto cita (`src/a.py`, `a/b.ts:12`, `Program.cs`), sem ./ no começo."""
    return {m.group(1).removeprefix("./") for m in _CAMINHO.finditer(texto or "")}


def tocados(events: Iterable[Any] | None) -> set[str]:
    """Os arquivos que a execução tocou: o caminho das ferramentas de arquivo e o que os comandos citam."""
    out: set[str] = set()
    for e in events or []:
        if not isinstance(e, dict) or e.get("kind") != "tool_use":
            continue
        args = e.get("input")
        if isinstance(args, dict):
            for k in _CAMPOS_CAMINHO:
                v = args.get(k)
                if isinstance(v, str):
                    out |= caminhos(v) if k in ("command", "cmd", "query", "pattern") else {v.removeprefix("./")} | caminhos(v)
        elif isinstance(args, str):
            out |= caminhos(args)
    return out


def _casa(citado: str, tocado: set[str]) -> bool:
    """O citado foi tocado: o mesmo caminho, ou um termina no outro (o agente usa o absoluto, o bloco o relativo)."""
    if citado in tocado:
        return True
    return any(t.endswith("/" + citado) or citado.endswith("/" + t) for t in tocado if "/" in t or "/" in citado)


def medir(prompt: str | None, events: Iterable[Any] | None = None, agent: str | None = None, model: str | None = None,
          cpt: dict[str, float] | None = None) -> dict[str, Any]:
    """A medida bloco a bloco de uma execução (o agent_runs.data.blocos)."""
    prompt = prompt or ""
    fam = familia(agent, model)
    omitidos = sum(int(m.group(1)) for m in CORTE.finditer(prompt))
    tocado = tocados(events)
    citados_todos: set[str] = set()
    itens = []
    variavel = False
    for b in segmentar(prompt):
        texto = prompt[b["inicio"]:b["fim"]]
        cit = caminhos(texto) if b["nome"] not in ("regras_papel", "job", "issue") else set()
        citados_todos |= cit
        variavel = variavel or ESTABILIDADE.index(b["estabilidade"]) >= 2
        itens.append({"nome": b["nome"], "estabilidade": b["estabilidade"], "classe": "variavel" if variavel else "prefixo",
                      "chars": b["chars"], "tokens": tokens(b["chars"], fam, cpt), "citados": len(cit),
                      "usados": sum(1 for c in cit if _casa(c, tocado)),
                      **({"aresta": ARESTAS[b["nome"]]} if b["nome"] in ARESTAS else {})})
    fora = sorted(t for t in tocado if not any(_casa(c, {t}) for c in citados_todos))
    return {"versao": VERSAO, "familia": fam, "chars": len(prompt), "tokens": tokens(len(prompt), fam, cpt),
            **({"omitidos": omitidos} if omitidos else {}), "itens": itens, "lidos": len(tocado), "fora": len(fora)}


def sobra_da_cli(execucoes: Iterable[dict]) -> dict[str, dict[str, Any]]:
    """O que a CLI põe no contexto além do nosso prompt (o system prompt dela e os esquemas das ferramentas e do MCP), por
    agente: o contexto do pedido (data.contexto, os tokens de entrada com o cache) menos os tokens estimados do prompt, só
    nas execuções de um turno, em que o último pedido é o primeiro. É o custo fixo que as ferramentas por evidência
    (fase 2) atacam, e o erro da conta chars/cpt aparece aqui como ruído entre execuções do mesmo agente."""
    por: dict[str, list[int]] = {}
    for r in execucoes:
        data = r.get("data") or {}
        prompt, ctx = data.get("prompt"), data.get("contexto")
        if not isinstance(prompt, str) or CORTE.search(prompt) or not isinstance(ctx, (int, float)) or ctx <= 0 or r.get("turns") != 1:
            continue
        por.setdefault(str(r.get("agent") or "?"), []).append(int(ctx) - tokens(len(prompt), familia(r.get("agent"), r.get("model"))))
    out: dict[str, dict[str, Any]] = {}
    for agente, xs in por.items():
        xs.sort()
        out[agente] = {"n": len(xs), "p50": xs[len(xs) // 2], "p10": xs[len(xs) // 10], "p90": xs[min(len(xs) - 1, len(xs) * 9 // 10)]}
    return out
