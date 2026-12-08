"""O protocolo entre os agentes da esteira: o pacote tipado de cada aresta, com vocabulário fechado e teto de tamanho.

Seção 4.3 do plano do orquestrador token-eficiente. Rotina é esquema, novidade é texto: o que se repete entre passos (o
plano aprovado, a falha dos gates) vai num pacote com campos fixos, o mesmo para todas as CLIs, e a linguagem natural fica
só no `duvida` e no `espera_voce`, com teto de 100 palavras. Um Coder no Claude Code e um Fixer no OpenCode leem o mesmo
pacote.

Este arquivo existe igual no orquestrador (orchestrator/app/protocolo.py) e no worker (worker/vvbuilder_worker/protocolo.py):
os testes dos dois lados conferem que as cópias são idênticas. Python stdlib, sem chamada de modelo.

    ESQUEMAS[aresta]           JSON Schema estrito (todo campo em required, opcional como null), para --json-schema
    validar(aresta, pacote)    os erros do pacote (vazio = no esquema), sem biblioteca de JSON Schema
    plano_de_texto(texto)      o plano de hoje, em Markdown livre, lido para o pacote Planner → Coder
    pacote_falhas(gates, ...)  o resultado dos gates como a lista de falhas gates → Fixer
    espera_voce(texto)         a pergunta ao gerente ou ao Victor, no teto; com pedido, o recurso tipado que o painel
                               sabe atender (RECURSOS: um repositório ligado, uma página, um arquivo na entrada...)
    tamanho(pacote)            os caracteres do pacote em JSON compacto (o que ele custa no prompt)

Na fase 1 o protocolo roda em sombra: o prompt continua com o texto de hoje, e o registro mede o pacote ao lado
(agent_runs.data.protocolo): quantos caracteres ele teria e se o texto do agente já caberia no esquema (fora_do_esquema).
"""

from __future__ import annotations

import json
import re
from typing import Any

VERSAO = 1

ARESTAS = ("planner→coder", "gates→fixer", "espera_voce")
TETO = {"planner→coder": 1500, "gates→fixer": 3000, "espera_voce": 600}
PALAVRAS_MAX = 100
PASSOS_MAX = 7
RISCOS_MAX = 3
TRECHO_LINHAS = 20

# O vocabulário fechado (português, como o painel e o PR).
VERBOS = ("criar", "mudar", "remover", "mover", "testar", "medir", "documentar", "configurar", "conferir")
_SINONIMOS = {"adicionar": "criar", "incluir": "criar", "implementar": "criar", "escrever": "criar", "novo": "criar", "nova": "criar",
              "alterar": "mudar", "ajustar": "mudar", "corrigir": "mudar", "trocar": "mudar", "atualizar": "mudar", "tratar": "mudar",
              "refatorar": "mudar", "apagar": "remover", "tirar": "remover", "excluir": "remover", "renomear": "mover",
              "rodar": "testar", "cobrir": "testar", "validar": "conferir", "verificar": "conferir", "checar": "conferir",
              "reproduzir": "medir", "investigar": "medir", "registrar": "documentar", "anotar": "documentar"}
PAPEIS_ARQUIVO = ("mudar", "criar", "ler", "testar")
CLASSES = ("codigo", "teste", "compilacao", "lint", "contrato", "regressao", "visual", "infra", "parado", "tempo", "nao_alcancado")
# O que uma entrega pode precisar ter à mão antes de começar (faltantes.py no orquestrador): o pedido tipado do espera_voce.
RECURSOS = ("produto", "repositorio", "pagina", "arquivo", "credencial_demo", "voz", "midia_terceiro", "ambiente")

_TEXTO = {"type": "string"}
_TEXTO_OU_NULL = {"type": ["string", "null"]}
_INT_OU_NULL = {"type": ["integer", "null"]}


def _objeto(props: dict) -> dict:
    return {"type": "object", "additionalProperties": False, "required": list(props), "properties": props}


