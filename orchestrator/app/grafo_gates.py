"""Os nós dos gates e do Fixer: a rodada dos gates (com o Revisor junto), a correção, o replanejamento e o pedido de mudança de uma pessoa."""

from __future__ import annotations

import re
from typing import Any

from . import ambiente, curvas, db, esteira_nova, estimadores, falhas, graph, memory, protocolo, regua, roteador, triagem


def gates(state: graph.State) -> graph.State:
    job = graph.job_of(state)
    from . import modo_doc
    if modo_doc.ligado(graph._ticket(job)):
        return modo_doc.gates(state)  # só documentação: confere que o job mudou só documentos, sem a suíte
    n = state.get("fixes", 0)
    junto = graph.revisor_junto(job, state)
    payload = {"iteration": n, **({"revisor": junto["pedido"]} if junto else {}), **ler_backlog_do_plano(job)}
    try:
        r = graph.dispatch(job, f"gates-{n}", "gates", payload)
        if not r.get("ok"):
            # A falha que é do ambiente da máquina (ambiente.py: um grupo sem a GPU dela) refaz em outra, sem o Fixer.
            r = ambiente.refazer(job, n, r, lambda key: graph.dispatch(job, key, "gates", payload))
    except graph.StepFailed as e:
        # O worker parou os gates por falha do ambiente dele ("infraestrutura: ...", steps.InfraFailed): o Fixer não
        # tem o que corrigir no código. O job falha e o Retomar do painel refaz os gates depois de o worker ser corrigido.
        if "infraestrutura:" in str(e):
            db.event(job["id"], "error", "Os gates pararam por falha de infraestrutura do worker, não do código: o Fixer não roda. "
                                         "Corrija o worker e retome o job.", f"gates-{n}")
        raise
    r = backlog_do_plano(dict(r))
    paralela = graph.revisao_paralela(job, n, junto, r.pop("revisao", None), bool(r.get("ok")))

    def linha(x: dict) -> dict:
        return {"iteration": n, "ok": x.get("ok"), "gates": {k: v.get("ok") for k, v in x.get("gates", {}).items()}}

    history = [*state.get("gate_history", []), linha(r)]
    acao = None
    if not r.get("ok"):
        # A triagem da falha: o aprendiz do ponto (na escada aprendiz:triagem) parte do que a esteira faz hoje, o
        # classificador quando o núcleo o deixou agir (decisao:triagem), senão o fix; grava em decisoes.py.
        acao, _ = triagem.decidir(job, n, r, history)
        if acao == "corrigir_infra":
            db.event(job["id"], "info", "A triagem leu a falha como da máquina, não do código: os gates rodam de novo uma vez, "
                     "sem rodada do Fixer (núcleo, triagem).", f"gates-{n}")
            try:
                r = dict(graph.dispatch(job, f"gates-{n}-refeito", "gates", {"iteration": n}))
                r.pop("revisao", None)
            except graph.StepFailed as e:
                db.event(job["id"], "error", f"Os gates refeitos pela triagem não rodaram: {e}. Segue a falha de antes.", f"gates-{n}")
            history = [*state.get("gate_history", []), linha(r)]
            acao = None
    db.merge_result(job["id"], {"gates": r, "gate_history": history})
    curvas.registrar_sombra(job, n, r)  # em sombra: os núcleos dados contra os da camada global, e o erro da curva
    # Memória do repositório: o gate que falhou de primeira, e a correção que o fez passar.
    try:
        if n == 0 and not r.get("ok"):
            memory.gates_failed_first(job["repo"], job["id"], r)
        if n == 0 and r.get("ok"):
            estimadores.observar_gates_de_primeira(job)  # os tokens dos passos do job limpo, para o orçamento B
        if n == 0:
            # O gate que passou de primeira conta um job limpo para a falha registrada dele (sai do prompt com 3).
            memory.gates_passed_first(job["repo"], job["id"], r, memory.job_paths(job))
        elif n > 0 and r.get("ok") and len(history) >= 2:
            failed_before = [k for k, ok in history[-2]["gates"].items() if not ok]
            if failed_before and state.get("fix_summary") and not _degenerado(state["fix_summary"]):
                memory.fixed(job["repo"], job["id"], failed_before, state["fix_summary"])
    except Exception as e:
        db.log("memory", f"job #{job['id']}: memória não gravada: {e}", "warn")
    return {"gates": r, "gate_history": history, "triagem_acao": acao or "", **paralela}


