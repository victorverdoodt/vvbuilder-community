"""Os nós do Planner e do Coder: o plano, as perguntas, o nada a fazer, a confirmação, o código e as continuações."""

from __future__ import annotations

import math
import re
from typing import Any

from . import cotas, db, esteira, esteira_nova, graph, protocolo, roteador, tickets


# Sem o passo de plano (regra plan_step = "nunca"), o Coder recebe isto no lugar do plano.
SEM_PLANO = ("(Sem plano separado nesta esteira: leia o código que a issue toca, decida a mudança e implemente. O contrato "
             "no VVPost e os testes seguem as mesmas regras.)")


def plan_step(job: dict) -> str:
    """"sempre" ou "nunca": o do benchmark (a rodada compara com e sem), senão o das regras do repositório e do painel."""
    ticket = (db.one("SELECT ticket FROM jobs WHERE id = %s", job["id"]) or {}).get("ticket") or {}
    if ticket.get("continuacao") or ticket.get("resolver_conflito"):
        return "nunca"  # continuação no PR (conversa.py) ou conflito no PR do item: o código já está na branch
    choice = ticket.get("plano") if ticket.get("kind") == "benchmark" else None
    return str(choice or esteira.regras(job["repo"]).get("plan_step") or "sempre")


# Quantas perguntas o Planner pode fazer num job; depois disso ele decide e diz a escolha no plano.
MAX_PERGUNTAS = 2
_DECISAO = re.compile(r"^\s*[*_`]*(Decisão|Decisao|Nada a fazer)[*_`]*\s*:[*_`]*\s*(.+?)[*_`]*\s*$", re.IGNORECASE)


def parada_do_plano(plan_text: str) -> tuple[str, str] | None:
    """A última linha do plano diz que o Planner parou: ("decisao", pergunta) ou ("nada", motivo). Só vale como última
    linha não vazia, para um "Decisão:" no meio do plano (uma decisão técnica tomada) não parar o job."""
    linhas = [l for l in (plan_text or "").strip().splitlines() if l.strip()]
    if not linhas:
        return None
    m = graph._DECISAO.match(linhas[-1])
    if not m:
        return None
    return ("nada" if m.group(1).lower().startswith("nada") else "decisao", m.group(2).strip()[:1000])


def respostas_text(answers: list) -> str:
    """As perguntas que o Planner já fez neste job e as respostas, para a próxima rodada do plano."""
    if not answers:
        return ""
    linhas = ["", "Perguntas que o Planner já fez neste job e as respostas:"]
    for a in answers:
        linhas += [f"- Pergunta: {a.get('question')}", f"  Resposta ({a.get('by') or '?'}): {a.get('answer')}"]
    if len(answers) >= graph.MAX_PERGUNTAS:
        linhas.append("Não pergunte de novo: decida com o que já foi respondido e diga a escolha no plano.")
    return "\n".join(linhas)


def pode_parar(job: dict) -> bool:
    """Benchmark não tem quem responda: o Planner segue com o plano. Planejamento de projeto também (o plano é o PR que a
    pessoa aprova)."""
    ticket = (db.one("SELECT ticket FROM jobs WHERE id = %s", job["id"]) or {}).get("ticket") or {}
    return ticket.get("kind") != "benchmark" and not (ticket.get("kind") == "projeto" and ticket.get("fase") == "planejamento")


def _relatado_por_pessoa(job: dict) -> bool:
    """O job veio de uma issue ou ticket que uma pessoa abriu (GitHub, Jira, Linear, GitLab), não de projeto, benchmark
    ou pedido do painel."""
    from . import trackers
    ticket = graph._ticket(job)
    return ticket.get("kind") == "github_issues" or ticket.get("kind") in trackers.SOURCE_KINDS


def _ja_retomado(job: dict) -> bool:
    """Job aberto por `conversa.retomar` depois de um "nada a fazer": o comentário da pessoa já é a resposta."""
    return "terminou como nothing_to_do. Depois, @" in (job.get("issue") or "")


