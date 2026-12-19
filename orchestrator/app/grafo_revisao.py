"""Os nós da evidência, do Revisor, do score e da revisão humana, com a aprovação automática e a delegada."""

from __future__ import annotations

import os
import re
import time

from . import cotas, db, delegacao, esteira, esteira_nova, github, graph, guia_revisao, memory, notas_diff, regua, roteador


# O passo de evidência não tem agente (o diff, a documentação e a mídia): falhou depois dos gates aprovados, é o worker ou
# o sandbox (job #301: o resultado se perdeu no protocolo), e ele roda de novo, com a chave <key>-e2, <key>-e3, em vez de
# falhar o job. Esgotadas as repetições, o job falha marcado como infraestrutura, e o item do projeto não gasta tentativa.
EVIDENCIA_REPETICOES = 2
EVIDENCIA_PAUSA_S = 20.0


def evidence(state: graph.State) -> graph.State:
    job = graph.job_of(state)
    # Depois de uma correção pedida pelo Revisor, as evidências são da nova rodada.
    base = f"evidence-{state['critiques']}" if state.get("critiques") else "evidence"
    for n in range(1, graph.EVIDENCIA_REPETICOES + 2):
        key = base if n == 1 else f"{base}-e{n}"
        try:
            r = graph.dispatch(job, key, "evidence")
            break
        except graph.StepFailed as e:
            if n > graph.EVIDENCIA_REPETICOES:
                db.merge_result(job["id"], {"falha_infra": {"passo": base, "erro": str(e)[:500]}})
                db.event(job["id"], "error", f"As evidências falharam {n} vezes com os gates aprovados: é o worker, não o código. "
                                             "Corrija o worker e retome o job.", key)
                raise graph.StepFailed(f"infraestrutura: {e}") from e
            db.event(job["id"], "info", f"{key}: as evidências falharam com os gates aprovados (worker ou sandbox); "
                                        f"o passo roda de novo em {graph.EVIDENCIA_PAUSA_S:.0f} s", key)
            time.sleep(graph.EVIDENCIA_PAUSA_S)
    db.merge_result(job["id"], {"evidence": r})
    return {"evidence": r}


# O diff que vai no prompt do Revisor (caracteres); o resto ele lê no repositório.
CRITIQUE_DIFF_MAX = 60000
# Passadas do Revisor (1 ou 2) e a verificação dos achados de segurança: o que mediu melhor no ReviewBench
# (reviewbench/README.md). O worker sem suporte ignora os campos e faz a passada única de antes.
REVISOR_PASSADAS = 2
REVISOR_VERIFICAR_SEGURANCA = True
# Passadas "auto": uma só quando o diff é pequeno (menos linhas e arquivos que isto) e não mexe em gate, workflow ou
# infraestrutura; o worker conta no diff. O padrão dos jobs de projeto (projetos.py); os outros seguem REVISOR_PASSADAS.
REVISOR_AUTO = {"linhas": 300,
                "arquivos": 8}
# O Revisor leve (worker steps.step_critique): no item pequeno (o auto escolheu uma passada) e na resolução de conflito, lê
# só os arquivos do diff, sem shell, em até REVISOR_LEVE_TURNOS turnos; se não couber, cai para a revisão inteira.
REVISOR_LEVE = True
# Os arquivos do gerente que, num conflito de item de projeto, ficam com a versão da principal sem agente (padrões fnmatch
# separados por vírgula). Vazio usa o padrão do worker (backlog, AGENTS.md, NOTAS-GERENTE.md, docs/adr); "-" desliga.
_gerente = (os.environ.get("VVBUILDER_ARQUIVOS_DO_GERENTE") or "").strip()
ARQUIVOS_DO_GERENTE = None if not _gerente else [] if _gerente == "-" else [x.strip() for x in _gerente.split(",") if x.strip()]
REVISOR_LEVE_TURNOS = 12


def revisor_passadas(job: dict) -> int | str:
    """1, 2 ou "auto": a do projeto, senão a do repositório (revisor_passadas no esteira.yaml), senão "auto" em job de
    projeto e REVISOR_PASSADAS no resto."""
    ticket = (db.one("SELECT ticket FROM jobs WHERE id = %s", job["id"]) or {}).get("ticket") or {}
    if ticket.get("resolver_conflito"):
        return 1  # a resolução de conflito: uma passada, só no que o conflito mexeu
    if ticket.get("kind") == "projeto":
        p = db.one("SELECT revisor_passadas FROM projetos WHERE id = %s", ticket.get("projeto")) or {}
        if p.get("revisor_passadas"):
            return p["revisor_passadas"] if p["revisor_passadas"] == "auto" else int(p["revisor_passadas"])
    regra = esteira.regras(job["repo"]).get("reviewer_passes")
    if regra:
        return regra if regra == "auto" else int(regra)
    return "auto" if ticket.get("kind") == "projeto" else graph.REVISOR_PASSADAS