def ler_backlog_do_plano(job: dict) -> dict:
    """No planejamento de um projeto, os gates devolvem o backlog que o agente deixou (o worker lê "ler_arquivos")."""
    t = graph._ticket(job)
    if t.get("kind") != "projeto" or t.get("fase") != "planejamento":
        return {}
    from . import projetos
    return {"ler_arquivos": [projetos.BACKLOG]}


def backlog_do_plano(r: dict) -> dict:
    """O backlog do planejamento que o projeto não leria vira um gate que falha, com o motivo, e vai para o Fixer antes do
    PR. Vídeo, job 530 (10/11): o Revisor achou tipos que não existem em recursos_necessarios, que o projetos.ler_backlog
    recusaria só depois do merge. O worker de antes não devolve os arquivos: fica como estava."""
    arquivos = r.pop("arquivos", None)
    from . import projetos
    if not isinstance(arquivos, dict) or projetos.BACKLOG not in arquivos:
        return r
    texto = arquivos[projetos.BACKLOG]
    try:
        if not isinstance(texto, str):
            raise projetos.BacklogInvalido(f"o plano não deixou {projetos.BACKLOG}")
        projetos.ler_backlog(texto, projetos.LER_ATE)
        return r
    except ValueError as e:
        return {**r, "ok": False, "gates": {**(r.get("gates") or {}), "backlog": {
            "ok": False, "output": f"{e}\n(o projeto lê {projetos.BACKLOG} depois do merge e recusa o que está fora do formato)"}}}


def revisor_junto(job: dict, state: graph.State) -> dict | None:
    """O Revisor em paralelo com os gates (revisor_paralelo no projeto): o pedido do passo critique da próxima revisão,
    com o que o _dispatch acrescenta, para o worker rodar junto com os gates sobre o mesmo diff. Fora do projeto, na
    resolução de conflito e no pedido de mudança da revisão humana, a revisão segue depois da evidência."""
    ticket = (db.one("SELECT ticket FROM jobs WHERE id = %s", job["id"]) or {}).get("ticket") or {}
    if ticket.get("kind") != "projeto" or ticket.get("resolver_conflito") or state.get("human_changes") or state.get("human_review"):
        return None
    from . import esteira
    if (esteira.regras(job.get("repo")).get("visual") or {}).get("critique"):
        return None  # A revisão configurada precisa do próprio despacho e da própria aprovação.
    if not (db.one("SELECT revisor_paralelo FROM projetos WHERE id = %s", ticket.get("projeto")) or {}).get("revisor_paralelo"):
        return None
    if (who := graph.reviewer_for(job)) is None:
        return None
    n = state.get("critiques", 0)
    key = f"critique-{n}" if n else "critique"
    try:
        _, pedido = graph.extra_do_passo(job, ticket, key, "critique", graph.pedido_da_revisao(job, ticket, who, state, n))
    except graph.Cancelled:
        return None  # o teto de gasto: a revisão fica para depois da evidência, onde o mesmo teto decide
    return {"who": who, "round": n, "key": key, "pedido": {**pedido, "key": f"{key}-paralelo"}}


def revisao_paralela(job: dict, n: int, junto: dict | None, rv: Any, ok: bool) -> graph.State:
    """O que o Revisor em paralelo deixou para o grafo: com os gates aprovados, o resultado para a revisão depois da
    evidência; com os gates reprovados, a revisão é descartada (o worker para o agente) e os bloqueantes que ele já tinha
    vão ao Fixer como informação."""
    if not junto:
        return {}
    key = f"gates-{n}"
    if not isinstance(rv, dict):
        db.event(job["id"], "info", "O worker não rodou o Revisor junto com os gates (worker antigo?): a revisão vem depois da evidência.", key)
        return {"critique_previa": {}, "revisao_paralela": []}
    if not ok:
        bloq = [f for f in graph.normalizar_achados(rv.get("achados") or []) if f.get("gravidade") == "bloqueante"]
        parada = str(rv.get("parada_no_gate") or "")[:80]
        db.event(job["id"], "info", "Os gates falharam: a revisão em paralelo foi descartada"
                 + (f" (o Revisor parou no gate {parada}{'' if rv.get('comecou') else ', antes de começar'})" if parada else "")
                 + (f"; {len(bloq)} bloqueante(s) dela vão ao Fixer como informação." if bloq else "."), key)
        return {"critique_previa": {}, "revisao_paralela": bloq[:10]}
    if rv.get("veredito") not in ("aprovar", "mudar"):
        db.event(job["id"], "info", f"O Revisor em paralelo não terminou ({str(rv.get('erro') or '?')[:300]}): a revisão vem depois da evidência.", key)
        return {"critique_previa": {}, "revisao_paralela": []}
    db.event(job["id"], "info", f"O Revisor terminou junto com os gates ({rv['veredito']}); depois da evidência, só a conferência visual.", key)
    return {"critique_previa": {"round": junto["round"], "r": rv, "who": junto["who"]}, "revisao_paralela": []}