def herdou_codigo(job_id: int) -> bool:
    """O job partiu do checkpoint de uma tentativa anterior do item (projetos.herdar_checkpoint) com código nela. O que o
    Planner vê pronto na cópia veio dessa tentativa e ainda não entrou na main."""
    try:
        r = db.one("SELECT length(patch) AS n FROM job_checkpoints WHERE job_id = %s AND task_key LIKE 'herdado:%%'", job_id)
    except Exception:
        return False
    return bool((r or {}).get("n"))


HERDADO_NOTA = ("O que parece pronto na cópia veio da tentativa anterior deste item, que reprovou nos gates e não entrou "
                "na main. Não reescreva: confira com os gates o que ela deixou e corrija o que falhar.")


def plan(state: graph.State) -> graph.State:
    job = graph.job_of(state)
    if graph.plan_step(job) == "nunca":
        db.event(job["id"], "info", "Sem o passo de plano (regra plan_step = nunca): o Coder lê o código e implementa direto.", "plan")
        db.merge_result(job["id"], {"plan": ""})
        graph.confirmar(job, "")
        return {"plan": graph.SEM_PLANO, "fixes": 0, "gate_history": []}
    answers = state.get("answers") or []
    key = f"plan-{len(answers)}" if answers else "plan"
    from . import grafo_criterio
    crit = grafo_criterio.item(job, graph._ticket(job))
    pedido = grafo_criterio.pedido(crit) if crit else ""
    fluxo = mapear_fluxo(job)
    secao = f"\n\n## Mapa do fluxo validado (passo fluxo)\n\n{fluxo}\n" if fluxo else ""
    r = graph.dispatch(job, key, "plan", {"prompt": graph.prompt("plan", title=job["title"], issue=job["issue"] + graph.respostas_text(answers)) + pedido
                                          + (f"\n\nO Mapeador já mapeou e validou o fluxo do item numa cópia; planeje sobre ele:{secao}" if fluxo else "")})
    text = r.get("plan", "")
    db.merge_result(job["id"], {"plan": text})
    parada = graph.parada_do_plano(text) if graph.pode_parar(job) else None
    if parada and parada[0] == "decisao" and len(answers) < graph.MAX_PERGUNTAS:
        return {"plan": text, "question": parada[1], "nothing": "", "fixes": 0, "gate_history": []}
    if parada and parada[0] == "nada" and not answers and _relatado_por_pessoa(job) and not _ja_retomado(job):
        # Quem abriu a issue viu o defeito: antes de fechar sem PR, ele confirma (pela pergunta, uma vez só). Em 09/11 um
        # job fechou uma issue lendo só o estilo do componente; o contêiner que o monta anulava a margem e o defeito
        # existia. Na retomada pelo comentário a pessoa já respondeu: não pergunta de novo.
        return {"plan": text, "nothing": "", "fixes": 0, "gate_history": [],
                "question": f"Não achei o que mudar: {parada[1].rstrip('. ')}. Se o problema continua, diga onde aparece "
                            "(tela, aparelho, versão do app ou um print). Se não, responda \"pode fechar\"."}
    if parada and parada[0] == "nada" and herdou_codigo(job["id"]):
        # Vídeo, 10/11: o 660 herdou o código do 648 (reprovado nos gates por um servidor que o teste não derrubava), o
        # Planner leu "já implementado" na cópia e o job fechou sem PR, parando o projeto com o código fora da main.
        db.event(job["id"], "info", f"O Planner viu o item pronto, mas o código é da tentativa anterior e não entrou na main: sigo para o código e os gates. ({parada[1]})", "plan")
        text = f"{text.rstrip()}\n\n{HERDADO_NOTA}"
        parada = None
    if parada and parada[0] == "nada":
        return {"plan": text, "nothing": parada[1], "question": "", "fixes": 0, "gate_history": []}
    text = graph.descobrir(job, text)
    if fluxo:
        # O mapa vai no plano, e o plano vai no prompt do Coder e do Fixer: cada correção parte do caminho medido.
        text = f"{text.rstrip()}{secao}"
    if crit:
        text = grafo_criterio.no_plano(job, text, job["issue"])
    from . import grafo_plano_revisao
    grafo_plano_revisao.sombra(job, text)  # esteira nova plano_revisado: só registra, o plano segue igual
    graph.confirmar(job, graph.confirmacao_do_plano(text))
    return {"plan": text, "question": "", "nothing": "", "fixes": 0, "gate_history": []}