def reviewer_for(job: dict) -> dict | None:
    """O agente do Revisor: o das regras (reviewer_agent) ou, em "auto", uma CLI pronta diferente da que escreveu o
    código; sem outra, a mesma numa sessão nova (sem nada do que ela fez). "off" desliga. Job de projeto (projetos.py):
    o agente e o modelo do projeto, numa sessão nova, para o projeto inteiro ficar no modelo que ele escolheu. Com o relay
    ativo (relay_modo.py), o "auto" é o relay; no projeto, o roteador decide (roteador.escolher vai ao relay quando o
    agente do projeto é auto ou o próprio relay)."""
    s = esteira.regras(job["repo"])
    visual = ((s.get("visual") or {}).get("critique") or {}).get("agente")
    choice = str(visual or s.get("reviewer_agent") or "auto")
    if choice == "off":
        return None
    ticket = (db.one("SELECT ticket FROM jobs WHERE id = %s", job["id"]) or {}).get("ticket") or {}
    if ticket.get("kind") == "benchmark" and isinstance(ticket.get("revisor"), dict) and ticket["revisor"].get("agent"):
        # O Revisor da rodada (benchmark.RodadaInput.revisor), por cima das regras.
        r = ticket["revisor"]
        if r["agent"] == "off":
            return None
        return {"agent": r["agent"], "model": r.get("model") or None, "same": r["agent"] == job["agent"] and (r.get("model") or None) == ticket.get("model")}
    if visual and visual != "auto":
        return {"agent": visual, "same": visual == job["agent"]}
    if ticket.get("kind") == "projeto":
        # O modelo do Revisor do item (backlog) ou do projeto, com o agente do projeto. Sem eles, os candidatos do
        # Revisor do roteador (o Sonnet e, sem saldo, o v4-pro); nenhum pronto, o agente e o modelo do projeto.
        from . import projetos
        forte = projetos.modelo_revisor(ticket.get("projeto"), ticket.get("item"))
        if forte or job["agent"] == "simulado":
            return {"agent": job["agent"], "model": forte or ticket.get("model"), "same": True}
        coder = {"agent": job["agent"], "model": ticket.get("model")}
        return graph.revisor_roteado(job, coder) or {"agent": job["agent"], "model": ticket.get("model"), "same": True}
    if choice != "auto":
        return {"agent": choice, "model": s.get("reviewer_model") or None, "same": choice == job["agent"]}
    # Só o relay opera (relay_modo.py): com o relay ativo e o kit pronto, o Revisor "auto" também vai para o chat.
    from . import relay_modo
    if relay_modo.automatico():
        return {"agent": relay_modo.RELAY, "same": job["agent"] == relay_modo.RELAY}
    if job["agent"] == roteador.AUTO:
        # O roteador: os candidatos do Revisor e depois o nível médio, de preferência outra CLI que não a do último
        # Coder ou Fixer, senão outro modelo.
        coder = roteador.ultima(job["id"]) or {}
        return graph.revisor_roteado(job, coder) or {"agent": coder.get("agent") or "claude-code", "model": coder.get("model"), "same": True}
    if job["agent"] == "simulado":
        return {"agent": "simulado", "same": True}
    ready = [c["id"] for w in db.q("SELECT info FROM workers WHERE last_seen > now() - interval '60 seconds'")
             for c in (w["info"] or {}).get("capabilities", []) if c.get("installed") and c.get("configured") and c["id"] != "simulado"]
    other = next((a for a in ("claude-code", "codex", "gemini", "opencode") if a in ready and a != job["agent"]), None)
    return {"agent": other or job["agent"], "same": other is None}


def revisor_roteado(job: dict, coder: dict) -> dict | None:
    """O Revisor pelo roteador (revisor=True): None quando nenhum candidato está pronto. "roteado" marca o Revisor que, com
    o provedor recusando (cota, saldo ou chave), troca de candidato na hora (critique)."""
    result = (db.one("SELECT result FROM jobs WHERE id = %s", job["id"]) or {}).get("result") or {}
    try:
        rota = roteador.escolher(job, roteador.NIVEL_DO_PASSO["critique"], "Revisor", evitar={(coder.get("agent"), coder.get("model"))},
                                 outra_cli=coder.get("agent"), recusados=roteador.recusados(result), revisor=True,
                                 etapa="critique", chave="critique")
    except roteador.SemCandidato:
        return None
    roteador.registrar(job["id"], "critique", rota)
    return {"agent": rota["agent"], "model": rota.get("model"), "same": rota["agent"] == coder.get("agent"), "roteado": True,
            **{k: rota[k] for k in ("conta", "esforco") if rota.get(k)}}