def com_visual(job: dict, key: str, r: dict, pedido: dict) -> dict:
    """A conferência visual da revisão que rodou em paralelo com os gates, agora com a evidência: o worker sem mídia nem
    critério de tela responde sem agente. Os achados dela somam aos da revisão; o critério que a imagem não prova cai."""
    if r.get("mecanico"):
        return r
    try:
        v = graph.dispatch(job, f"{key}-visual", "critique", {**pedido, "so_visual": True, "passadas": 1})
    except graph.StepFailed as e:
        db.event(job["id"], "error", f"A conferência visual não rodou: {e}. Fica a revisão feita com os gates.", f"{key}-visual")
        return {**r, "visual_erro": str(e)[-300:]}
    if not v.get("so_visual"):
        return v  # o worker de antes revisou tudo de novo: fica essa revisão
    achados = [*(r.get("achados") or []), *(v.get("achados") or [])]
    out = {**r, "achados": achados, "veredito": "mudar" if "mudar" in (r.get("veredito"), v.get("veredito")) else "aprovar",
           **{k: v[k] for k in graph.VISUAL_CAMPOS if k in v}}
    if isinstance(v.get("visual"), dict):
        out["visual"] = v["visual"]
    if v.get("criterio_provado") is False:
        out["criterio_provado"] = False
    return out


# O que o worker diz da conferência visual (revisao.conferencia) e o erro dela, guardados na revisão do job.
VISUAL_CAMPOS = ("visual_exigido", "visual_quadros", "visual_vistos", "visual_erro", "visual_arquivos", "visual_duplicados")


def visual_inconclusiva(c: dict) -> str | None:
    """Por que a conferência visual não conta como feita (esteira_nova visual_fechada), ou None. Inconclusiva é a que
    não rodou, a que tinha o que ver e não preencheu `visual`, a que disse não ter conseguido ver (`bate` null) e a que
    diz ter visto quadros sem nenhuma chamada ao MCP visao. A imagem que não bate já é um bloqueante (regua.aplicar)."""
    if not isinstance(c, dict) or c.get("error") or c.get("skipped"):
        return None  # sem Revisor: a regra de sempre já tira a aprovação automática do que não rodou
    if c.get("visual_erro"):
        return f"a conferência visual não rodou ({str(c['visual_erro'])[:200]})"
    if not c.get("visual_exigido"):
        return None
    v = c.get("visual") if isinstance(c.get("visual"), dict) else None
    if v is None:
        return "o Revisor não preencheu a conferência visual"
    if v.get("bate") is None:
        return "o Revisor não conseguiu ver os quadros"
    if v.get("bate") is True and c.get("visual_quadros") and c.get("visual_vistos") == 0:
        return "o Revisor disse que a imagem bate sem abrir nenhum quadro (nenhuma chamada ao MCP visao)"
    if v.get("bate") is True and (dup := c.get("visual_duplicados")):
        # DW3, job 431: dois GIFs do critério eram o mesmo arquivo; o Revisor aprovou os dois momentos.
        return "a mídia da evidência tem arquivos idênticos byte a byte (" + "; ".join(" = ".join(map(str, g)) for g in dup[:3]) + ")"
    return None


