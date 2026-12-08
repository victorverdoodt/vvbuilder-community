"""A passagem literal (mecanismo "passagem_literal", desligado por padrão): quando o Fixer começa numa sessão nova, ele
recebe as mensagens e os comandos das execuções anteriores do item como foram, escolhidos dos mais novos para os mais
velhos até ORCAMENTO caracteres (uns 16 mil tokens). Não é um resumo escrito pelo agente: é o "portable handoff" do
t3code (MIT), que passa as trocas literais selecionadas por orçamento. O mesmo item já tem a passagem resumida (o
"## Passagem" do Coder e do Fixer, passagem.py) e a sessão retomada; este é um braço para medir contra eles: o
benchmark liga o mecanismo numa rodada e compara acerto, custo e tempo.

Vem dos eventos guardados (agent_runs.data.events) das últimas EXECUCOES do Coder e do Fixer do job: o texto do
agente, cada ferramenta com a entrada e a saída. O worker (passo_codigo) só põe no prompt quando o Fixer não continua a
sessão anterior.
"""

from __future__ import annotations

import json

from . import db

ORCAMENTO = 64000
EXECUCOES = 4
TEXTO_MAX = 4000
ENTRADA_MAX = 300
SAIDA_MAX = 1500


def _corte(v: object, n: int) -> str:
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False) if v is not None else ""
    s = s.strip()
    return s if len(s) <= n else s[:n] + f" … (+{len(s) - n} caracteres)"


def _itens(key: str, eventos: list) -> list[str]:
    """Os trechos de uma execução, do mais novo para o mais velho."""
    eventos = [e for e in eventos if isinstance(e, dict)]
    resultados = {e.get("id"): e for e in eventos if e.get("kind") == "tool_result"}
    out = []
    for e in reversed(eventos):
        if e.get("kind") == "text" and str(e.get("text") or "").strip():
            out.append(f"[{key}] agente: {_corte(e['text'], TEXTO_MAX)}")
        elif e.get("kind") == "tool_use":
            r = resultados.get(e.get("id")) or {}
            saida = _corte(r.get("output"), SAIDA_MAX) if r else ""
            out.append(f"[{key}] {e.get('name') or 'ferramenta'} {_corte(e.get('input'), ENTRADA_MAX)}"
                       + (f"\n    → {'erro: ' if r.get('error') else ''}{saida}" if saida else ""))
    return out


def montar(job_id: int) -> str:
    rows = db.q("""SELECT t.key, a.data->'events' AS events FROM agent_runs a JOIN tasks t ON t.id = a.task_id
                   WHERE a.job_id = %s AND t.step IN ('code', 'fix') ORDER BY a.id DESC LIMIT %s""", job_id, EXECUCOES)
    itens = [i for r in rows for i in _itens(r["key"], r.get("events") or [])]
    escolhidos, total = [], 0
    for i in itens:
        if total + len(i) + 1 > ORCAMENTO:
            break
        escolhidos.append(i)
        total += len(i) + 1
    if not escolhidos:
        return ""
    fora = len(itens) - len(escolhidos)
    return "\n".join(reversed(escolhidos)) + (
        f"\n(… {fora} trecho(s) mais antigo(s) ficaram de fora do orçamento: o que eles fizeram está no repositório, "
        "em git diff e git log.)" if fora else "")