def mapear_fluxo(job: dict) -> str:
    """Esteira nova mapa_fluxo: em todo item de projeto, antes do plano, o passo fluxo mapeia o fluxo inteiro do critério
    (estados, sinais, endereços e o que cada lado entrega) e o valida de ponta a ponta numa cópia até o critério passar.
    O mapa vai no prompt do Planner e no fim do plano (e, com ele, no do Coder e no do Fixer). A pergunta do Planner
    (plan-1) reaproveita o mapa já feito. Falhou o passo, o plano segue sem o mapa. DW3, 05/11: o item 28 levou ~22 h e
    21 rodadas indo de etapa em etapa, quase tudo por falta de medição antes do fix."""
    row = db.one("SELECT ticket, result FROM jobs WHERE id = %s", job["id"]) or {}
    ticket = row.get("ticket") or {}
    if ticket.get("kind") != "projeto" or ticket.get("resolver_conflito") or not esteira_nova.ligada(ticket, "mapa_fluxo"):
        return ""
    if feito := str((row.get("result") or {}).get("fluxo") or "").strip():
        return feito
    try:
        r = graph.dispatch(job, "fluxo", "plan", {"prompt": graph.prompt("fluxo", title=job["title"], issue=job["issue"])})
    except graph.StepFailed as e:
        db.event(job["id"], "error", f"O passo fluxo não rodou ({e}); o Planner segue sem o mapa.", "fluxo")
        return ""
    mapa = str(r.get("plan") or "").strip()[:12000]
    if not mapa:
        return ""
    validado = mapa.splitlines()[0].strip() if mapa else ""
    db.event(job["id"], "info", f"Mapa do fluxo antes do plano (esteira nova mapa_fluxo): {validado[:120]}", "fluxo")
    db.merge_result(job["id"], {"fluxo": mapa})
    return mapa


def descobrir(job: dict, plano: str) -> str:
    """Esteira nova descobrir: no item marcado (descobrir ou marco no backlog), o passo discover confere as suposições do
    plano nas fontes do repositório (oráculo, guia, decompilado, um spike que não fica) antes do Coder, e as descobertas
    entram no fim do plano. No DW3, 23 mensagens do dono eram orientação técnica ("consulte o oráculo", "o overlay está
    no Ghidra"). Falhou o passo, o plano segue sem as descobertas."""
    ticket = (db.one("SELECT ticket FROM jobs WHERE id = %s", job["id"]) or {}).get("ticket") or {}
    if not ticket.get("descobrir") or not esteira_nova.ligada(ticket, "descobrir"):
        return plano
    try:
        r = graph.dispatch(job, "discover", "plan", {"prompt": graph.prompt("discover", title=job["title"], issue=job["issue"],
                                                                plano=str(plano or "")[-8000:])})
    except graph.StepFailed as e:
        db.event(job["id"], "error", f"O passo discover não rodou ({e}); o Coder segue com o plano sem as descobertas.", "discover")
        return plano
    achados = str(r.get("plan") or "").strip()
    if not achados:
        return plano
    db.event(job["id"], "info", "Descobertas antes do código (esteira nova descobrir) no fim do plano.", "discover")
    text = f"{plano.rstrip()}\n\n## Descobertas (passo discover)\n\n{achados[:8000]}\n"
    db.merge_result(job["id"], {"plan": text, "descobertas": achados[:8000]})
    return text


_CONFIRMACAO = re.compile(r"^\s*[*_`]*Confirma[çc][ãa]o[*_`]*\s*:[*_`]*\s*(.+?)[*_`]*\s*$", re.IGNORECASE)