def after_gates(state: graph.State) -> str:
    job = graph.job_of(state)
    if state["gates"].get("ok"):
        return "evidence"
    security = (state["gates"].get("gates") or {}).get("security") or {}
    if any(p.get("status") == "unavailable" for p in security.get("evidence", [])):
        db.event(job["id"], "error", "Controle indisponível. Confira o kit vv-security e os arquivos aplicáveis antes de retomar.")
        return "gates_failed"
    from . import grafo_dividir
    if state.get("fixes", 0) < job["max_fixes"]:
        destino = grafo_dividir.desviar(state, "fix")
        if destino == "fix" and state.get("triagem_acao") == "replanejar" and state.get("replanos", 0) < graph.REPLANOS_MAX:
            return "replan"  # a mesma falha três rodadas seguidas: o Planner antes do Fixer (núcleo, decisao:triagem)
        return destino
    if grafo_dividir.desviar(state, "gates_failed", sem_rodada=True) == "dividir":
        return "dividir"
    from . import teto
    if teto.diagnosticar(job, state):  # a entrega vale tudo: o teto pede a nota do gerente, não para (teto.py)
        return "fix"
    db.event(job["id"], "error", f"Gates ainda falham depois de {state.get('fixes', 0)} correção(ões): nada vai para revisão nem para a {graph.job_branch(job)}.")
    return "gates_failed"


# A falha dos gates para o Fixer, enxuta (falhas.py).
failures_text = falhas.failures_text


# O resumo de cada rodada que vai no histórico do Fixer (caracteres): o passe de bastão que code.md e fix.md pedem
# (feito, decisões, o que falta, dados), em até 1200, com folga.
ATTEMPT_MAX = 1500


PASSAGENS = 3
PASSAGEM_MAX = 12000


def passagem_text(state: graph.State) -> str:
    """As últimas passagens do Coder e do Fixer (worker/vvbuilder_worker/passagem.py), da mais antiga à mais nova: as do
    canal do job (canal.py, fase 5) e, no job de antes dele, as do estado do grafo."""
    lista = state.get("passagens", [])
    if state.get("job_id") is not None:
        try:
            from . import canal
            lista = canal.passagens(int(state["job_id"])) or lista
        except Exception as e:  # noqa: BLE001 - sem o canal, vale o estado
            db.log("canal", f"job #{state['job_id']}: passagens não lidas do canal: {e}", "warn")
    texto = "\n\n".join(str(p) for p in lista[-graph.PASSAGENS:] if p)
    return texto[-graph.PASSAGEM_MAX:]


def history_text(state: graph.State) -> str:
    """O que as rodadas anteriores já fizeram e o que os gates disseram depois de cada uma, para o Fixer não repetir uma
    tentativa que não funcionou."""
    gates_by_round = {h["iteration"]: h for h in state.get("gate_history", [])}
    lines = []
    for a in state.get("attempts", []):
        g = gates_by_round.get(a["round"]) or {}
        failed = [k for k, ok in (g.get("gates") or {}).items() if not ok]
        after = ("os gates passaram" if g.get("ok") else f"falharam: {', '.join(failed) or '?'}") if g else "sem gates depois"
        reason = f" (corrigindo {a['reason']})" if a.get("reason") else ""
        lines.append(f"- Rodada {a['round']}, {a['who']}{reason}; depois dela {after}. Resumo dela: {a['summary'].strip() or '(sem resumo)'}")
    return "\n".join(lines) or "(primeira rodada)"


def literal(job: dict) -> str:
    """A passagem literal (passagem_literal.py), com o mecanismo ligado no job; sem ele, vazio."""
    from . import passagem_literal
    try:
        return passagem_literal.montar(job["id"]) if graph.mecanismos.do_job(job, graph._ticket(job)).get("passagem_literal") else ""
    except Exception:  # noqa: BLE001 - a passagem literal é um braço: sem ela, o Fixer segue como sempre
        return ""