def critique(state: graph.State) -> graph.State:
    """Revisor independente: outro agente lê o diff contra a issue, depois dos gates. Achado bloqueante volta para o
    Fixer enquanto houver rodada; o que sobrar tira a aprovação automática e pesa no score."""
    job = graph.job_of(state)
    who = graph.reviewer_for(job)
    n = state.get("critiques", 0)
    if who is None:
        return {"critique": {"skipped": "desligado nas regras (reviewer_agent = off)"}}
    key = f"critique-{n}" if n else "critique"
    ticket = (db.one("SELECT ticket FROM jobs WHERE id = %s", job["id"]) or {}).get("ticket") or {}
    previa = state.get("critique_previa") or {}
    if previa.get("round") == n and isinstance(previa.get("r"), dict):
        # O Revisor rodou em paralelo com os gates (revisor_paralelo): falta só a conferência visual, com a evidência.
        return graph.revisao_concluida(job, state, {**who, **(previa.get("who") or {})}, n, key, ticket,
                                 graph.com_visual(job, key, previa["r"], graph.pedido_da_revisao(job, ticket, who, state, n)), paralelo=True)
    # A queda da máquina no meio da revisão (DW3, 05/11: o pc-casa-2 perdeu a conexão, o sandbox da critique-4 do 421
    # saiu com 137 e a auditoria-4 começou sem revisão válida): a revisão roda de novo, até REVISOR_INFRA_TENTATIVAS.
    from .projetos import POR_TEMPO
    enxuta = enxuta_de_cara(job, state, key)
    formato_repetido = False
    for i in range(1, graph.REVISOR_INFRA_TENTATIVAS + 2):
        chave_i = key if i == 1 else f"{key}-i{i}"
        try:
            r, who = graph.rodar_revisor(job, chave_i, who, ticket, state, n, enxuta=enxuta)
            if enxuta:
                r = graph.com_visual(job, chave_i, r, graph.pedido_da_revisao(job, ticket, who, state, n))
            break
        except graph.StepFailed as e:
            erro = str(e)
            if POR_TEMPO.search(erro) and not cotas.do_erro(erro) and i <= graph.REVISOR_INFRA_TENTATIVAS:
                if ESGOTOU.search(erro) and not enxuta:
                    # O Revisor gastou o tempo inteiro do passo (vídeo, job 530: 7.115 linhas, o modelo grátis não terminou
                    # em 1 h): repetir igual cai do mesmo jeito. A próxima lê só o diff, em poucos turnos, e a conferência
                    # visual vai à parte.
                    enxuta = True
                    db.event(job["id"], "warn", f"{chave_i}: o Revisor esgotou o tempo; a próxima tentativa lê só o diff, numa "
                             "passada curta, e a conferência visual roda à parte.", chave_i)
                    continue
                db.event(job["id"], "warn", f"{chave_i}: o Revisor caiu pela máquina ({erro[-200:]}); a revisão roda de novo.", chave_i)
                continue
            if FORMATO.search(erro) and not formato_repetido and i <= graph.REVISOR_INFRA_TENTATIVAS:
                # Sem o veredito no formato (vídeo, 566 e 648): uma vez mais, enxuta, em vez de ir à aprovação sem revisão.
                formato_repetido, enxuta = True, True
                db.event(job["id"], "warn", f"{chave_i}: o Revisor não devolveu o veredito no formato pedido; a revisão roda de "
                         "novo uma vez, só sobre o diff.", chave_i)
                continue
            db.event(job["id"], "error", f"O Revisor não rodou: {e}. A execução segue sem a revisão independente e sem aprovação automática.", key)
            out = {"error": erro[-500:], "agent": who["agent"]}
            db.merge_result(job["id"], {"critique": out})
            return {"critique": out, "critiques": n + 1}
    return graph.revisao_concluida(job, state, who, n, key, ticket, r)


# Quantas vezes a revisão roda de novo quando o passo cai pela máquina (lease vencido, sandbox morto, worker fora).
REVISOR_INFRA_TENTATIVAS = 2
# O Revisor que terminou sem o veredito no formato pedido (worker passo_agente).
FORMATO = re.compile(r"não respondeu no formato pedido", re.I)
# O Revisor parado por tempo (não a máquina que caiu): a próxima tentativa é a enxuta.
ESGOTOU = re.compile(r"saiu com -9\b|tempo esgotado", re.I)
# Diff deste tamanho (linhas da evidência) vai à revisão enxuta desde a primeira tentativa: a inteira lê o repositório
# atrás de cada trecho e não termina no tempo do passo (vídeo, job 530: 7.115 linhas, três Revisores parados por tempo).
REVISOR_ENXUTA_LINHAS = 3000


def enxuta_de_cara(job: dict, state: graph.State, key: str) -> bool:
    """A revisão começa enxuta (só o diff, uma passada, a conferência visual à parte) quando a inteira não cabe no tempo:
    o diff passa de REVISOR_ENXUTA_LINHAS ou a revisão anterior do job esgotou o tempo (o "revisar de novo")."""
    linhas = int((state.get("evidence") or {}).get("lines") or 0)
    if linhas >= REVISOR_ENXUTA_LINHAS:
        motivo = f"o diff tem {linhas} linhas (a partir de {REVISOR_ENXUTA_LINHAS})"
    elif ESGOTOU.search(str((state.get("critique") or {}).get("error") or "")):
        motivo = "a revisão anterior esgotou o tempo"
    else:
        return False
    db.event(job["id"], "info", f"{key}: revisão enxuta desde a primeira tentativa, porque {motivo}: o Revisor lê só o diff, "
             "numa passada curta, e a conferência visual roda à parte.", key)
    return True


def rodar_revisor(job: dict, key: str, who: dict, ticket: dict, state: graph.State, n: int, enxuta: bool = False) -> tuple[dict, dict]:
    """O passo critique, com o próximo candidato do roteador quando o provedor do Revisor recusa: (resultado, Revisor).
    enxuta: uma passada só do diff, sem a conferência visual (que vai à parte), depois de um Revisor parado por tempo."""
    for t in range(1, graph.ROTEADOR_TENTATIVAS + 1):
        chave = key if t == 1 else f"{key}-r{t}"
        pedido = graph.pedido_da_revisao(job, ticket, who, state, n)
        if enxuta:
            pedido = {**{k: v for k, v in pedido.items() if k != "passadas_auto"}, "passadas": 1, "sem_visual": True, "leve_forcado": True}
        try:
            return graph.dispatch(job, chave, "critique", pedido), who
        except graph.StepFailed as e:
            # Revisor do roteador (agente auto ou projeto sem modelo_revisor): o provedor recusou (cota, saldo, chave
            # ou modelo que não existe); a conta, ou só o modelo, sai do job e o roteador escolhe o próximo candidato.
            erro = str(e).split(": ", 1)[-1]
            if not (job["agent"] == roteador.AUTO or who.get("roteado")) or not roteador.recusa_do_provedor(erro) \
                    or t == graph.ROTEADOR_TENTATIVAS:
                raise
            roteador.recusar(job["id"], who, erro)
            db.event(job["id"], "info", f"{chave}: o provedor do Revisor ({who['agent']}) recusou; o roteador tenta o próximo candidato", chave)
            if (who := graph.reviewer_for(job)) is None:
                raise
    raise AssertionError("inalcançável")