def confirmacao_do_plano(plan_text: str) -> str:
    """A linha "Confirmação:" do plano: o que vai mudar, numa frase para quem pediu."""
    for linha in (plan_text or "").splitlines():
        m = graph._CONFIRMACAO.match(linha)
        if m:
            return m.group(1).strip()[:300]
    return ""


def confirmar(job: dict, frase: str) -> None:
    """Uma vez por job, antes do código: diz no ticket o que vai mudar (a frase do Planner; sem ela, o título) e o link."""
    if (db.one("SELECT result->'confirmado' AS c FROM jobs WHERE id = %s", job["id"]) or {}).get("c"):
        return
    db.merge_result(job["id"], {"confirmado": True})
    ticket = (db.one("SELECT ticket FROM jobs WHERE id = %s", job["id"]) or {}).get("ticket") or {}
    if ticket.get("continuacao"):
        texto = f"Vou atualizar este PR com o pedido de @{ticket['continuacao'].get('autor') or '?'}."
    else:
        texto = f"Vou fazer: {(frase or job['title']).rstrip('. ')}."
    tickets.notify(job["id"], f"{texto} Acompanhe em {tickets.link(job['id'])}")


def after_plan(state: graph.State) -> str:
    if state.get("nothing"):
        return "nothing"
    return "question" if state.get("question") else "code"


def question(state: graph.State) -> graph.State:
    """O Planner precisa de uma decisão que muda o rumo: o job espera a resposta sem gastar o Coder. A pergunta vai para
    o ticket de origem (uma só) e para o painel; a resposta volta para o Planner."""
    job = graph.job_of(state)
    q = state.get("question") or ""
    # O pacote espera_voce (protocolo.py): a pergunta no teto de 100 palavras e as opções fechadas, ao lado do texto inteiro.
    db.merge_result(job["id"], {"question": {"text": q, "asked": len(state.get("answers") or []) + 1, "pacote": protocolo.espera_voce(q)}})
    db.set_job(job["id"], status="awaiting_answer", current_step="plan")
    db.event(job["id"], "step", f"plan: aguardando resposta à pergunta do Planner: {q}", "plan")
    tickets.notify(job["id"], f"Antes de mexer no código, preciso de uma decisão: {q}")
    reply = graph.interrupt({"question": q})
    answer = str((reply or {}).get("answer") or "").strip()
    by = (reply or {}).get("by") or "painel"
    db.event(job["id"], "info", f"Resposta de {by}: {answer}", "plan")
    db.merge_result(job["id"], {"question": None})
    return {"answers": [*(state.get("answers") or []), {"question": q, "answer": answer, "by": by}], "question": ""}


def nothing(state: graph.State) -> graph.State:
    """O Planner concluiu que não há o que mudar (não reproduz, já está feito, é configuração): o job fecha sem PR."""
    motivo = state.get("nothing") or ""
    db.set_job(state["job_id"], status="nothing_to_do", current_step=None)
    db.merge_result(state["job_id"], {"nothing": motivo})
    db.event(state["job_id"], "info", f"Nada a fazer, segundo o Planner: {motivo}", "plan")
    tickets.notify(state["job_id"], f"Não abri PR: {motivo}")
    return {}


# O teto de turnos do Coder pela estimativa do plano: uma folga de TURNOS_FOLGA sobre ela, entre TURNOS_MIN e
# TURNOS_MAX_X vezes o teto das regras (agent_max_turns). O que passar continua a sessão (worker agents.CONTINUACOES).
TURNOS_FOLGA = 1.5
TURNOS_MIN = 15
TURNOS_MAX_X = 2
_TURNOS = re.compile(r"^\s*[*_`]*Turnos[*_`]*\s*[:=]\s*[*_`]*\s*(\d{1,4})\b", re.IGNORECASE | re.MULTILINE)


def turnos_do_plano(plano: str | None) -> int | None:
    """A estimativa `Turnos: N` do Planner (a última, se houver mais de uma), ou None."""
    achados = graph._TURNOS.findall(plano or "")
    n = int(achados[-1]) if achados else 0
    return n if 1 <= n <= 1000 else None


