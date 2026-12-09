"""A auditoria da prova (esteira nova criterio_auditado): depois do Revisor aprovar, outro agente confere se o código que
prova o critério mede de verdade o que o critério pede.

O caso é o job 421 do DW3 (item 62): a evidência dizia "alcancado", mas a jogada local saía de um hook ligado só pela
prova (uma variável de ambiente forçava a escolha) e o "resultado igual" comparava o servidor com ele mesmo. Gates e
Revisor passaram; só a leitura humana pegou. O Auditor recebe o critério do item, o diff e a mídia, e responde a um
checklist fixo e genérico (prompts/auditoria.md), mais as perguntas do item ("auditoria" no backlog). Cada "não" com o
trecho vira bloqueante e volta ao Fixer; sem rodada de correção sobrando, o bloqueante tira a aprovação automática.
Roda com o agente do Revisor (outra CLI ou outro modelo que o Coder), numa sessão nova, uma vez por rodada de revisão.
"""

from __future__ import annotations

from . import db, esteira_nova, graph, grafo_criterio, regua


def auditar(job: dict, ticket: dict) -> dict | None:
    """O item a auditar, quando a esteira nova criterio_auditado está ligada e o item tem critério; senão None."""
    if not esteira_nova.ligada(ticket, "criterio_auditado") or ticket.get("resolver_conflito"):
        return None
    item = regua.item_do_job(ticket)
    return item if item and str(item.get("criterio") or "").strip() else None


def perguntas(item: dict, testes: str = "") -> str:
    """As perguntas do item depois do checklist, numeradas a partir do 6; com a tabela dos testes do critério do plano
    (esteira nova criterio_no_plano), mais uma: a fonte de cada teste é a declarada."""
    qs = list(item.get("auditoria") or [])
    if testes:
        qs.append("O plano fixou, antes do código, o teste e a fonte da medida de cada frase do critério (tabela abaixo). Cada "
                  "teste existe no diff e mede da fonte declarada? Fonte trocada, ou teste que falta, é \"não\".\n"
                  "   | # | frase | teste | fonte da medida | confere |\n" + "\n".join(f"   {l}" for l in testes.splitlines()))
    return "".join(f"{n}. {q}\n" for n, q in enumerate(qs, start=6))


def auditoria(state: graph.State) -> graph.State:
    job = graph.job_of(state)
    ticket = graph._ticket(job)
    item = auditar(job, ticket)
    n = max(0, state.get("critiques", 1) - 1)
    key = f"auditoria-{n}" if n else "auditoria"
    who = graph.reviewer_for(job)
    if item is None or who is None:
        return {}
    prompt = graph.prompt("auditoria", title=job["title"], issue=f"Critério de pronto: {item['criterio']}",
                          perguntas=perguntas(item, grafo_criterio.para_auditoria(job["id"])
                                              if esteira_nova.ligada(ticket, "criterio_no_plano") else ""))
    try:
        r = graph.dispatch(job, key, "critique", {"reviewer": {k: who[k] for k in ("agent", "model", "conta") if who.get(k)},
                                                 "diff_max": graph.CRITIQUE_DIFF_MAX, "passadas": 1, "criterio": item["criterio"],
                                                 **({"escopo": item["escopo"]} if item.get("escopo") else {}), "prompt": prompt})
    except graph.StepFailed as e:
        # Sem a auditoria, o item não entra sozinho: a prova não foi conferida.
        db.event(job["id"], "error", f"A auditoria da prova não rodou ({e}): sem aprovação automática.", key)
        out = {"error": str(e)[-500:], "agent": who["agent"]}
        db.merge_result(job["id"], {"auditoria": out})
        return {"critique": {**(state.get("critique") or {}), "auditoria": out}}
    achados = [{**f, "auditoria": True} for f in graph.normalizar_achados(r.get("achados") or [])]
    bloqueantes = [f for f in achados if f.get("gravidade") == "bloqueante"]
    out = {"agent": who["agent"], "model": r.get("modelo") or who.get("model"), "verdict": r.get("veredito"),
           "summary": r.get("resumo"), "findings": achados, "round": n,
           **{k: r[k] for k in ("criterio_provado", "visual") if r.get(k) is not None}}
    db.merge_result(job["id"], {"auditoria": out})
    if bloqueantes:
        db.event(job["id"], "error", f"Auditoria da prova ({who['agent']}): {len(bloqueantes)} bloqueante(s). " + "; ".join(
            f"{f.get('arquivo') or '?'}:{f.get('linha') or 0}: {str(f.get('texto'))[:200]}" for f in bloqueantes[:5]), key)
    else:
        db.event(job["id"], "info", f"Auditoria da prova ({who['agent']}): {r.get('veredito') or '?'}"
                 + (f". {r['resumo']}" if r.get("resumo") else ""), key)
    # Os achados entram na revisão da rodada: o Fixer os recebe (critique_text) e a revisão humana os vê.
    c = state.get("critique") or {}
    return {"critique": {**c, "findings": [*(c.get("findings") or []), *bloqueantes], "auditoria": out,
                         **({"verdict": "mudar"} if bloqueantes else {})}}


def after_auditoria(state: graph.State) -> str:
    job = graph.job_of(state)
    auditados = [f for f in graph.blocking_findings(state) if f.get("auditoria")]
    from . import grafo_dividir
    if auditados and state.get("fixes", 0) < job["max_fixes"]:
        if grafo_dividir.desviar(state, "fix") == "dividir":
            return "dividir"
        db.event(job["id"], "info", "Os bloqueantes da auditoria da prova voltam para o Fixer (conta como uma rodada de correção).")
        return "fix"
    if auditados and grafo_dividir.desviar(state, "score", sem_rodada=True) == "dividir":
        return "dividir"
    return "score"