def pedido_da_revisao(job: dict, ticket: dict, who: dict, state: graph.State, n: int) -> dict:
    """O que o passo critique recebe (sem o que o _dispatch acrescenta): o Revisor, as passadas, o contexto curto e o prompt."""
    # O contexto curto e a régua fixa (regua.py): no projeto, só o critério; da segunda revisão, os bloqueantes da anterior.
    ctx = regua.contexto(job, ticket, state.get("plan", ""), state.get("critique"), n)
    passadas = graph.revisor_passadas(job)
    # O worker de antes só entende o número: "auto" vai como 2 com os limites ao lado, que ele ignora.
    quantas = {"passadas": 2, "passadas_auto": graph.REVISOR_AUTO} if passadas == "auto" else {"passadas": passadas}
    anterior = state.get("critique") or {}
    if n and anterior.get("arvore"):
        # Da 2ª revisão, com a régua fixa: uma passada sobre o que mudou desde a revisão anterior (a árvore dela).
        quantas = {"passadas": 1, "arvore_anterior": anterior["arvore"]}
    return {"reviewer": {k: who[k] for k in ("agent", "model", "conta", "esforco") if who.get(k)},
            "diff_max": graph.CRITIQUE_DIFF_MAX, **quantas,
            **({"passagem": p} if (p := graph.passagem_text(state)) else {}),
            "verificar_seguranca": graph.REVISOR_VERIFICAR_SEGURANCA,
            **(verificacao(job, ticket, who) if esteira_nova.ligada(ticket, "verificar_bloqueantes") else {}),
            **guia_revisao.pedido(job, who),
            "revisor_leve": graph.REVISOR_LEVE, "revisor_leve_turnos": graph.REVISOR_LEVE_TURNOS,
            **{k: ctx[k] for k in ("criterio", "escopo", "produz") if k in ctx},
            "prompt": graph.prompt("critique", title=job["title"], issue=ctx["issue"], plano=ctx["plano"],
                                   anteriores=ctx["anteriores"] + regua.pedidos_text(state))}



# O modelo barato que confere os bloqueantes (esteira nova verificar_bloqueantes): o irmão barato do modelo do Revisor.
BARATO_DE = {"deepseek-v4-pro": "deepseek-v4-flash", "claude-opus-5-5": "claude-haiku-5-5", "claude-sonnet-5-5": "claude-haiku-5-5",
             "gemini-2.5-pro": "gemini-2.5-flash"}


def verificador(job: dict, who: dict) -> dict:
    """Quem confere os bloqueantes: a regra "verificador" ({agent, model}), senão a CLI do Revisor com o irmão barato do
    modelo dele, senão o próprio Revisor (sessão nova, só com a lista dos achados)."""
    regra = esteira.regras(job.get("repo")).get("verificador")
    if isinstance(regra, dict) and regra.get("agent"):
        return {k: regra[k] for k in ("agent", "model") if regra.get(k)}
    modelo = str(who.get("model") or "")
    prefixo, _, nome = modelo.rpartition("/")
    barato = BARATO_DE.get(nome)
    return {"agent": who.get("agent") or job.get("agent"),
            **({"model": f"{prefixo}/{barato}" if prefixo else barato} if barato else {"model": modelo} if modelo else {})}


def verificacao(job: dict, ticket: dict, who: dict) -> dict:
    """Esteira nova verificar_bloqueantes: todo bloqueante passa por um modelo barato antes de ir ao Fixer (worker
    passo_agente.verificar_seguranca). O que ele não confirma vira importante, marcado em rebaixado. Do post de code review
    do time do Claude Code: a votação dos achados por outro grupo levou a média de revisões até passar de 2,08 a 1,32."""
    return {"verificar_bloqueantes": True, "verificador": verificador(job, who)}


def seguimento(anterior: dict, findings: list) -> dict | None:
    """O que aconteceu com os bloqueantes da revisão anterior: resolvido (não voltou) ou persistiu (reaberto, ou o mesmo
    arquivo a até 3 linhas). É a medida de quanto o Fixer resolve o que o Revisor bloqueia, para calibrar a verificação."""
    antes = [f for f in (anterior or {}).get("findings") or [] if isinstance(f, dict) and f.get("gravidade") == "bloqueante"]
    if not antes:
        return None

    def linha(f: dict) -> int:
        v = f.get("linha")
        return v if isinstance(v, int) and not isinstance(v, bool) else 0

    def voltou(a: dict) -> bool:
        return any(f.get("arquivo") == a.get("arquivo") and (f.get("reaberto") or (abs(linha(f) - linha(a)) <= 3 if linha(f) and linha(a) else True))
                   for f in findings if isinstance(f, dict) and f.get("gravidade") in ("bloqueante", "importante"))
    persistiram = sum(1 for a in antes if voltou(a))
    return {"resolvidos": len(antes) - persistiram, "persistiram": persistiram,
            "classes": sorted({str(a.get("classe")) for a in antes if a.get("classe")})[:10]}