def teto_por_estimativa(estimativa: int, padrao: int) -> int:
    return max(graph.TURNOS_MIN, min(graph.TURNOS_MAX_X * padrao, math.ceil(estimativa * graph.TURNOS_FOLGA)))


def code(state: graph.State) -> graph.State:
    job = graph.job_of(state)
    from . import grafo_puro
    if grafo_puro.eh_puro(job):
        return grafo_puro.code(job)
    ticket_ = (db.one("SELECT ticket FROM jobs WHERE id = %s", job["id"]) or {}).get("ticket") or {}
    # A do Planner do job, que leu o código; sem ela, a do item no backlog do projeto.
    estimativa = graph.turnos_do_plano(state.get("plan")) or (ticket_.get("turnos") if isinstance(ticket_.get("turnos"), int) else None)
    nivel = None
    if job.get("agent") == roteador.AUTO:
        ticket = (db.one("SELECT ticket FROM jobs WHERE id = %s", job["id"]) or {}).get("ticket") or {}
        nivel = roteador.classificar(job, state.get("plan"), ticket)
    plano = graph.especificar(job, state.get("plan", ""))
    r = graph.dispatch(job, "code", "code", {"prompt": graph.prompt("code", title=job["title"], issue=job["issue"], plan=plano,
                                                         # O mapa do repositório só sem plano: o plano já diz onde mexer.
                                                         **({"mapa": ""} if state.get("plan") else {})),
                                       **({"turnos_estimados": estimativa} if estimativa else {})}, nivel=nivel)
    db.merge_result(job["id"], {"code": r})
    graph.continuacoes(job, "code", r)
    return {"code": r, "gate_files": graph.guarded(job, "code", r, []), "session": r.get("session") or "",
            **({"plan": plano} if plano != state.get("plan", "") else {}),
            "passagens": [r["passagem"]] if r.get("passagem") else [],
            "nivel": (r.get("rota") or {}).get("nivel") or (nivel or ("", ""))[0], "session_agent": (r.get("rota") or {}).get("agent") or "",
            "attempts": [{"round": 0, "who": "Coder", "summary": str(r.get("summary") or "")[-graph.ATTEMPT_MAX:]}]}


_NADA_A_ESPECIFICAR = re.compile(r"^\s*[*_`]*Nada a especificar[*_`]*\s*:", re.IGNORECASE | re.MULTILINE)


def especificar(job: dict, plano: str) -> str:
    """Esteira nova especificar: antes do Coder, o passo spec grava a especificação no workspace VVPost (a página de
    proposta, os requisitos, o contrato e os cenários ligados a eles, pelas ferramentas do MCP vvpost) e o resumo entra no
    fim do plano; o Coder implementa até os cenários passarem. Roda como passo de código (o que ele grava fica na pasta).
    "Nada a especificar" (só tela, texto ou refatoração) segue com o plano. Na auditoria de 09/12 o Planner não gravava
    nada e o Coder escrevia o contrato junto com o código: a documentação nunca vinha antes. Falhou o passo, o Coder
    segue com o plano."""
    row = db.one("SELECT ticket, result FROM jobs WHERE id = %s", job["id"]) or {}
    ticket = row.get("ticket") or {}
    from . import modo_doc
    # No modo só documentação o passo spec não roda: ele grava contrato e cenários, que não são documentos.
    if ticket.get("resolver_conflito") or modo_doc.ligado(ticket) or not esteira_nova.ligada(ticket, "especificar") \
            or not str(plano or "").strip():
        return plano
    if feito := str((row.get("result") or {}).get("spec") or "").strip():
        return f"{plano.rstrip()}\n\n## Especificação gravada no VVPost (passo spec)\n\n{feito}\n"
    try:
        r = graph.dispatch(job, "spec", "code", {"prompt": graph.prompt("spec", title=job["title"], issue=job["issue"],
                                                                         plano=str(plano)[-12000:])})
    except graph.StepFailed as e:
        db.event(job["id"], "error", f"O passo spec não rodou ({e}); o Coder segue com o plano, sem a especificação antes.", "spec")
        return plano
    resumo = str(r.get("summary") or "").strip()[-6000:]
    if not resumo or _NADA_A_ESPECIFICAR.search(resumo):
        db.event(job["id"], "info", f"Nada a especificar no VVPost: {resumo[:160] or 'o passo não deixou resumo'}.", "spec")
        return plano
    db.event(job["id"], "info", "Especificação no VVPost antes do código (esteira nova especificar): proposta, requisitos, "
             "contrato e cenários no fim do plano.", "spec")
    db.merge_result(job["id"], {"spec": resumo})
    return f"{plano.rstrip()}\n\n## Especificação gravada no VVPost (passo spec)\n\n{resumo}\n"