ESQUEMAS: dict[str, dict] = {
    "planner→coder": _objeto({
        "objetivo": _TEXTO,
        "arquivos": {"type": "array", "items": _objeto({"caminho": _TEXTO, "papel": {"type": "string", "enum": list(PAPEIS_ARQUIVO)},
                                                         "linhas": _TEXTO_OU_NULL})},
        "passos": {"type": "array", "maxItems": PASSOS_MAX, "items": _objeto({"verbo": {"type": "string", "enum": list(VERBOS)}, "alvo": _TEXTO})},
        "criterio": {"type": "array", "items": _TEXTO},
        "riscos": {"type": "array", "maxItems": RISCOS_MAX, "items": _TEXTO},
        "duvida": _TEXTO_OU_NULL,
    }),
    "gates→fixer": _objeto({
        "falhas": {"type": "array", "items": _objeto({
            "classe": {"type": "string", "enum": list(CLASSES)}, "gate": _TEXTO, "arquivo": _TEXTO_OU_NULL, "linha": _INT_OU_NULL,
            "trecho": _TEXTO, "mensagem": _TEXTO, "hipotese": _TEXTO_OU_NULL, "ja_tentado": {"type": "array", "items": _TEXTO}})},
    }),
    "espera_voce": _objeto({"pergunta": _TEXTO, "opcoes": {"type": "array", "items": _TEXTO},
                            "pedido": {"type": ["object", "null"], "additionalProperties": False, "required": ["tipo", "para", "detalhe"],
                                       "properties": {"tipo": {"type": "string", "enum": list(RECURSOS)}, "para": _TEXTO_OU_NULL, "detalhe": _TEXTO_OU_NULL}}}),
}


# ------------------------------------------------------------------ validar

def _tipo_ok(v: Any, tipo: str | list) -> bool:
    tipos = tipo if isinstance(tipo, list) else [tipo]
    for t in tipos:
        if t == "null" and v is None or t == "string" and isinstance(v, str) or t == "array" and isinstance(v, list) \
                or t == "object" and isinstance(v, dict) or t == "integer" and isinstance(v, int) and not isinstance(v, bool):
            return True
    return False


def _validar(v: Any, esq: dict, onde: str, erros: list[str]) -> None:
    if not _tipo_ok(v, esq["type"]):
        erros.append(f"{onde}: tipo {type(v).__name__}, esperado {esq['type']}")
        return
    if "enum" in esq and v not in esq["enum"]:
        erros.append(f"{onde}: {v!r} fora do vocabulário")
    if isinstance(v, list):
        if len(v) > esq.get("maxItems", len(v)):
            erros.append(f"{onde}: {len(v)} itens, máximo {esq['maxItems']}")
        for i, x in enumerate(v):
            _validar(x, esq["items"], f"{onde}[{i}]", erros)
    if isinstance(v, dict):
        props = esq.get("properties", {})
        for k in esq.get("required", []):
            if k not in v:
                erros.append(f"{onde}.{k}: faltando")
        for k, x in v.items():
            if k not in props:
                erros.append(f"{onde}.{k}: campo fora do esquema")
            else:
                _validar(x, props[k], f"{onde}.{k}", erros)


def tamanho(pacote: Any) -> int:
    return len(json.dumps(pacote, ensure_ascii=False, separators=(",", ":")))


def palavras(texto: str | None) -> int:
    return len((texto or "").split())


def validar(aresta: str, pacote: Any) -> list[str]:
    """Os erros do pacote contra o esquema e o teto da aresta; vazio quando está no protocolo."""
    erros: list[str] = []
    _validar(pacote, ESQUEMAS[aresta], aresta, erros)
    if not erros and tamanho(pacote) > TETO[aresta]:
        erros.append(f"{aresta}: {tamanho(pacote)} caracteres, teto {TETO[aresta]}")
    livre = (pacote or {}).get("duvida") if aresta == "planner→coder" else (pacote or {}).get("pergunta") if aresta == "espera_voce" else None
    if isinstance(livre, str) and palavras(livre) > PALAVRAS_MAX:
        erros.append(f"{aresta}: texto livre com {palavras(livre)} palavras, máximo {PALAVRAS_MAX}")
    return erros


# ------------------------------------------------------------------ do texto de hoje para o pacote