def fix(state: graph.State) -> graph.State:
    job = graph.job_of(state)
    n = state.get("fixes", 0) + 1
    # Uma pessoa pediu mudança na revisão: o que corrigir é a nota dela. Senão, gates passaram e o Revisor pediu mudança:
    # os achados bloqueantes dele. Senão, as falhas dos gates.
    human = str(state.get("human_changes") or "")
    by_critique = bool(not human and state["gates"].get("ok") and state.get("critique"))
    if human:
        failures, reason = graph.human_changes_text(human, (state.get("approval") or {}).get("by")), "o pedido de mudança da revisão"
    elif by_critique:
        corrigir_importantes = not graph.blocking_findings(state) and bool(graph.importantes_pedindo_mudanca(state))
        failures = graph.critique_text(state["critique"], importantes=corrigir_importantes)
        reason = "os achados importantes do Revisor" if corrigir_importantes else "os achados do Revisor"
    else:
        failures = graph.failures_text(state["gates"])
        from . import ambiente
        failures = ambiente.aviso_ao_fixer(state["gates"]) + failures
        if state.get("triagem_acao") == "medir":
            failures = triagem.MEDIR + failures
        reason = ", ".join(k for k, g in state["gates"].get("gates", {}).items() if not g.get("ok"))
        if state.get("revisao_paralela"):
            # O Revisor rodou junto com os gates que falharam: os bloqueantes dele, como informação (a revisão de verdade
            # vem depois dos gates aprovados).
            failures += ("\n\nO Revisor, rodando junto com estes gates, também apontou (não bloqueia esta rodada; resolva se "
                         "tocar no mesmo arquivo):\n" + "\n".join(f"- {f.get('arquivo') or '?'}: {str(f.get('texto') or '')[:400]}"
                                                                    for f in state["revisao_paralela"]))
    from . import grafo_escalar
    sig = grafo_escalar.assinatura(state, by_critique) if not human else ""
    escalado = grafo_escalar.escolher(job, state, n, sig)
    nivel = None
    if job.get("agent") == roteador.AUTO:
        nivel = roteador.nivel_do_fix(state.get("nivel") or "media", n, roteador.config(job["repo"])["teto"])
    # O protocolo em sombra (protocolo.py): a falha dos gates como o pacote tipado gates → Fixer, que o registro mede ao
    # lado do texto de hoje. O worker não lê o pacote; o prompt continua com as falhas em texto.
    pacote = protocolo.pacote_falhas(state["gates"], ja_tentado=state.get("assinaturas_fix") or []) if not human and not by_critique else None
    security = (state["gates"].get("gates") or {}).get("security") or {}
    specialized = not human and not by_critique and security.get("ok") is False
    r = graph.dispatch(job, f"fix-{n}", "fix", {**({"security_fix": True} if specialized else {}),
                                          "iteration": n, "failures": failures, "resume": state.get("session") or None,
                                          **({"pacote_falhas": pacote} if pacote else {}),
                                          **({"passagem": p} if (p := graph.passagem_text(state)) else {}),
                                          **({"passagem_literal": t} if (t := literal(job)) else {}),
                                          "resume_agent": state.get("session_agent") or None,
                                          "classe_falha": "humano" if human else "revisor" if by_critique else "gates",
                                          **({"_modelo_escalado": escalado} if escalado else {}),
                                          "prompt": graph.prompt("fix", title=job["title"], issue=graph.issue_atual(job), plan=state.get("plan", ""), failures=failures,
                                                           history=graph.history_text(state))}, nivel=nivel)
    graph.continuacoes(job, f"fix-{n}", r or {})
    sem_ligacao, regate = None, False
    if not human and esteira_nova.ligada(graph._ticket(job), "fix_exige_diff"):
        alvos = [f.get("arquivo") for f in (state["critique"].get("findings") or [])
                 if f.get("gravidade") in (("bloqueante", "importante") if corrigir_importantes else ("bloqueante",))] if by_critique else []
        sem_ligacao = graph.fix_sem_ligacao((r or {}).get("roundFiles"), [a for a in alvos if a])
        if sem_ligacao and not by_critique and not (r or {}).get("roundFiles") and not state.get("regate_sem_diff"):
            # Os gates falharam e o Fixer não achou o que mudar: antes de replanejar, os gates rodam de novo uma vez, que a
            # falha pode ser de um teste instável ou de carga (DW3, job 441: o teste de pixels de outros itens).
            db.event(job["id"], "warn", f"fix-{n}: a correção não mudou nenhum arquivo; os gates rodam de novo uma vez antes "
                     "de replanejar (a falha pode ser de teste instável).", f"fix-{n}")
            sem_ligacao, regate = None, True
        elif sem_ligacao:
            db.event(job["id"], "error", f"fix-{n}: a correção não mexeu no que bloqueou ({sem_ligacao}).", f"fix-{n}")
    summary = str((r or {}).get("summary") or "")
    if lixo := _degenerado(summary):
        db.event(job["id"], "error", f"fix-{n}: o resumo do Fixer saiu degenerado ({lixo}): o modelo pode ter se perdido "
                 "nesta tarefa. Se repetir, troque o modelo do item ou dê \"modelo_forte\" no backlog.", f"fix-{n}")
    rota = (r or {}).get("rota") or {}
    same = not rota or rota.get("agent") == state.get("session_agent")
    nova = (r or {}).get("passagem")
    return {"fixes": n, "fix_summary": summary[-1500:],
            "passagens": [*state.get("passagens", []), nova][-graph.PASSAGENS:] if nova else state.get("passagens", []), "gate_files": graph.guarded(job, f"fix-{n}", r or {}, state.get("gate_files", [])),
            "session": (r or {}).get("session") or (state.get("session") if same else "") or "",
            **({"session_agent": rota["agent"]} if rota else {}),
            "attempts": [*state.get("attempts", []), {"round": n, "who": "Fixer", "reason": reason, "summary": summary[-graph.ATTEMPT_MAX:]}],
            "human_changes": "", "revisao_paralela": [], "critique_previa": {}, "fix_sem_ligacao": sem_ligacao or "", "triagem_acao": "",
            "assinaturas_fix": [*(state.get("assinaturas_fix") or []), sig][-10:], "modelo_escalado": escalado or "",
            **({"falhas_do_fix": failures[-4000:]} if sem_ligacao else {}),
            **({"regate_sem_diff": True} if regate else {}),
            **({"fix_importantes": True} if by_critique and not graph.blocking_findings(state) and graph.importantes_pedindo_mudanca(state) else {})}