def notas_do_item(projeto: Any, item: Any) -> tuple[str, float] | None:
    """As últimas notas do caderno do item (artefato "caderno" de qualquer job dele, e dos pedaços dele quando foi dividido)
    e quando chegaram."""
    try:
        row = db.one("""SELECT a.content, extract(epoch FROM a.created_at)::float AS em FROM artifacts a JOIN jobs j ON j.id = a.job_id
                        WHERE a.kind = 'caderno' AND j.ticket->>'projeto' = %s
                          AND coalesce(j.ticket->>'caderno', j.ticket->>'item') = %s ORDER BY a.id DESC LIMIT 1""",
                     str(projeto), str(item))
    except Exception as e:  # as notas ajudam, mas não seguram o passo
        db.log("projetos", f"notas do item {item} do projeto #{projeto} não lidas: {e}", "warn")
        return None
    return (row["content"], float(row["em"])) if row and row.get("content") else None


def continuacoes(job: dict, key: str, r: dict) -> None:
    """O agente chegou no teto de turnos ou no tempo da execução e o worker continuou a sessão (agents.CONTINUACOES e
    CONTINUACOES_TEMPO), em vez de perder o passo."""
    if r.get("continuacoes"):
        db.event(job["id"], "info", f"{key}: o agente chegou no teto de turnos e continuou {r['continuacoes']} vez(es), com o que já tinha "
                 "mudado no repositório.", key)
    if r.get("continuacoes_tempo"):
        db.event(job["id"], "info", f"{key}: a execução do agente chegou no tempo máximo e continuou {r['continuacoes_tempo']} vez(es) "
                 "numa janela nova, com o que já tinha mudado no repositório.", key)
    if (troca := r.get("modelo_reserva")) and isinstance(troca, dict):
        db.event(job["id"], "warn", f"{key}: a cota de {troca.get('de')} acabou; o passo seguiu no modelo de reserva "
                 f"{troca.get('para')}, com o que já tinha mudado.", key)
        if c := cotas.do_erro(troca.get("motivo")):
            cotas.registrar(*c, job["id"])
    if r.get("tempo_esgotado"):
        db.event(job["id"], "warn", f"{key}: o agente chegou no tempo máximo do passo depois das continuações e foi parado; o "
                 "passo terminou com o que ele mudou até ali, e os gates dizem o que falta.", key)


def guarded(job: dict, step: str, r: dict, before: list) -> list:
    """Os arquivos dos gates que o agente mudou e o worker reverteu (steps.restore_gate_files), acumulados no job, e as
    cópias da entrada do usuário que o worker tirou do patch (entrada.guarda): as duas tiram a aprovação automática."""
    paths = r.get("gateFilesReverted") or []
    if paths:
        db.event(job["id"], "error", f"O agente mudou os gates em {step} e o worker reverteu: {', '.join(paths)}. "
                                     "A execução não é aprovada automaticamente.", step)
    copias = r.get("entradaRemovida") or []
    if copias:
        db.event(job["id"], "error", f"O agente copiou arquivo da entrada do usuário para o repositório em {step}, e o worker o "
                                     f"tirou do patch: {', '.join(copias)}. A execução não é aprovada automaticamente.", step)
    return sorted({*before, *paths, *(f"{p} (cópia da entrada)" for p in copias)})
