"""O modo só documentação (JobInput.modo = "documentacao", no ticket como `modo`): o pedido é escrever documentos
(specs, diagramas, ADRs, C4, ER), não implementar. Na esteira de sempre o Planner planejava código, testes e contrato, e
os gates (os testes do projeto e o contrato contra o app) reprovavam um repositório sem app: o pedido de documentação
do protótipo do DashZappts (17/12) virou uma implementação.

Neste modo:
- o prompt de cada passo de agente leva o bloco ESCOPO (só documentos, nada de código, teste, contrato ou configuração);
- o passo spec (esteira nova especificar) não roda: ele grava contrato e cenários;
- os gates não rodam a suíte: conferem que o job mudou só documentos (o passo evidence do worker dá a lista dos arquivos
  mudados desde a base) e que mudou algum. Um arquivo fora disso reprova, e o Fixer o tira.
O resto (Revisor, aprovação e entrega) segue igual.
"""

from __future__ import annotations

import re

from . import db, graph

MODO = "documentacao"
MODOS = ("codigo", MODO)

# Documento: as pastas de documentação e as extensões de texto e de diagrama (o Mermaid em .mmd, PlantUML, draw.io) e as
# imagens que um documento usa. O nome que o --stat do git encurta (".../arquivo.md") mantém o fim, que é o que conta.
DOCUMENTO = re.compile(r"(^|/)(docs?|adr|NOTAS[^/]*|\.vvbuilder)(/|$)"
                       r"|\.(md|mdx|markdown|rst|txt|adoc|mmd|mermaid|puml|plantuml|drawio|dot|svg|png|jpe?g|webp|gif)$", re.I)

# Os passos de agente que recebem o escopo no prompt.
PASSOS = ("plan", "code", "fix", "critique", "analyze", "external")

ESCOPO = """## Escopo deste job: só documentação

A pessoa pediu documentação, não implementação. Escreva apenas documentos (Markdown, diagramas Mermaid em blocos ```mermaid
ou em .mmd, ADRs) nas pastas e com os nomes que o pedido diz. Não crie nem mude código, testes, contrato do VVPost (.obk),
configuração, dependências, scripts ou o vvbuilder.json, mesmo que o pedido descreva telas, APIs ou dados: descreva-os
nos documentos. O plano lista os documentos e as seções de cada um; "como provar" é conferir os documentos (as seções
pedidas presentes, os diagramas Mermaid válidos, as referências entre eles), não rodar testes. Os gates deste job
conferem só isso: qualquer arquivo fora da documentação reprova, e nenhum documento novo ou mudado também.
"""


def ligado(ticket: dict | None) -> bool:
    return isinstance(ticket, dict) and ticket.get("modo") == MODO


def com_escopo(ticket: dict, step: str, extra: dict) -> dict:
    """O bloco ESCOPO no fim do prompt do passo de agente, uma vez."""
    if not ligado(ticket) or step not in PASSOS or not isinstance(extra.get("prompt"), str) or ESCOPO in extra["prompt"]:
        return extra
    return {**extra, "prompt": f"{extra['prompt'].rstrip()}\n\n{ESCOPO}"}


def fora_da_documentacao(arquivos: list) -> list[str]:
    return [str(a) for a in arquivos if a and not DOCUMENTO.search(str(a).strip())]


def conferir(arquivos: list) -> dict:
    """O gate documentacao sobre a lista dos arquivos mudados desde a base."""
    mudados = [str(a).strip() for a in arquivos if str(a or "").strip()]
    if not mudados:
        return {"ok": False, "output": "O job não criou nem mudou nenhum documento. Escreva os documentos que o pedido lista."}
    fora = fora_da_documentacao(mudados)
    if fora:
        return {"ok": False, "output": "Este job é só documentação e mudou arquivos que não são documentos: "
                + ", ".join(fora[:30]) + (f" e mais {len(fora) - 30}" if len(fora) > 30 else "")
                + ". Desfaça essas mudanças (apague o que o job criou, volte o que ele mudou) e deixe só os documentos; "
                  "o que eles descreveriam em código vai descrito nos documentos."}
    return {"ok": True, "output": f"Só documentos mudados ({len(mudados)}): " + ", ".join(mudados[:30])}


def gates(state: graph.State) -> graph.State:
    """O nó dos gates no modo só documentação: o passo evidence do worker (sem agente) lista o que mudou desde a base, e o
    gate documentacao confere a lista. Sem a suíte, sem o contrato e sem o Revisor em paralelo."""
    job = graph.job_of(state)
    n = state.get("fixes", 0)
    key = f"gates-{n}"
    ev = graph.dispatch(job, key, "evidence")
    g = conferir(list((ev or {}).get("files") or []))
    r = {"ok": g["ok"], "gates": {"documentacao": g}, "modo": MODO}
    history = [*state.get("gate_history", []), {"iteration": n, "ok": r["ok"], "gates": {"documentacao": g["ok"]}}]
    db.merge_result(job["id"], {"gates": r, "gate_history": history})
    db.event(job["id"], "info" if g["ok"] else "error", f"Gates do modo só documentação: {g['output'][:400]}", key)
    return {"gates": r, "gate_history": history, "triagem_acao": ""}
