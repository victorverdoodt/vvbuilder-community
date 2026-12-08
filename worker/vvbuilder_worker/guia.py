"""O guia de revisão do diff: um passeio pela mudança em paradas, para a pessoa que aprova o PR.

Depois do Revisor que aprova (passo_agente.step_critique), uma sessão curta, só de leitura, lê o diff e devolve de 1 a 8
paradas na ordem de leitura (o contrato ou o dado primeiro, depois o que o implementa, depois quem chama e a tela). Cada
parada tem título, resumo de antes e depois, os trechos do diff que valem a leitura e, no máximo, um sinal de "olhe com
atenção" para uma decisão que só uma pessoa toma (troca, contrato, produto, risco, acessibilidade). O mecânico
(renomeação, snapshot, lockfile) vai junto no fim. Não caça defeito: o Revisor já fez isso.

O worker confere o que o modelo devolve (normalizar): o trecho fora de um hunk do diff sai, o arquivo mudado que nenhuma
parada cita entra numa parada final, e o código de cada trecho vem do arquivo, para o painel e o PR mostrarem sem abrir o
repositório. O guia nunca derruba a revisão: sem resposta, o job segue sem ele.

A ideia e o desenho das paradas vêm dos review guides do t3code (MIT, T3 Tools Inc.); o texto do pedido foi reescrito.
"""

from __future__ import annotations

import os
import re

PARADAS_MAX = 8
TRECHO_MAX_LINHAS = 30
TIPOS = ("troca", "contrato", "produto", "risco", "acessibilidade")

ESQUEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["paradas"],
    "properties": {"paradas": {"type": "array", "items": {
        "type": "object",
        "additionalProperties": False,
        "required": ["titulo", "resumo", "atencao", "trechos", "arquivos"],
        "properties": {
            "titulo": {"type": "string"},
            "resumo": {"type": "string"},
            "atencao": {"type": ["object", "null"], "additionalProperties": False, "required": ["tipo", "nota"],
                        "properties": {"tipo": {"type": "string", "enum": list(TIPOS)}, "nota": {"type": "string"}}},
            "trechos": {"type": "array", "items": {
                "type": "object", "additionalProperties": False, "required": ["arquivo", "inicio", "fim", "legenda"],
                "properties": {"arquivo": {"type": "string"}, "inicio": {"type": "integer"}, "fim": {"type": "integer"},
                               "legenda": {"type": "string"}}}},
            "arquivos": {"type": "array", "items": {
                "type": "object", "additionalProperties": False, "required": ["arquivo", "nota"],
                "properties": {"arquivo": {"type": "string"}, "nota": {"type": "string"}}}},
        },
    }}},
}


def prompt(titulo: str, base: str) -> str:
    return f"""Você prepara um guia de leitura desta mudança para a pessoa que vai decidir se ela entra. A mudança é o
`git diff --cached {base}` desta pasta, para a issue "{titulo}".

O Revisor já leu cada linha e apontou os defeitos. Não procure defeito nem comente nome ou lugar de código. A pessoa quer
entender a intenção e o desenho: o que muda, como as partes se ligam e as poucas decisões que só ela pode tomar.

Investigue antes de responder, só lendo (NÃO altere nenhum arquivo): comece por `git diff --cached --stat {base}`, leia
no diff o que carrega o desenho (contrato, dado, serviço, rota, migração, dependência) e passe rápido por testes,
gerados e lockfiles. Você precisa pôr cada arquivo mudado em alguma parada, não ler cada linha.

Responda com um objeto JSON com a chave "paradas", o passeio em ordem:
- de 1 a {PARADAS_MAX} paradas (2 a 6 é o normal); cada uma se apoia nas anteriores: o contrato ou o dado primeiro,
  depois o que o implementa, depois quem chama e a tela. O teste que prova o comportamento principal fica junto do código
  que ele prova. As últimas paradas podem juntar o mecânico (a mesma troca repetida em vários arquivos, snapshots,
  lockfiles, documentação), dizendo no resumo o que você conferiu;
- "titulo": o que a parada faz ("O limite passa a vir do provedor"), não um nome de arquivo;
- "resumo": duas a quatro frases, antes e depois e por que importa para as próximas paradas. Não narre o código linha a linha;
- "atencao": null, ou {{"tipo", "nota"}} com a única coisa que a pessoa deve julgar nesta parada. É o único sinal de onde ir
  devagar: use só onde há mesmo uma decisão. "tipo" é troca (um custo aceito por um ganho), contrato (uma promessa de
  compatibilidade ou de API), produto (uma decisão de produto ou de escopo), risco (um risco aceito) ou acessibilidade.
  Quase toda parada tem null. Não é defeito, nem teste faltando, nem nome;
- "trechos": o código que vale mostrar, {{"arquivo", "inicio", "fim", "legenda"}}, com linhas do arquivo como está agora
  (o lado + do diff), de 3 a {TRECHO_MAX_LINHAS} linhas, inteiras dentro de um mesmo hunk do diff; de 1 a 3 por parada;
- "arquivos": os outros arquivos mudados que a parada cobre, {{"arquivo", "nota"}}, com uma linha sobre o que mudou ali.

Todo arquivo mudado aparece num trecho ou em "arquivos" de exatamente uma parada. Termine com o objeto JSON, sem nada depois.
"""


