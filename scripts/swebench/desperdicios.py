"""Os desperdícios de cada braço do SWE-bench, lidos das trajetórias do export (benchmark_swe.exportar): o que gastou
tokens sem levar a resolução, cada um com a ação sugerida para a esteira. Só biblioteca padrão.

    releitura   o mesmo arquivo lido de novo no mesmo passo (o trecho já estava no contexto)
    laço        a mesma chamada de ferramenta, com a mesma entrada, três vezes ou mais no mesmo passo
    erro        a mesma ferramenta falhando com o mesmo erro mais de uma vez no mesmo passo
    mcp_ocioso  o MCP aberto no passo sem nenhuma chamada (o catálogo dele foi em cada turno)

Os tokens são estimados pelo tamanho do que voltou (4 caracteres por token); servem para ordenar, não para cobrar.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict

LEITURA = re.compile(r"^(read|view|read_file|cat|open)$", re.I)
# Esperar o mesmo comando várias vezes é o uso certo (ambiente_mcp: aguardar_ambiente), não um laço.
ESPERAS = re.compile(r"aguardar_ambiente$")
SHELL_LE = re.compile(r"^\s*(cat|head|tail|sed -n|less|nl)\b[^|;&]*?\s([\w./-]+\.\w+)")
ACOES = {
    "releitura": "o Coder/Fixer recebe o trecho no prompt (trechos.py) ou o passe de bastão diz o que já foi lido",
    "laço": "a guarda de turnos (teto_turnos) corta a repetição e a nota do gerente pede outra abordagem",
    "erro": "a nota da ferramenta explica o uso certo, ou o erro vira diagnóstico na triagem",
    "mcp_ocioso": "o núcleo desliga o MCP neste tipo de tarefa (nucleo_mcp, mcp_desligados)",
}


def _tok(x) -> int:
    return len(x if isinstance(x, str) else json.dumps(x, ensure_ascii=False, default=str)) // 4 if x else 0


def _caminho(nome: str, entrada) -> str | None:
    e = entrada if isinstance(entrada, dict) else {}
    if isinstance(entrada, str):
        try:
            e = json.loads(entrada)
        except ValueError:
            e = {"command": entrada}
    if LEITURA.match(nome or ""):
        p = e.get("filePath") or e.get("file_path") or e.get("path")
        return str(p) if p else None
    if (nome or "").lower() in ("bash", "shell", "run_shell_command") and (m := SHELL_LE.match(str(e.get("command") or ""))):
        return m.group(2)
    return None


def do_passo(passo: dict) -> list[dict]:
    eventos = passo.get("events") or []
    saidas = {ev.get("id"): ev for ev in eventos if ev.get("kind") == "tool_result"}
    lidos: Counter = Counter()
    chamadas: Counter = Counter()
    erros: Counter = Counter()
    custo: dict = defaultdict(int)
    for ev in eventos:
        if ev.get("kind") != "tool_use":
            continue
        res = saidas.get(ev.get("id")) or {}
        t = _tok(res.get("output"))
        chave = (ev.get("name"), json.dumps(ev.get("input"), sort_keys=True, default=str))
        chamadas[chave] += 1
        custo[("laço", chave)] += t
        if (p := _caminho(str(ev.get("name") or ""), ev.get("input"))):
            lidos[p] += 1
            if lidos[p] > 1:
                custo[("releitura", p)] += t
        if res.get("error"):
            k = (ev.get("name"), str(res.get("output") or "")[:120])
            erros[k] += 1
            custo[("erro", k)] += t
    out = []
    for p, n in lidos.items():
        if n > 1:
            out.append({"tipo": "releitura", "detalhe": f"{p} lido {n} vezes", "tokens": custo[("releitura", p)]})
    for (nome, entrada), n in chamadas.items():
        if n >= 3 and not ESPERAS.search(str(nome or "")):
            out.append({"tipo": "laço", "detalhe": f"{nome} {entrada[:120]} repetido {n} vezes", "tokens": custo[("laço", (nome, entrada))] * (n - 1) // n})
    for (nome, msg), n in erros.items():
        if n > 1:
            out.append({"tipo": "erro", "detalhe": f"{nome} falhou {n} vezes: {msg}", "tokens": custo[("erro", (nome, msg))]})
    return out


def da_linha(linha: dict) -> list[dict]:
    base = {"instancia": linha["instancia"], "resolvido": linha.get("resolvido")}
    out = [{**base, "passo": p.get("step"), **d} for p in linha.get("passos") or [] for d in do_passo(p)]
    for m in linha.get("mcps") or []:
        if not m.get("chamadas"):
            out.append({**base, "passo": m.get("passo"), "tipo": "mcp_ocioso", "detalhe": f"MCP {m.get('mcp')} aberto sem chamada",
                        "tokens": int(m.get("bytes_saida") or 0) // 4})
    return out


def top(linhas: list[dict], n: int = 10) -> list[dict]:
    """Os n maiores desperdícios de um braço, agrupados por tipo e detalhe (o mesmo MCP ocioso em 30 passos é um só)."""
    grupos: dict = {}
    for d in (d for linha in linhas for d in da_linha(linha)):
        chave = (d["tipo"], re.sub(r"\d+ vezes", "N vezes", d["detalhe"]) if d["tipo"] != "mcp_ocioso" else d["detalhe"])
        g = grupos.setdefault(chave, {"tipo": d["tipo"], "detalhe": d["detalhe"], "tokens": 0, "vezes": 0, "instancias": set(), "acao": ACOES[d["tipo"]]})
        g["tokens"] += d["tokens"]
        g["vezes"] += 1
        g["instancias"].add(d["instancia"])
    ordem = sorted(grupos.values(), key=lambda g: (-g["tokens"], -g["vezes"]))[:n]
    return [{**g, "instancias": sorted(g["instancias"])} for g in ordem]