def revisao_concluida(job: dict, state: graph.State, who: dict, n: int, key: str, ticket: dict, r: dict, paralelo: bool = False) -> graph.State:
    """O resultado do Revisor no job: a régua, os adiados, a linha de revisoes, a memória e o evento."""
    if r.get("modelo"):
        who = {**who, "model": r["modelo"]}
    findings, adiados, avisos = regua.aplicar(graph.normalizar_achados(r.get("achados") or []), n, r)
    blocking = [f for f in findings if f.get("gravidade") == "bloqueante"]
    from . import canal
    canal.achados_se_ligado(job, ticket, key, findings)
    out = {"agent": who["agent"], "model": who.get("model"), "same_agent": who.get("same"), "verdict": r.get("veredito"),
           "summary": r.get("resumo"), "findings": findings, "round": n,
           **{k: r[k] for k in ("criterio_provado", "visual", "mecanico", "arvore", "guia", *graph.VISUAL_CAMPOS) if r.get(k) is not None}}
    for aviso in avisos:
        db.event(job["id"], "info", aviso, key)
    try:
        regua.adiar(ticket, job["id"], adiados)
    except Exception as e:
        db.log("regua", f"job #{job['id']}: achados adiados não gravados: {e}", "warn")
    # Uma linha por revisão (rodada, agente, modelo, veredito), para o painel e o jobs.csv: o "critique" só guarda a última.
    anteriores = ((db.one("SELECT result FROM jobs WHERE id = %s", job["id"]) or {}).get("result") or {}).get("revisoes") or []
    revisao = {"round": n, "agent": who["agent"], "model": who.get("model"), "verdict": r.get("veredito"), "blocking": len(blocking),
               "criterio_provado": r.get("criterio_provado"), **({"mecanico": True} if r.get("mecanico") else {}),
               **({"paralelo": True} if paralelo else {}),
               **({"seguimento": sg} if n and (sg := seguimento(state.get("critique") or {}, findings)) else {}),
               **({"verificados": sum(1 for f in findings if f.get("verificado") is not None),
                   "rejeitados": sum(1 for f in findings if f.get("verificado") is False)}
                  if any(f.get("verificado") is not None for f in findings) else {})}
    db.merge_result(job["id"], {"critique": out, "revisoes": [*anteriores, revisao][-20:]})
    try:
        memory.critique(job["repo"], job["id"], findings)
    except Exception as e:
        db.log("memory", f"job #{job['id']}: memória não gravada: {e}", "warn")
    tag = (f"Revisor ({who['agent']}{' ' + who['model'] if who.get('model') else ''}{', mesma CLI em sessão nova' if who.get('same') else ''}"
           f"{', em paralelo com os gates' if paralelo else ''})")
    if blocking:
        db.event(job["id"], "error", f"{tag}: {len(blocking)} achado(s) bloqueante(s). " + "; ".join(
            f"{f.get('arquivo') or '?'}: {str(f.get('texto'))[:200]}" for f in blocking[:5]), key)
    else:
        db.event(job["id"], "info", f"{tag}: {r.get('veredito') or '?'}" + (f" ({len(findings)} achado(s) não bloqueante(s))" if findings else "")
                 + (f". {r['resumo']}" if r.get("resumo") else ""), key)
    return {"critique": out, "critiques": n + 1, "critique_previa": {}}


# Abaixo desta confiança (0 a 1, dada pelo próprio Revisor), o achado bloqueante conta como importante: um bloqueante
# falso custa uma rodada do Fixer, os gates de novo e outra revisão.
CONFIANCA_BLOQUEIO = 0.7


# Os gates que o agente não muda (worker steps.GATE_FILES: o worker os volta ao HEAD do job em toda rodada).
ARQUIVOS_DE_GATE = ("vvbuilder.json", ".github/workflows/")


def arquivo_de_gate(caminho: object) -> bool:
    c = str(caminho or "").strip()
    c = c[2:] if c.startswith("./") else c
    return c == ARQUIVOS_DE_GATE[0] or c.startswith(ARQUIVOS_DE_GATE[1])


def normalizar_achados(achados: list) -> list:
    """Os achados do Revisor que são objetos, com o bloqueante de confiança baixa rebaixado a importante (marcado em
    rebaixado, para o painel mostrar). Achado sem confiança (Revisor de antes do campo) fica como veio."""
    out = []
    for f in achados:
        if not isinstance(f, dict):
            continue
        if f.get("gravidade") in ("bloqueante", "importante") and arquivo_de_gate(f.get("arquivo")):
            # O Fixer não muda os gates (o worker os volta ao HEAD do job): o achado ali não volta para ele. Vídeo, job 530
            # (10/11): 4 dos 9 achados eram do vvbuilder.json, que só muda na principal.
            f = {**f, "gravidade": "menor", "rebaixado": f"{f['gravidade']} num arquivo de gate, que o Fixer não muda: "
                 "uma pessoa decide, e a mudança vai direto na principal"}
            out.append(f)
            continue
        if str(f.get("classe") or "").strip().lower() == "teste sem sinal" and f.get("gravidade") != "menor":
            f = {**f, "gravidade": "menor", "rebaixado": "teste sem sinal é sugestão: não volta ao Fixer"}  # t3code, test-signal
        c = f.get("confianca")
        if f.get("gravidade") == "bloqueante" and isinstance(c, (int, float)) and not isinstance(c, bool) and c < graph.CONFIANCA_BLOQUEIO:
            f = {**f, "gravidade": "importante", "rebaixado": f"bloqueante com confiança {c:g}, abaixo de {graph.CONFIANCA_BLOQUEIO:g}"}
        out.append(f)
    return out