_ARQUIVO = re.compile(r"^\+\+\+ b/(.+)$")
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
_SAIU = re.compile(r"^--- a/(.+)$")


def hunks(diff: str) -> dict[str, list[tuple[int, int]]]:
    """Arquivo -> intervalos (início, fim) do lado novo de cada hunk. O arquivo apagado entra sem intervalo."""
    out: dict[str, list[tuple[int, int]]] = {}
    atual, saiu = None, None
    for linha in diff.splitlines():
        if m := _SAIU.match(linha):
            saiu = m.group(1)
        elif linha.startswith("+++ "):
            m = _ARQUIVO.match(linha)
            atual = m.group(1) if m else None
            if atual is None and saiu:
                out.setdefault(saiu, [])
            elif atual:
                out.setdefault(atual, [])
        elif atual and (m := _HUNK.match(linha)):
            inicio, n = int(m.group(1)), int(m.group(2) if m.group(2) is not None else 1)
            if n:
                out[atual].append((inicio, inicio + n - 1))
    return out


def _texto(s: object, n: int) -> str:
    return " ".join(str(s or "").split())[:n]


def _codigo(repo: str, arquivo: str, inicio: int, fim: int) -> str | None:
    caminho = os.path.realpath(os.path.join(repo, arquivo))
    if not caminho.startswith(os.path.realpath(repo) + os.sep) or not os.path.isfile(caminho):
        return None
    try:
        with open(caminho, encoding="utf-8", errors="replace") as f:
            linhas = f.read().splitlines()
    except OSError:
        return None
    return "\n".join(linhas[inicio - 1:fim])[:4000]


def normalizar(bruto: dict | None, diff: str, repo: str) -> dict | None:
    """O guia conferido contra o diff: trecho dentro de um hunk e com o código, todo arquivo mudado coberto uma vez."""
    paradas = (bruto or {}).get("paradas") if isinstance(bruto, dict) else None
    if not isinstance(paradas, list) or not paradas:
        return None
    mapa = hunks(diff)
    cobertos: set[str] = set()
    out = []
    for p in paradas[:PARADAS_MAX]:
        if not isinstance(p, dict) or not _texto(p.get("titulo"), 1):
            continue
        trechos = []
        for t in p.get("trechos") or []:
            if not isinstance(t, dict) or t.get("arquivo") not in mapa or len(trechos) >= 3:
                continue
            ini, fim = t.get("inicio"), t.get("fim")
            if not isinstance(ini, int) or not isinstance(fim, int) or fim < ini:
                continue
            fim = min(fim, ini + TRECHO_MAX_LINHAS - 1)
            if not any(a <= ini and fim <= b for a, b in mapa[t["arquivo"]]):
                continue
            if (codigo := _codigo(repo, t["arquivo"], ini, fim)) is None:
                continue
            trechos.append({"arquivo": t["arquivo"], "inicio": ini, "fim": fim, "legenda": _texto(t.get("legenda"), 160), "codigo": codigo})
            cobertos.add(t["arquivo"])
        arquivos = []
        for a in p.get("arquivos") or []:
            if isinstance(a, dict) and a.get("arquivo") in mapa and a["arquivo"] not in cobertos:
                arquivos.append({"arquivo": a["arquivo"], "nota": _texto(a.get("nota"), 200)})
                cobertos.add(a["arquivo"])
        at = p.get("atencao")
        atencao = ({"tipo": at["tipo"], "nota": _texto(at.get("nota"), 400)}
                   if isinstance(at, dict) and at.get("tipo") in TIPOS and _texto(at.get("nota"), 1) else None)
        out.append({"titulo": _texto(p["titulo"], 160), "resumo": _texto(p.get("resumo"), 900), "atencao": atencao,
                    "trechos": trechos, "arquivos": arquivos})
    if not out:
        return None
    if faltam := [a for a in mapa if a not in cobertos]:
        out.append({"titulo": "O resto da mudança", "resumo": "Arquivos mudados que o guia não citou.", "atencao": None,
                    "trechos": [], "arquivos": [{"arquivo": a, "nota": ""} for a in faltam[:200]]})
    return {"paradas": out, "arquivos": len(mapa), "faltaram": len(faltam)}