_CAMINHO = re.compile(r"`?((?:[\w.-]+/)*[\w.-]+\.[A-Za-z][A-Za-z0-9]{0,7})(?::(\d+(?:-\d+)?))?`?")
_ITEM = re.compile(r"^\s*(?:\d+[.)]|[-*+])\s+(.*\S)")
_TITULO = re.compile(r"^\s*(?:#{1,6}\s+|\*\*)(.+?)(?:\*\*)?:?\s*$")
_DUVIDA = re.compile(r"^\s*[*_`]*(Decisão|Decisao)[*_`]*\s*:\s*(.+)$", re.I)


def verbo(texto: str) -> str:
    """O verbo do vocabulário para o começo do passo ("Tratar o 404 em ..." → mudar); sem casar, mudar."""
    for w in re.findall(r"[a-zà-úç]+", texto.lower())[:3]:
        if w in VERBOS:
            return w
        if w in _SINONIMOS:
            return _SINONIMOS[w]
        if w.endswith(("ar", "er", "ir")) and w[:-2] + "ar" in _SINONIMOS:
            return _SINONIMOS[w[:-2] + "ar"]
    return "mudar"


def _corta(texto: str, n: int) -> str:
    texto = " ".join(texto.split())
    return texto if len(texto) <= n else texto[: n - 1].rstrip() + "…"


def plano_de_texto(texto: str) -> dict[str, Any]:
    """O plano em Markdown livre lido para o pacote Planner → Coder: os itens numerados viram passos (até 7), os caminhos
    viram arquivos (com as linhas quando o plano diz caminho:início-fim), o que vem sob um título de critério ou de pronto
    vira critério, sob risco vira risco, e a última linha "Decisão:" vira a dúvida."""
    secao = ""
    objetivo, passos, criterio, riscos, duvida = "", [], [], [], None
    arquivos: dict[str, dict] = {}
    for linha in (texto or "").splitlines():
        if not linha.strip():
            continue
        if m := _DUVIDA.match(linha):
            duvida = _corta(m.group(2), 600)
            continue
        if (m := _TITULO.match(linha)) and not _ITEM.match(linha):
            secao = m.group(1).lower()
            continue
        for c in _CAMINHO.finditer(linha):
            if "/" in c.group(1) or c.group(2):
                a = arquivos.setdefault(c.group(1), {"caminho": c.group(1), "papel": "mudar", "linhas": None})
                a["linhas"] = a["linhas"] or c.group(2)
                if "test" in c.group(1).lower():
                    a["papel"] = "testar"
        item = _ITEM.match(linha)
        corpo = item.group(1) if item else linha.strip()
        if any(k in secao for k in ("critério", "criterio", "pronto", "verifica", "aceite")) and item:
            criterio.append(_corta(corpo, 200))
        elif "risco" in secao and item:
            riscos.append(_corta(corpo, 200))
        elif item:
            passos.append({"verbo": verbo(corpo), "alvo": _corta(corpo, 160)})
        elif not objetivo:
            objetivo = _corta(corpo, 200)
    return {"objetivo": objetivo, "arquivos": list(arquivos.values())[:20], "passos": passos, "criterio": criterio[:10],
            "riscos": riscos, "duvida": duvida}


_ERRO = re.compile(r"(error|erro|fail|falh|assert|exception|traceback|expected|esperado|✗|×)", re.I)
_LOCAL = re.compile(r"((?:[\w.-]+/)*[\w.-]+\.[A-Za-z][A-Za-z0-9]{0,7})[:(](\d+)")


def _classe_do_gate(nome: str, g: dict, classe: str | None) -> str:
    if classe in ("infra", "parado", "tempo", "nao_alcancado"):
        return classe
    n = nome.lower()
    for chave, c in (("lint", "lint"), ("build", "compilacao"), ("compil", "compilacao"), ("typecheck", "compilacao"),
                     ("contrato", "contrato"), ("vvpost", "contrato"), ("screenshot", "visual"), ("captur", "visual"),
                     ("smoke", "regressao"), ("test", "teste")):
        if chave in n:
            return c
    return "contrato" if g.get("report") else "codigo"