def blocking_findings(state: graph.State) -> list:
    c = state.get("critique") or {}
    return [f for f in c.get("findings") or [] if f.get("gravidade") == "bloqueante"]


# Esteira nova teto_revisor: depois de tantas revisões com bloqueante no job, o próximo fix espera a nota do gerente.
TETO_REVISOR = 3


def teto_do_revisor(job: dict) -> bool:
    """Esteira nova teto_revisor: a 3ª revisão com bloqueante (fora as em paralelo com os gates) não vai direto a outro
    fix. O job fica aguardando a nota do gerente (espera_nota.py), uma vez por job: com a nota, o Fixer segue com ela. Do
    post de code review do Claude Code: com o teto de 3 rodadas, os PRs com 5 ou mais caíram de 8,9 para 1,5%."""
    if not esteira_nova.ligada(graph._ticket(job), "teto_revisor"):
        return False
    result = (db.one("SELECT result FROM jobs WHERE id = %s", job["id"]) or {}).get("result") or {}
    rodadas = [r for r in result.get("revisoes") or [] if isinstance(r, dict) and r.get("blocking") and not r.get("paralelo")]
    if len(rodadas) < TETO_REVISOR or result.get("teto_revisor"):
        return False
    from . import espera_nota
    db.merge_result(job["id"], {"teto_revisor": len(rodadas)})
    espera_nota.esperar(job["id"], espera_nota.Esperar(by=f"o teto de {TETO_REVISOR} rodadas do Revisor", agora=False))
    db.event(job["id"], "error", f"{len(rodadas)} revisões seguidas com bloqueante: o próximo fix espera a nota do gerente "
             "(voltar ao plano, dividir, aceitar o achado ou mandar seguir).")
    return True


def after_critique(state: graph.State) -> str:
    job = graph.job_of(state)
    from . import grafo_dividir
    if graph.blocking_findings(state) and state.get("fixes", 0) < job["max_fixes"]:
        if grafo_dividir.desviar(state, "fix") == "dividir":
            return "dividir"
        teto_do_revisor(job)
        db.event(job["id"], "info", "Os achados bloqueantes do Revisor voltam para o Fixer (conta como uma rodada de correção).")
        return "fix"
    if graph.blocking_findings(state) and grafo_dividir.desviar(state, "score", sem_rodada=True) == "dividir":
        return "dividir"
    if (imp := graph.importantes_pedindo_mudanca(state)) and not state.get("fix_importantes") and state.get("fixes", 0) < job["max_fixes"] \
            and graph.aprovacao_automatica(graph._ticket(job)) in ("sem_importantes", "nunca"):
        db.event(job["id"], "info", f"O Revisor pediu mudança com {len(imp)} achado(s) importante(s): uma rodada do Fixer com eles "
                 "antes do merge (conta como uma rodada de correção).")
        return "fix"
    # A esteira nova criterio_auditado: o Revisor aprovou, e a prova do critério passa pelo Auditor antes do score.
    from . import grafo_auditoria
    if grafo_auditoria.auditar(job, graph._ticket(job)):
        return "auditoria"
    return "score"


# Aprovação automática do item de projeto (aprovacao_automatica do projeto; pedido do DW3, 03/11: os PRs #41, #42 e #44
# entraram com o Revisor dizendo "mudar" e 3, 8 e 2 achados importantes, alguns bugs reais):
#   "sem_bloqueantes" junta com gates aprovados e nenhum bloqueante (o de antes);
#   "sem_importantes" (padrão) com o Revisor pedindo mudança e achado importante, o Fixer faz uma rodada com eles e, se o
#     Revisor ainda pedir mudança com importante, uma pessoa aprova no painel;
#   "nunca" a rodada com os importantes e depois sempre uma pessoa.
APROVACOES = ("nunca", "sem_importantes", "sem_bloqueantes")
APROVACAO_PADRAO = os.environ.get("VVBUILDER_PROJETO_APROVACAO") or "sem_importantes"


def _ticket(job: dict) -> dict:
    return (db.one("SELECT ticket FROM jobs WHERE id = %s", job["id"]) or {}).get("ticket") or {}


def aprovacao_automatica(ticket: dict) -> str | None:
    """A regra do projeto do job; None fora de um item de projeto (a regra de sempre, pelo score)."""
    if ticket.get("kind") != "projeto" or ticket.get("fase") not in ("execucao", "conflito"):
        return None
    v = (db.one("SELECT aprovacao_automatica FROM projetos WHERE id = %s", ticket.get("projeto")) or {}).get("aprovacao_automatica")
    v = v or graph.APROVACAO_PADRAO
    return v if v in graph.APROVACOES else "sem_importantes"


def importantes_pedindo_mudanca(state: graph.State) -> list:
    """Os achados importantes da última revisão, quando o veredito dela é "mudar"."""
    c = state.get("critique") or {}
    if c.get("verdict") != "mudar":
        return []
    return [f for f in c.get("findings") or [] if f.get("gravidade") == "importante"]