def _degenerado(texto: str) -> str | None:
    from . import grafo_escalar  # o grafo_escalar importa o graph, que importa este módulo
    return grafo_escalar.degenerado(texto)


# O que não é código nem teste: a rodada do Fixer que só mexe nisto não corrigiu nada (DW3: o "fix que só documenta").
SO_DOCUMENTA = re.compile(r"(^|/)(docs?|adr|NOTAS[^/]*|\.vvbuilder)(/|$)|\.(md|rst|txt|adoc)$", re.I)
# O que a prova ou os gates geram (a evidência, a mídia): o bloqueante que cita um deles se corrige no gerador, que fica
# noutro lugar (DW3, job 430: o GIF de 1 quadro se corrigiu em tools/m6_duelo.py e nos cenários, e a regra mandou ao replano).
GERADO = re.compile(r"(^|/)(evidencias?|midia|media|artifacts?)(/|$)|\.(gif|png|jpe?g|webp|mp4|webm|wav|log)$", re.I)
# Quantas vezes o job replaneja por um fix sem ligação (esteira nova fix_exige_diff); depois, segue para os gates.
REPLANOS_MAX = 1


def fix_sem_ligacao(arquivos: Any, alvos: list[str]) -> str | None:
    """Por que a rodada do Fixer não tem diff ligado ao bloqueio, ou None. Sem a lista (worker de antes), não acusa. Sem
    nenhum arquivo, ou só documentação, não corrigiu. Com bloqueantes do Revisor que citam arquivos, a rodada precisa
    mexer num deles ou na mesma pasta de um deles; os que a prova gera (GERADO) não contam, porque se corrigem no gerador."""
    if not isinstance(arquivos, list):
        return None
    mudados = [str(a) for a in arquivos if a]
    if not mudados:
        return "a rodada não mudou nenhum arquivo"
    codigo = [a for a in mudados if not graph.SO_DOCUMENTA.search(a)]
    if not codigo:
        return f"a rodada só mexeu em documentação ({', '.join(mudados[:5])})"
    alvos = [a for a in alvos if not GERADO.search(a)]  # o arquivo gerado não está no diff: vale qualquer código
    if alvos:
        pastas = {a.rsplit("/", 1)[0] if "/" in a else "" for a in alvos}
        if not any(a in alvos or (a.rsplit("/", 1)[0] if "/" in a else "") in pastas for a in codigo):
            return f"os bloqueantes citam {', '.join(sorted(set(alvos))[:5])}, e a rodada mexeu só em {', '.join(codigo[:5])}"
    return None


