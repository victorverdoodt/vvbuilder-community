"""Os fins do grafo que não dependem de deploy: o corpo do PR (com o revisor e as capturas), o substituído por outro PR
e o recusado na revisão. O que vem depois da entrega (release, promoção, produção) é de uma extensão de entrega
(extensoes.implantacao)."""

from __future__ import annotations

from . import db, github, graph, guia_revisao, memory, tickets, trackers


def screenshots_md(full_name: str, shots: dict | None) -> str:
    """As capturas que o agente pediu, da branch de evidências do repositório (screenshots.py no worker)."""
    if not shots or not shots.get("files"):
        return ""
    parts = []
    for f in shots["files"]:
        url = f"{github.GITHUB_BROWSER_URL}/{full_name}/raw/{shots['commit']}/{f['path']}"
        where = f"`{f.get('caminho')}`" + (f", elemento `{f['elemento']}`" if f.get("elemento") else "") + f", {f.get('dispositivo') or 'desktop'}"
        parts.append(f"**{f.get('descricao') or f['nome']}** ({where})\n\n![{f['nome']}]({url})")
    return "\n\n**Evidências visuais**\n\n" + "\n\n".join(parts)


def critique_md(c: dict | None) -> str:
    if not c or c.get("skipped"):
        return ""
    if c.get("error"):
        return f"\n\n**Revisor independente**: não rodou ({c['error'][:200]})."
    who = c.get("agent") + (" na mesma CLI, em sessão nova" if c.get("same_agent") else "")
    items = "\n".join(f"- [{f.get('gravidade')}] `{f.get('arquivo') or '?'}{':' + str(f['linha']) if f.get('linha') else ''}` {f.get('texto')}"
                      for f in c.get("findings") or [])
    return f"\n\n**Revisor independente** ({who}): {c.get('verdict') or '?'}. {c.get('summary') or ''}" + (f"\n{items}" if items else "")


def pr_body(job: dict, state: graph.State, delivery: dict | None = None, full_name: str = "") -> str:
    rounds = "\n".join(f"- rodada {h['iteration']}: " + ", ".join(f"{k} {'ok' if v else 'falhou'}" for k, v in h["gates"].items()) for h in state.get("gate_history", []))
    why = "\n".join(f"- {w}" for w in state.get("score_breakdown", [])) or "- todos os gates passaram de primeira"
    ticket = (db.one("SELECT ticket FROM jobs WHERE id = %s", job["id"]) or {}).get("ticket") or {}
    closes = f"\n\nCloses {ticket['external_id']}" if ticket.get("kind") == "github_issues" else trackers.pr_note(ticket)
    return (f"Job #{job['id']} do VVBuilder ({github.PUBLIC_URL}/#job-{job['id']}), agente {job['agent']}.\n\n"
            f"**Score de confiança: {state.get('score')}**\n{why}\n\n**Gates por rodada de auto-correção**\n{rounds}"
            f"{graph.critique_md(state.get('critique'))}{guia_revisao.markdown((state.get('critique') or {}).get('guia'))}"
            f"{graph.screenshots_md(full_name, (delivery or {}).get('screenshots'))}\n\n"
            f"Aprovado por: {state.get('approval', {}).get('by') or 'automático'}{closes}")


def superseded(state: graph.State) -> graph.State:
    """Uma pessoa abriu um PR que fecha a mesma issue: o job para sem PR, com uma frase na issue apontando o dela."""
    outro = state.get("superseded") or {}
    num = outro.get("number")
    db.set_job(state["job_id"], status="cancelled", current_step=None)
    db.event(state["job_id"], "info", f"Resolvido pelo PR #{num} de {outro.get('author') or '?'}: o job para sem abrir outro PR.", "review")
    tickets.notify(state["job_id"], f"Parei o job #{state['job_id']}: o PR #{num} de @{outro.get('author') or '?'} já resolve esta issue.")
    return {}


def rejected(state: graph.State) -> graph.State:
    db.set_job(state["job_id"], status="rejected", current_step=None)
    job = graph.job_of(state)
    approval = state.get("approval") or {}
    memory.rejected(job["repo"], job["id"], job["title"], approval.get("note"), approval.get("by"))
    nota = (state.get("approval") or {}).get("note")
    tickets.notify(state["job_id"], f"A mudança foi recusada na revisão{': ' + nota if nota else ''}. Comente aqui para eu tentar de novo.")
    return {}