def critique_text(c: dict, importantes: bool = False) -> str:
    """Os achados do Revisor como falhas para o Fixer."""
    lines = [f"O Revisor (outro agente, que leu o diff) bloqueou a mudança: {c.get('summary') or ''}".strip()]
    # Só os bloqueantes: com a régua fixa, os outros não voltam a bloquear, e a lista inteira alongava o Fixer
    # (de 12 a 39 min por rodada no DW3).
    resto = 0
    vale = ("bloqueante", "importante") if importantes else ("bloqueante",)
    for f in c.get("findings") or []:
        if f.get("gravidade") not in vale:
            resto += 1
            continue
        where = f.get("arquivo") or "?"
        if f.get("linha"):
            where += f":{f['linha']}"
        lines.append(f"- {where}: {f.get('texto')}" + (f" (canal #{f['canal']})" if f.get("canal") else ""))
    if resto:
        lines.append(f"(Mais {resto} achado(s) não bloqueante(s) ficam no painel: não são desta rodada.)")
    canal = any(f.get("canal") for f in c.get("findings") or [])
    from .canal import PEDIDO_AO_FIXER
    lines.append("\nCorrija só os " + ("achados" if importantes else "bloqueantes") + " acima, sem mexer no resto do item. " + (
        PEDIDO_AO_FIXER if canal else "Se discordar de um, explique no resumo."))
    return "\n".join(lines)


def score(state: graph.State) -> graph.State:
    """Score de confiança v0. Fica no control plane: é parte do que o VVBuilder vende."""
    job = graph.job_of(state)
    s, why = 100, []
    weights = {"contract_lint": 25, "tests": 25, "contract_run": 30}
    for name, g in state["gates"].get("gates", {}).items():
        if not g.get("ok"):
            s -= weights.get(name, 20)
            why.append(f"-{weights.get(name, 20)} gate {name} falhou")
    if state.get("fixes"):
        s -= 7 * state["fixes"]
        why.append(f"-{7 * state['fixes']} {state['fixes']} rodada(s) de correção")
    ev = state.get("evidence", {})
    if ev.get("lines", 0) > 400:
        s -= 10
        why.append("-10 mudança grande (> 400 linhas)")
    if ev.get("files") and not ev.get("contractChanged"):
        s -= 10
        why.append("-10 código mudou sem o contrato no VVPost acompanhar")
    if state.get("gate_files"):
        s -= 20
        why.append(f"-20 o agente tentou mudar os gates ({', '.join(state['gate_files'])}; revertido)")
    if not ev.get("docs"):
        s -= 5
        why.append("-5 documentação não gerada")
    c = state.get("critique") or {}
    if graph.blocking_findings(state):
        s -= 25
        why.append(f"-25 o Revisor deixou {len(graph.blocking_findings(state))} achado(s) bloqueante(s) sem correção")
    elif c.get("error"):
        s -= 10
        why.append("-10 o Revisor não rodou")
    else:
        important = sum(1 for f in c.get("findings") or [] if f.get("gravidade") == "importante")
        if important:
            s -= min(15, 5 * important)
            why.append(f"-{min(15, 5 * important)} {important} achado(s) importante(s) do Revisor")
    s = max(0, min(100, s))
    db.set_job(job["id"], score=s)
    db.merge_result(job["id"], {"score_breakdown": why})
    db.event(job["id"], "info", f"Score de confiança: {s}" + (f" ({'; '.join(why)})" if why else " (todos os gates passaram de primeira)"))
    return {"score": s, "score_breakdown": why}