def after_fix(state: graph.State) -> str:
    """Depois do Fixer, os gates; com a esteira nova fix_exige_diff, a rodada sem diff ligado ao bloqueio volta ao plano
    (até REPLANOS_MAX vezes por job), só enquanto o teto de correções deixa outra rodada: o replano leva a mais um fix, e
    sem a conta o job 471 (DW3) abriu o fix-6 com max_fixes 5. No teto, os gates seguem e o teto.py diagnostica."""
    if state.get("fix_sem_ligacao") and state.get("replanos", 0) < graph.REPLANOS_MAX \
            and state.get("fixes", 0) < int(graph.job_of(state).get("max_fixes") or 0):
        return "replan"
    return "gates"


def replan(state: graph.State) -> graph.State:
    """O Planner de novo, com o que bloqueou e o que o Fixer fez sem resolver: um plano novo para a próxima rodada do
    Fixer, numa sessão nova (a anterior insistia no mesmo caminho)."""
    job = graph.job_of(state)
    k = state.get("replanos", 0) + 1
    if state.get("fix_sem_ligacao"):
        porque = f"a última rodada de correção {state.get('fix_sem_ligacao')}"
        db.event(job["id"], "info", f"A correção não mexeu no que bloqueou ({state.get('fix_sem_ligacao')}): o Planner replaneja "
                 "e o Fixer roda de novo com o plano novo (esteira nova fix_exige_diff).", f"replan-{k}")
        bloqueia = state.get("falhas_do_fix") or "(sem detalhes)"
    else:  # a triagem com o núcleo: a mesma falha nas três últimas rodadas
        porque = "a mesma falha dos gates voltou nas três últimas rodadas, sem nota nova"
        db.event(job["id"], "info", "A mesma falha voltou nas três últimas rodadas: o Planner replaneja antes do Fixer "
                 "(núcleo, decisao:triagem).", f"replan-{k}")
        bloqueia = graph.failures_text(state["gates"])
    contexto = ("\n\n## Replanejamento\n\nO plano anterior não resolveu: "
                f"{porque}. O que bloqueia:\n\n{bloqueia}\n\n"
                f"Plano anterior:\n\n{str(state.get('plan') or '')[-6000:]}\n\nFaça um plano novo que mude o código ligado ao "
                "bloqueio. Se o bloqueio não se resolve com código neste item, diga isso no plano.")
    from . import grafo_criterio
    crit = grafo_criterio.item(job, graph._ticket(job))
    pedido = grafo_criterio.pedido(crit) if crit else ""
    r = graph.dispatch(job, f"replan-{k}", "plan", {"prompt": graph.prompt("plan", title=job["title"], issue=job["issue"] + contexto) + pedido})
    text = r.get("plan", "") or state.get("plan", "")
    if crit and r.get("plan"):
        text = grafo_criterio.no_plano(job, text, job["issue"])
    db.merge_result(job["id"], {"plan": text})
    return {"plan": text, "replanos": k, "session": "", "fix_sem_ligacao": "", "falhas_do_fix": "", "triagem_acao": ""}


def issue_atual(job: dict) -> str:
    """A issue do job e, no item de projeto cujo critério mudou na principal depois de o job começar (o recorte à mão ou a
    divisão, CAMPOS_VIVOS), o critério de agora, que vale no lugar do de cima."""
    issue = str(job.get("issue") or "")
    try:
        item = regua.item_do_job(graph._ticket(job))
    except Exception:  # o critério de agora ajuda, mas não segura a correção
        return issue
    crit = str((item or {}).get("criterio") or "").strip()
    if not crit or crit in issue:
        return issue
    return (f"{issue}\n\n## O critério de pronto mudou no backlog depois de o job começar\n\nVale este, no lugar do de cima: "
            f"{crit}\n")


def human_changes_text(note: str, by: str | None) -> str:
    """O pedido de mudança da revisão humana como falha para o Fixer. A nota é de quem revisa no painel (não de fora da
    esteira), mas não muda os gates nem o que o passo pode fazer."""
    return (f"Quem revisou a mudança no painel ({by or 'painel'}) pediu esta mudança antes de aprovar:\n\n{note.strip()}\n\n"
            "Faça o que foi pedido dentro do escopo da issue, mantendo os gates passando. Se o pedido for outro trabalho, "
            "ou se você discordar, explique no resumo em vez de mudar.")