def pacote_falhas(gates: dict, classe: str | None = None, hipotese: str | None = None, ja_tentado: list[str] | None = None) -> dict[str, Any]:
    """Os gates que falharam como a lista de falhas da aresta gates → Fixer: o primeiro arquivo:linha da saída, a primeira
    linha de erro como mensagem, as últimas TRECHO_LINHAS linhas como trecho, e os trechos encolhem até caber no teto."""
    falhas = []
    for nome, g in (gates.get("gates") or {}).items():
        if not isinstance(g, dict) or g.get("ok"):
            continue
        saida = str(g.get("output") or g.get("parado") or "")
        linhas = [l for l in saida.splitlines() if l.strip()]
        local = next((m for l in linhas if (m := _LOCAL.search(l)) and "node_modules" not in l and "site-packages" not in l), None)
        msg = next((l.strip() for l in linhas if _ERRO.search(l)), linhas[-1].strip() if linhas else f"saiu com {g.get('exitCode')}")
        falhas.append({"classe": _classe_do_gate(nome, g, classe), "gate": nome, "arquivo": local.group(1) if local else None,
                       "linha": int(local.group(2)) if local else None, "trecho": "\n".join(linhas[-TRECHO_LINHAS:]),
                       "mensagem": _corta(msg, 200), "hipotese": _corta(hipotese, 300) if hipotese else None,
                       "ja_tentado": [_corta(x, 120) for x in (ja_tentado or [])][-5:]})
    pacote = {"falhas": falhas}
    corte = TRECHO_LINHAS
    while tamanho(pacote) > TETO["gates→fixer"] and corte > 0:
        corte = corte // 2 if corte > 1 else 0
        for f in falhas:
            f["trecho"] = "\n".join(f["trecho"].splitlines()[-corte:]) if corte else ""
    while tamanho(pacote) > TETO["gates→fixer"] and len(falhas) > 1:
        falhas.pop()
    return pacote


def espera_voce(texto: str | None, opcoes: list[str] | None = None, pedido: dict | None = None) -> dict[str, Any]:
    """A pergunta no teto (PALAVRAS_MAX palavras e TETO de caracteres), com as opções fechadas quando o texto as lista
    ("a) …", "1. …", "- …") e, quando é a esteira pedindo um recurso, o pedido tipado ({"tipo", "para", "detalhe"}). cortada
    diz que o texto original passava do teto."""
    linhas = (texto or "").strip().splitlines()
    achadas = [m.group(1) for l in linhas[1:] if (m := re.match(r"^\s*(?:[a-d][).]|\d+[.)]|[-*])\s+(.*\S)", l))]
    corpo = " ".join(l.strip() for l in linhas if not re.match(r"^\s*(?:[a-d][).]|\d+[.)]|[-*])\s+", l) or l is linhas[0])
    ops = [_corta(o, 80) for o in (opcoes or achadas)][:4]
    ws = corpo.split()
    pergunta = " ".join(ws[:PALAVRAS_MAX]) + ("…" if len(ws) > PALAVRAS_MAX else "")
    pac = {"pergunta": pergunta, "opcoes": ops,
           "pedido": {"tipo": pedido.get("tipo"), "para": pedido.get("para"), "detalhe": _corta(str(pedido.get("detalhe") or ""), 200) or None}
           if isinstance(pedido, dict) and pedido.get("tipo") in RECURSOS else None}
    while tamanho(pac) > TETO["espera_voce"] and len(pac["pergunta"]) > 20:
        pac["pergunta"] = pac["pergunta"][: int(len(pac["pergunta"]) * 0.9)].rstrip() + "…"
    return {**pac, "cortada": len(ws) > PALAVRAS_MAX or pac["pergunta"] != pergunta}


def medir(aresta: str, texto: str, pacote: dict) -> dict[str, Any]:
    """A medida em sombra de uma passagem: os caracteres do texto de hoje, os do pacote e os erros do pacote."""
    erros = validar(aresta, pacote)
    return {"versao": VERSAO, "aresta": aresta, "chars_texto": len(texto or ""), "chars_pacote": tamanho(pacote),
            "fora_do_esquema": bool(erros), "erros": erros[:5]}