def review(state: graph.State) -> graph.State:
    job = graph.job_of(state)
    threshold = int(esteira.regras(job["repo"])["auto_approve_score"])
    ticket = (db.one("SELECT ticket FROM jobs WHERE id = %s", job["id"]) or {}).get("ticket") or {}
    if ticket.get("kind") == "benchmark":
        # Benchmark: ninguém revisa. A entrega vai para o repositório do caso, e o teste oculto decide se acertou.
        db.event(job["id"], "info", f"Benchmark: sem revisão humana (score {state['score']}); a entrega segue para o teste oculto.")
        return {"approval": {"approved": True, "by": "benchmark"}}
    if (outro := graph.pr_de_outra_pessoa(job, ticket)) is not None:
        return {"superseded": outro}
    if visto := graph.visual_inconclusiva(state.get("critique") or {}):
        # Sempre à vista de quem aprova, mesmo quando outro motivo já segura o job (vídeo, job 566: o MCP de visão deu
        # timeout em todos os quadros e os PNGs com o texto invertido passaram como "visual aprovada").
        db.event(job["id"], "warn", f"Conferência visual inconclusiva: {visto}. A imagem não foi vista: confira os quadros antes de aprovar.")
    if state.get("human_review"):
        db.event(job["id"], "info", "Sem aprovação automática: uma pessoa pediu mudança na revisão anterior.")
    elif state.get("gate_files"):
        db.event(job["id"], "info", "Sem aprovação automática: o agente tentou mudar os gates (revertido).")
    elif graph.blocking_findings(state) or (state.get("critique") or {}).get("error"):
        db.event(job["id"], "info", "Sem aprovação automática: " + ("o Revisor deixou achados bloqueantes." if graph.blocking_findings(state) else "o Revisor não rodou."))
    elif ((state.get("critique") or {}).get("auditoria") or {}).get("error"):
        db.event(job["id"], "info", "Sem aprovação automática: a auditoria da prova não rodou (esteira nova criterio_auditado).")
    elif esteira_nova.ligada(ticket, "visual_fechada") and (porque := graph.visual_inconclusiva(state.get("critique") or {})):
        # A conferência visual falha fechada: sem ver a imagem, o Revisor não aprova o que o critério pede na tela.
        db.event(job["id"], "info", f"Sem aprovação automática: conferência visual inconclusiva, {porque}. Uma pessoa confere "
                 f"os quadros no painel (score {state['score']}).")
    elif (porque := graph.aprovado_por_delegacao(job, ticket, state)):
        return {"approval": {"approved": True, "by": porque}}
    elif job["require_approval"] and ticket.get("kind") == "projeto" and ticket.get("fase") in ("execucao", "conflito"):
        # Segurado pelo gerente (POST /api/jobs/{id}/segurar) ou pelo item ("revisao_humana" no backlog): uma pessoa
        # aprova ou pede mudança no painel antes do PR entrar.
        db.event(job["id"], "info", f"Sem aprovação automática: o job está segurado para revisão humana (score {state['score']}).")
    elif (regra := graph.aprovacao_automatica(ticket)) == "nunca":
        db.event(job["id"], "info", f"Sem aprovação automática: o projeto #{ticket.get('projeto')} pede revisão humana em todo "
                 f"item (aprovacao_automatica nunca; score {state['score']}).")
    elif regra == "sem_importantes" and (imp := graph.importantes_pedindo_mudanca(state)):
        db.event(job["id"], "info", f"Sem aprovação automática: o Revisor ainda pede mudança com {len(imp)} achado(s) "
                 "importante(s) depois da rodada de correção (aprovacao_automatica sem_importantes): uma pessoa decide.")
    elif regra:
        # Item do backlog de um projeto (projetos.py), ou a resolução do conflito do PR dele: gates e Revisor decidem, sem
        # o score mínimo das regras. A resolução ficava esperando uma pessoa no painel, e o item, "rodando" sem prazo.
        db.event(job["id"], "info", f"Aprovado pelo projeto #{ticket.get('projeto')}: gates passaram e o Revisor não bloqueou (score {state['score']}).")
        return {"approval": {"approved": True, "by": f"projeto #{ticket.get('projeto')}"}}
    elif not job["require_approval"] and state["score"] >= threshold:
        db.event(job["id"], "info", f"Aprovado automaticamente (score {state['score']} ≥ {threshold}).")
        return {"approval": {"approved": True, "by": "automático"}}
    db.set_job(job["id"], status="awaiting_approval", current_step="review")
    db.event(job["id"], "step", "review: aguardando aprovação humana no painel", "review")
    decision = graph.interrupt({"score": state["score"], "gates_ok": state["gates"].get("ok")})
    if decision.get("changes") and not decision.get("approved"):
        # A nota geral e as notas na linha do diff (notas_diff.py), pelo canal quando ligado.
        return notas_diff.pedido_de_mudanca(job, ticket, decision, state)
    db.event(job["id"], "info", f"{'Aprovado' if decision.get('approved') else 'Recusado'} por {decision.get('by', '?')}" + (f": {decision['note']}" if decision.get("note") else ""))
    return {"approval": decision}


def aprovado_por_delegacao(job: dict, ticket: dict, state: graph.State) -> str | None:
    """Esteira nova delegacao, ação aprovar_com_revisor: o job que esperaria uma pessoa só porque o gerente o segurou
    (POST /api/jobs/{id}/segurar; não o "revisao_humana" do item, que é o dono pedindo) entra quando o Revisor aprovou.
    Chega aqui sem bloqueante, com o Revisor rodado e sem visão inconclusiva (os ramos de cima), e a regra "nunca" do
    projeto segue valendo. Devolve quem aprovou, ou None."""
    if not job["require_approval"] or ticket.get("kind") != "projeto" or ticket.get("fase") not in ("execucao", "conflito"):
        return None
    if (regua.item_do_job(ticket) or {}).get("revisao_humana") or graph.aprovacao_automatica(ticket) == "nunca":
        return None
    if (state.get("critique") or {}).get("verdict") != "aprovar" or not delegacao.do_ticket(ticket, "aprovar_com_revisor"):
        return None
    delegacao.registrar(int(ticket["projeto"]), "aprovar_com_revisor", ticket.get("item"), f"job #{job['id']} segurado", "esteira")
    db.event(job["id"], "info", f"Aprovado pela delegação do projeto #{ticket['projeto']} (aprovar_com_revisor): o Revisor "
             f"aprovou sem bloqueante, e o job só esperava uma pessoa por estar segurado (score {state['score']}).")
    return f"delegação do projeto #{ticket['projeto']}"


def pr_de_outra_pessoa(job: dict, ticket: dict) -> dict | None:
    """Um PR aberto por uma pessoa (não um bot nem o app do VVBuilder) que fecha a mesma issue do GitHub: a mudança já
    está com ela, e o job para sem abrir um PR duplicado. Falha na consulta não para o job."""
    if ticket.get("kind") != "github_issues":
        return None
    repo = db.one("SELECT connection_id, full_name FROM repos WHERE name = %s AND kind = 'github'", job["repo"])
    if not repo or not repo.get("connection_id"):
        return None
    try:
        return github.pr_que_fecha(repo["connection_id"], repo["full_name"], int(str(ticket.get("external_id") or "").lstrip("#")))
    except (github.GitHubError, ValueError) as e:
        db.log("tickets", f"job #{job['id']}: não conferiu PRs de outras pessoas: {e}", "warn")
        return None


def after_review(state: graph.State) -> str:
    if state.get("superseded"):
        return "superseded"
    # Nem aprovação humana entrega com gate falhando: só o que passou em todos os gates vira PR.
    if not state["gates"].get("ok"):
        return "gates_failed"
    if state.get("human_changes"):
        return "fix"
    return "deliver" if state.get("approval", {}).get("approved") else "rejected"
