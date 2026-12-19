"""O despacho dos passos do grafo para os workers: o que vai no pedido de cada passo (memória, guarda, notas, rota), a espera da cota e a espera do resultado."""

from __future__ import annotations

import time

from . import budget, cotas, db, limites, parada, esteira, esteira_nova, estimadores, graph, mecanismos, memory, notas_gerente, override, registro, replicas, roteador, teto_turnos, trem


MEMORY_STEPS = ("plan", "code", "fix", "critique")
# Os passos de agente que rodam com a guarda contra o agente em círculo (worker/guarda.py).
GUARDA_STEPS = ("plan", "code", "fix", "critique", "analyze", "conversa")
# Os passos de agente que recebem a nota do gerente (notas_gerente.py).
NOTAS_STEPS = ("plan", "code", "fix", "critique", "analyze")


# Quantas vezes um passo roteado tenta outro candidato quando o provedor recusa (cota ou chave).
ROTEADOR_TENTATIVAS = 3


# A cota esgotada sem modelo de reserva (pedido do DW3, 03/11: sem saldo na DeepSeek, cada passo caía na hora e o projeto
# abria outra execução do item, até o teto de tentativas): o passo espera o provedor voltar (o teste periódico da chave
# no worker, ou a chave nova colada no painel, tira a cota de cotas.ativas)
# e roda de novo com a chave <key>-c2, <key>-c3, no mesmo job: sem execução nova nem tentativa do item. Olha de
# COTA_ESPERA_S em COTA_ESPERA_S; passado COTA_ESPERA_MAX_S (0: sem limite), o passo falha com a cota (falha da máquina).
COTA_ESPERA_S = 60.0
COTA_ESPERA_MAX_S = 86400.0


def espelhar_passagem(job: dict, key: str, r: object) -> None:
    """A passagem do Coder e do Fixer vai para o canal do job (canal.py, fase 5), de onde o pedido seguinte a lê."""
    if not isinstance(r, dict) or not r.get("passagem"):
        return
    try:
        from . import canal
        canal.espelhar_passagem(job["id"], key, str(r["passagem"]))
    except Exception as e:  # noqa: BLE001 - sem o canal, a passagem segue pelo estado do grafo
        db.log("canal", f"job #{job['id']}: passagem de {key} não copiada para o canal: {e}", "warn")


def dispatch(job: dict, key: str, step: str, extra: dict | None = None, timeout_s: int = graph.STEP_TIMEOUT_S,
             nivel: tuple[str, str] | None = None) -> dict:
    """O passo (_dispatch_rota); quando o provedor recusa por cota e o job não tem para onde ir (modelo fixo), espera a
    cota voltar e roda de novo (esperar_cota)."""
    n, t = 1, 0
    while True:
        k = key if n == 1 else f"{key}-c{n}"
        k = k if t == 0 else f"{k}-t{t}"
        try:
            r = graph._dispatch_rota(job, k, step, extra, timeout_s, nivel)
            espelhar_passagem(job, k, r)
            return r
        except teto_turnos.TetoDeTurnos as e:
            # O passo bateu no teto de turnos: roda de novo, com o fator já maior, a partir do que ficou no repositório,
            # até teto_turnos.RETOMADAS vezes; depois, o job para pelo teto como antes (budget.step_failed).
            if t >= teto_turnos.RETOMADAS:
                budget.step_failed(job["id"], e.key, e.error)
                raise graph.Cancelled(e.key)
            t += 1
            extra = dict(extra or {})
            if isinstance(extra.get("prompt"), str) and teto_turnos.NOTA not in extra["prompt"]:
                extra["prompt"] = f"{extra['prompt']}\n\n{teto_turnos.NOTA}\n"
            extra["resume"] = None
            db.event(job["id"], "warn", f"{e.key}: {e.error}. O passo roda de novo com um teto maior ({t} de "
                     f"{teto_turnos.RETOMADAS}), a partir do que já mudou no repositório.", e.key)
            continue
        except graph.StepFailed as e:
            c = cotas.do_erro(str(e))
            if not c or job.get("agent") == roteador.AUTO:
                raise
            n += 1
            # O job retomado (reinício do orquestrador) que já tinha passado da espera não espera de novo.
            if not db.one("SELECT 1 FROM tasks WHERE job_id = %s AND key = %s", job["id"], f"{key}-c{n}"):
                graph.esperar_cota(job, k, c[0], str(e))


def esperar_cota(job: dict, key: str, prov: str, erro: str) -> None:
    inicio = time.time()
    # O provedor que disse quando volta (limites.py): a espera vai até essa hora, mesmo além de COTA_ESPERA_MAX_S.
    volta = limites.volta(prov)
    maximo = limites.espera_max(volta, graph.COTA_ESPERA_MAX_S)
    db.merge_result(job["id"], {"esperando_cota": {"provedor": prov, "passo": key,
                                                   "desde": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                                   **({"volta": volta.isoformat()} if volta else {})}})
    db.event(job["id"], "warn", f"{key}: a cota de {prov} acabou e o passo não tem modelo de reserva: ele espera a cota "
             + (f"voltar às {volta:%H:%M} UTC de {volta:%d/%m}, a hora que o provedor deu" if volta else "voltar")
             + " (recarregue o saldo ou cole outra chave em Regras), sem abrir outra execução nem gastar tentativa.", key)
    try:
        while True:
            if (db.one("SELECT status FROM jobs WHERE id = %s", job["id"]) or {}).get("status") == "cancelled" or replicas.lost(job["id"]):
                raise graph.Cancelled(key)
            if volta is None and (volta := limites.volta(prov)):
                # A leitura chegou depois da recusa (o heartbeat): a marca e a espera passam a ir até o reset.
                cotas.definir_volta(prov, volta)
                maximo = limites.espera_max(volta, graph.COTA_ESPERA_MAX_S)
                db.event(job["id"], "info", f"{key}: o provedor diz que a cota de {prov} volta às {volta:%H:%M} UTC de {volta:%d/%m}.", key)
            if prov not in roteador.sem_cota():
                db.event(job["id"], "info", f"{key}: a cota de {prov} voltou; o passo roda de novo.", key)
                return
            if maximo and time.time() - inicio > maximo:
                raise graph.StepFailed(f"{key}: {erro.split(': ', 1)[-1]} (esperou {int(maximo // 3600)} h a cota voltar)")
            time.sleep(graph.COTA_ESPERA_S)
    finally:
        db.q("UPDATE jobs SET result = result - 'esperando_cota' WHERE id = %s", job["id"])


def _dispatch_rota(job: dict, key: str, step: str, extra: dict | None = None, timeout_s: int = graph.STEP_TIMEOUT_S,
                   nivel: tuple[str, str] | None = None) -> dict:
    """Põe o passo na fila (uma vez por chave) e espera o worker terminar. Job com o agente "auto": o roteador escolhe
    a CLI e o modelo do passo pelo nível (nivel: (nível, motivo); sem ele, o padrão do passo) e, se o provedor recusa,
    o passo roda de novo no próximo candidato, com a chave <key>-r2, <key>-r3. O resultado traz a "rota" escolhida."""
    extra = dict(extra or {})
    from . import esteira_visual
    job, extra = esteira_visual.configurar(job, key, step, extra)
    # O Fixer continua a sessão do passo anterior só se for a mesma CLI.
    resume_agent = extra.pop("resume_agent", None)
    if job.get("agent") != roteador.AUTO or step not in roteador.PASSOS:
        return graph._dispatch(job, key, step, extra, timeout_s)
    nivel_, motivo = nivel or (roteador.NIVEL_DO_PASSO.get(step, "media"), f"padrão do passo {step}")
    row = db.one("SELECT result, ticket FROM jobs WHERE id = %s", job["id"]) or {}
    result = row.get("result") or {}
    gravadas = result.get("rotas") or {}
    # A etapa do passo (roteador.etapas): a conversa que responde uma pergunta do canal roda na etapa do papel perguntado.
    etapa = roteador.etapa(key)
    if etapa == "conversa" and (papel := ((row.get("ticket") or {}).get("canal_resposta") or {}).get("papel")):
        etapa = roteador.ETAPA_DO_PAPEL.get(papel, etapa)
    # A conta que o provedor já recusou neste job (cota, chave) não volta nos passos seguintes.
    recusados: set = roteador.recusados(result)
    for n in range(1, graph.ROTEADOR_TENTATIVAS + 1):
        k = key if n == 1 else f"{key}-r{n}"
        rota = gravadas.get(k) if db.one("SELECT 1 FROM tasks WHERE job_id = %s AND key = %s", job["id"], k) else None
        if rota is None:
            try:
                rota = roteador.escolher(job, nivel_, motivo, recusados=recusados, etapa=etapa, chave=k)
            except roteador.SemCandidato as e:
                db.event(job["id"], "error", f"{k}: {e}", k)
                raise graph.StepFailed(f"{k}: {e}")
            roteador.registrar(job["id"], k, rota)
        sent = extra
        if extra.get("resume") and resume_agent and resume_agent != rota["agent"]:
            sent = {**extra, "resume": None}
        try:
            return {**graph._dispatch(job, k, step, sent, timeout_s, rota), "rota": rota}
        except graph.StepFailed as e:
            erro = str(e).split(": ", 1)[-1]
            if not roteador.recusa_do_provedor(erro) or n == graph.ROTEADOR_TENTATIVAS:
                raise
            recusados.add(roteador.recusar(job["id"], rota, erro))
            porque = "o modelo não existe lá" if roteador.recusa_do_modelo(erro) else "cota ou chave"
            db.event(job["id"], "info", f"{k}: o provedor de {rota['agent']} recusou ({porque}); o roteador tenta o próximo candidato", k)
    raise AssertionError("inalcançável")


def com_provas(job: dict, ticket: dict, key: str, extra: dict) -> dict:
    """Esteira nova memoria_itens: as provas parecidas que o projeto já aprovou (provas.py) no prompt do Planner e do discover."""
    from . import provas, regua
    try:
        texto, itens = provas.bloco(int(ticket["projeto"]), regua.item_do_job(ticket) or {"id": ticket.get("item")})
    except Exception as e:  # a memória ajuda, mas não segura o plano
        db.log("projetos", f"job #{job['id']}: as provas parecidas não foram consultadas: {e}", "warn")
        return extra
    if not texto:
        return extra
    db.event(job["id"], "info", f"{key}: como o projeto já provou critérios parecidos (itens {', '.join(itens)}) no prompt.", key)
    return {**extra, "prompt": f"{extra['prompt']}\n\n{texto}\n"}


def extra_do_passo(job: dict, ticket: dict, key: str, step: str, extra: dict, rota: dict | None = None,
                   nova: bool = True) -> tuple[dict, dict]:
    """O modelo e o que vai no payload do passo além do pedido do nó: o perfil da esteira, o teto de gasto (só no passo
    novo, nova), a memória, as notas do gerente, o projeto, o cache dos gates e o envelope da guarda. O Revisor em
    paralelo com os gates (gates) usa o mesmo, com o passo critique, dentro do payload dos gates."""
    # O agente da esteira (esteira.yaml): modelo e persona, quando a CLI do job é a dele.
    model, extra = esteira.aplicar_perfil(job, step, extra or {})
    # Job do benchmark (benchmark.py): o modelo é o da combinação; o Revisor segue as regras.
    # Job de projeto (projetos.py): o modelo do projeto, também no Revisor (o modo de investigação é dele inteiro).
    if ticket.get("kind") == "benchmark" and ticket.get("model") and step != "critique":
        model = {"model": ticket["model"]}
    # O Proponente do autoajuste (autoajuste_proponente.py): o modelo pedido no POST.
    if ticket.get("kind") == "autoajuste" and ticket.get("model"):
        model = {"model": ticket["model"]}
    if ticket.get("kind") == "projeto" and ticket.get("model"):
        model = {"model": ticket["model"]}
    if ticket.get("kind") == "projeto":
        from . import projetos
        if step in projetos.PASSOS_DO_MODELO_DO_ITEM and (mi := projetos.modelo_do_item(ticket.get("projeto"), ticket.get("item"))):
            model = {"model": mi}  # o "modelo" do item no backlog
    # Duas rodadas do Fixer sem avanço (esteira nova escalar_modelo, grafo_escalar.py): o modelo forte nesta rodada.
    if "_modelo_escalado" in extra:
        forte, extra = extra["_modelo_escalado"], {k: v for k, v in extra.items() if k != "_modelo_escalado"}
        if step == "fix" and forte:
            model = {"model": forte}
    if rota:
        # O esforço da rota (roteador, W4) vai em job.esforco, como o da frente; o override passa por cima.
        model = {"agent": rota["agent"], "model": rota.get("model"), **{k: rota[k] for k in ("conta", "esforco") if rota.get(k)}}
    # A escolha da pessoa nesta frente (o seletor do chat, override.py) vale por cima da regra, menos no Revisor.
    model = override.aplicar(model, ticket, step, job.get("agent"))
    # Passo de agente: o teto de gasto e o botão de parar decidem se ele sai para a fila (budget.py). Passo que já está
    # na fila ou terminou (o job retomado refaz o nó) não passa de novo pelo teto.
    # A chave de cada mecanismo (mecanismos.py): as regras e, no benchmark, os da rodada.
    mec = mecanismos.do_job(job, ticket)
    # O prompt próprio do Coder no lugar do da CLI (esteira.sistema_padrao), pela CLI final do passo (a rota e a escolha da
    # pessoa já valeram acima).
    extra = esteira.sistema_padrao(job, step, model.get("agent") or job.get("agent"), extra, mec.get("sistema_coder", True))
    if nova:
        try:
            extra = {**extra, **budget.check(job, key, step)}
        except budget.Stopped:
            raise graph.Cancelled(key)
        if extra.get("turnos_estimados") and isinstance(extra.get("limits"), dict):
            # A estimativa do plano (ou do item do projeto) escolhe o teto de turnos do Coder.
            antes = int(extra["limits"].get("max_turns") or 80)
            teto = graph.teto_por_estimativa(int(extra["turnos_estimados"]), antes)
            extra = {**extra, "limits": {**extra["limits"], "max_turns": teto}}
            db.event(job["id"], "info", f"{key}: teto de {teto} turnos pela estimativa de {extra['turnos_estimados']} do plano (padrão {antes})", key)
        if isinstance(extra.get("limits"), dict) and isinstance(extra["limits"].get("max_turns"), int):
            # Em sombra: o teto que o quantil dos turnos medidos daria (p95 × 1,3, registro.py), ao lado do de hoje.
            q = estimadores.teto_turnos(model.get("agent") or job.get("agent"), model.get("model"), step.split("-", 1)[0],
                                        registro.faixa_plano(extra.get("turnos_estimados")))
            if q:
                db.event(job["id"], "info", f"{key}: o quantil daria um teto de {q['valor']} turnos (p{round(q['q'] * 100)} × {q['fator']} "
                         f"em {q['chave']}, peso {q['peso']}); vale o de hoje, {extra['limits']['max_turns']} (sombra)", key)
        if isinstance(extra.get("limits"), dict) or isinstance(extra.get("revisor_leve_turnos"), int):
            # O fator que o teto de turnos aprendeu para este agente e modelo (teto_turnos.py). Vale também para o teto
            # próprio do Revisor leve: no vídeo (job 530, 10/11) o fator do MiniMax chegou a 4 e a revisão enxuta seguia
            # parando nos 12 turnos dela, nas 3 tentativas.
            limits, f = teto_turnos.aplicar(extra.get("limits") or {}, model.get("agent") or job.get("agent"), model.get("model"), step)
            if f > 1:
                extra = {**extra, **({"limits": limits} if isinstance(extra.get("limits"), dict) else {}),
                         **({"revisor_leve_turnos": teto_turnos.vezes(extra["revisor_leve_turnos"], f)}
                            if isinstance(extra.get("revisor_leve_turnos"), int) else {})}
                tetos = ([f"{limits['max_turns']} turnos"] if limits.get("max_turns") else []) + \
                    ([f"{extra['revisor_leve_turnos']} na revisão leve"] if "revisor_leve_turnos" in extra else [])
                db.event(job["id"], "info", f"{key}: teto de {' e '.join(tetos)} com o fator {f:.2f} que este modelo "
                         "aprendeu (teto_turnos)", key)
        # O que os jobs anteriores deste repositório ensinaram (memory.py), filtrado pela área onde o job mexe (os caminhos
        # da issue, do plano e do diff que já existem). Vai antes da parte do job, com o que muda pouco entre os jobs.
        if step in graph.MEMORY_STEPS and isinstance(extra.get("prompt"), str) and (learned := memory.block(job["repo"], memory.job_paths(job), mec.get("fatos", True))):
            extra = {**extra, "prompt": graph.before_job(extra["prompt"], learned)}
        # Os jobs encerrados mais parecidos com a issue vão para quem decide o que mudar: o Planner, ou o Coder sem plano
        # (mecanismo "similares": o braço do benchmark sem eles mede o que valem).
        if mec.get("similares", True) and isinstance(extra.get("prompt"), str) and (step == "plan" or (step == "code" and graph.plan_step(job) == "nunca")):
            try:
                text, ids = memory.similar_block(job)
            except Exception as e:
                text, ids = "", []
                db.log("memory", f"job #{job['id']}: jobs parecidos não consultados: {e}", "warn")
            if text:
                extra = {**extra, "prompt": f"{extra['prompt']}\n\n{text}\n"}
                db.event(job["id"], "info", "Jobs parecidos no prompt: " + ", ".join(f"#{i}" for i in ids), key)
        # Os arquivos prováveis pelo índice próprio do projeto (contexto/indice.py), para o mesmo par de passos.
        if mec.get("indice") and isinstance(extra.get("prompt"), str) and (step == "plan" or (step == "code" and graph.plan_step(job) == "nunca")):
            try:
                from .contexto import indice
                if texto := indice.bloco(indice.do_repo(job["repo"]).buscar(job.get("issue") or "")):
                    extra = {**extra, "prompt": f"{extra['prompt']}\n\n{texto}\n"}
            except Exception as e:
                db.log("indice", f"job #{job['id']}: índice não consultado: {e}", "warn")
    # O canal do job (canal.py, decisão 2): o que os outros passos e as pessoas escreveram desde o último passo deste papel.
    if mec.get("canal") and nova and step in budget.AGENT_STEPS and isinstance(extra.get("prompt"), str):
        try:
            from . import canal
            if texto := canal.bloco(job["id"], step):
                extra = {**extra, "prompt": f"{extra['prompt']}\n\n{texto}\n"}
        except Exception as e:
            db.log("canal", f"job #{job['id']}: canal não lido para o prompt: {e}", "warn")
    extra = {**(extra or {}), "mecanismos": mec}
    # Onde cada MCP roda e de que repositório ele sai, pelas medidas da ponte (nucleo_mcp.py).
    from . import nucleo_mcp
    if lugares := nucleo_mcp.lugares():
        extra["mcp_lugares"] = lugares
    if fora := nucleo_mcp.desligados(job.get("repo")):
        extra["mcp_desligados"] = fora
    if (nova and step == "plan" and not key.startswith("plan-criterio") and isinstance(extra.get("prompt"), str)
            and ticket.get("kind") == "projeto" and ticket.get("item") and esteira_nova.ligada(ticket, "memoria_itens")):
        extra = graph.com_provas(job, ticket, key, extra)
    if (step in graph.NOTAS_STEPS and isinstance(extra.get("prompt"), str) and ticket.get("kind") == "projeto"
            and ticket.get("item") and esteira_nova.ligada(ticket, "fatos_projeto")):
        # Esteira nova fatos_projeto: o que o projeto já mediu ou descartou, em todo passo de agente do item (fatos.py).
        from . import fatos
        extra = fatos.com_fatos(job, ticket, key, extra)
    if step in ("plan", "code", "fix") and esteira_nova.ligada(ticket, "explorador"):
        # Esteira nova explorador: o MCP oraculo ganha a ferramenta explorar (o emulador do kit de PS1, que estende a ferramenta re), e o portão
        # só deixa este job chegar à rota dela.
        extra["explorador"] = True
    if esteira_nova.ligada(ticket, "regulador"):
        # Esteira nova regulador: o ajuste de CPUs do worker (ajuste.py) aplica a recomendação neste job, dentro da faixa
        # do dono e do teto global do worker, em vez de só observar.
        extra["ajuste"] = "aplicar"
    if step in graph.NOTAS_STEPS:
        # A nota do gerente (notas_gerente.py): quem acompanha o job orienta o próximo passo de agente.
        try:
            if notas := notas_gerente.do_job(job["id"]):
                extra["notas_gerente"] = notas
            if esteira_nova.ligada(ticket, "nota_viva"):
                # A nota que chega com o passo rodando vai à sessão viva do agente (worker nota_viva.py).
                extra["nota_viva"] = True
        except Exception as e:  # a nota ajuda, mas não segura o passo
            db.log("notas", f"job #{job['id']}: notas do gerente não lidas: {e}", "warn")
    if ticket.get("kind") == "projeto":
        # Só o job de planejamento cria os gates que ainda não existem (o worker reverte os outros, steps.restore_gate_files).
        extra["projeto"] = {"id": ticket.get("projeto"), "fase": ticket.get("fase")}
        if ticket.get("item"):
            # O caderno do item (worker/vvbuilder_worker/caderno.py) passa de uma tentativa para a próxima; as notas (só
            # elas) vêm do último job do item que as mandou, para a tentativa que cair em outro worker.
            # O pedaço de um item dividido (esteira nova dividir) usa o caderno do item de que saiu.
            extra["projeto"]["item"] = ticket.get("caderno") or ticket["item"]
            if notas := graph.notas_do_item(ticket.get("projeto"), extra["projeto"]["item"]):
                extra["projeto"]["notas"], extra["projeto"]["notas_em"] = notas
        # O que o gerente liberou para o projeto (faltantes.py): o worker liga o repositório em /entrada/repos e o prompt diz o
        # que há; o que o item deixa no git (produz) vai ao Revisor como o escopo.
        if ticket.get("recursos"):
            extra["recursos"] = ticket["recursos"]
        if ticket.get("produz") and step in ("critique", "code", "fix"):
            extra["produz"] = ticket["produz"]
        # A visão do projeto (worker/vvbuilder_worker/visao.py): liga o MCP visao e diz o modelo dela.
        pv = db.one("SELECT modelo_visao, visao_max, cache_gates FROM projetos WHERE id = %s", ticket.get("projeto")) or {}
        if pv.get("modelo_visao"):
            extra["projeto"]["modelo_visao"] = pv["modelo_visao"]
            if pv.get("visao_max"):
                extra["projeto"]["visao_max"] = pv["visao_max"]
    else:
        pv = {}
    resolver = ticket.get("resolver_conflito") if ticket.get("kind") == "projeto" else None
    if resolver and step in ("code", "critique"):
        # Resolução de conflito de um item de projeto (projetos.a_resolver): o Coder sem marcador não roda, e o Revisor lê
        # só os arquivos que os dois lados mudaram.
        extra["so_conflito"] = True
        if graph.ARQUIVOS_DO_GERENTE is not None:
            # O que o worker resolve sem agente, com a versão da principal (worker/vvbuilder_worker/conflito_gerente.py).
            extra["arquivos_do_gerente"] = graph.ARQUIVOS_DO_GERENTE
    if step == "gates":
        # O cache dos testes (worker/vvbuilder_worker/cache_gates.py): o do projeto, senão o do repositório.
        ligado = pv.get("cache_gates") if pv.get("cache_gates") is not None else esteira.regras(job["repo"]).get("gate_cache")
        if ligado:
            extra["cache_gates"] = graph.modo_do_cache(job, ticket, key)
        # As vagas dos grupos pesados (test.grupos[].maximo_no_worker) da principal: a branch antiga, de antes do limite,
        # rodava o grupo sem ele (DW3, 04/11: três resto-recomp juntos em 12 CPUs, e os três passaram dos 1800 s).
        if vagas := graph.vagas_da_principal(job["repo"]):
            extra["vagas_da_principal"] = vagas
        if esteira_nova.ligada(ticket, "smoke_antes"):
            # A evidência barata antes da suíte (o smoke do vvbuilder.json, worker steps.smoke_do_gate).
            extra["smoke_antes"] = True
            from . import projetos
            # O do backlog de agora, não a cópia da criação do job: o smoke que entrou depois vale já na próxima rodada.
            sm = projetos.smoke_do_backlog(ticket) if ticket.get("kind") == "projeto" else ticket.get("smoke_item")
            if isinstance(sm, dict):
                extra["smoke_item"] = sm
        if trem.gates_sem_lote(ticket):
            extra["trem"] = True  # os grupos "lote" do vvbuilder.json ficam para o trem de merge (trem.py)
    # Mecanismo compactar (compactar.py): o Fixer começa sessão nova quando a anterior passou do limite ou o modelo mudou.
    if nova and step == "fix" and mec.get("compactar") and extra.get("resume"):
        from . import compactar
        extra = compactar.aplicar(job, key, extra, model.get("model"))
    # D14 em sombra (sessao.py): o que o aprendiz escolheria entre retomar e começar nova, ao lado do compactar.
    if nova and step == "fix":
        from . import sessao
        sessao.sombra(job, key, extra)
    # As ferramentas que o registro mostra em uso neste passo (mecanismos.evidencia), para o worker cortar as do papel.
    if mec.get("ferramentas_evidencia"):
        try:
            if (lista := mecanismos.evidencia(job["repo"], step)) is not None:
                extra["ferramentas_evidencia"] = lista
        except Exception as e:
            db.log("ferramentas", f"job #{job['id']}: evidência não calculada: {e}", "warn")
    # As regras de ferramentas da etapa (esteira.yaml, desenvolver.ferramentas): o worker monta com elas o --tools do MCP do
    # VVPost, e a fila do relay confere cada ação do chat contra elas (relay_regras.py). Sem regra, a chave não vai.
    if step in graph.GUARDA_STEPS and (regra := ferramentas_do_passo(job, key, step)):
        extra["ferramentas"] = regra
    # O modelo do resumo da execução (esteira.yaml, desenvolver.relay_resumo): a fila do relay o grava na tarefa quando o kit
    # publica o passo e preenche o resumo_md das respostas ao chat com ele (relay_resumo.py). Sem modelo, vale o padrão.
    if step in graph.GUARDA_STEPS and (modelo := resumo_do_passo(job)):
        extra["relay_resumo"] = modelo
    # O envelope da guarda contra o agente em círculo (mecanismos.envelope): o que os jobs entregues deste passo fizeram.
    if mec.get("guarda") and step in graph.GUARDA_STEPS:
        try:
            extra["guarda"] = mecanismos.envelope(job["repo"], step)
        except Exception as e:
            db.log("guarda", f"job #{job['id']}: envelope não calculado: {e}", "warn")
    # O modo só documentação (modo_doc.py): o escopo no fim do prompt de cada passo de agente.
    from . import modo_doc
    from . import esteira_visual
    if modo_doc.ligado(ticket) and any((extra.get("visual_etapa") or {}).get(k) for k in ("executar", "arquivo")):
        raise graph.StepFailed("Documentação exclusiva não admite operações ou arquivos do worker.")
    esteira_visual.preparar(extra)
    extra = modo_doc.com_escopo(ticket, step, extra)
    return model, extra


def ferramentas_do_passo(job: dict, key: str, step: str) -> dict | None:
    """A regra efetiva de ferramentas do passo (relay_regras.regra_efetiva) pelas regras do repositório; None sem regra.
    O passo spec roda como step code com a chave spec: a etapa sai da chave."""
    from . import relay_regras
    try:
        return relay_regras.regra_efetiva(esteira.regras(job.get("repo")).get("ferramentas"), relay_regras.etapa(key, step))
    except Exception as e:  # noqa: BLE001 - sem as regras lidas, o passo segue com a tabela de cada papel
        db.log("ferramentas", f"job #{job.get('id')}: regras de ferramentas não lidas: {e}", "warn")
        return None


def resumo_do_passo(job: dict) -> str | None:
    """O modelo do resumo da execução do relay (desenvolver.relay_resumo) pelas regras do repositório; None sem modelo."""
    try:
        modelo = esteira.regras(job.get("repo")).get("relay_resumo")
    except Exception as e:  # noqa: BLE001 - sem as regras lidas, o resumo usa o modelo padrão
        db.log("relay", f"job #{job.get('id')}: modelo do resumo não lido: {e}", "warn")
        return None
    return modelo if isinstance(modelo, str) and modelo.strip() else None


def modo_do_cache(job: dict, ticket: dict, key: str) -> str:
    """O modo do cache dos testes nos gates: "completo" no item que fecha um marco (a 1ª passada sem cache; nas correções,
    os grupos mudados e depois a suíte inteira sem cache, duas passadas), "ligado" no resto. Com a esteira nova
    gate_uma_passada, o marco também usa "ligado": a suíte inteira numa passada, com o cache dos grupos que não mudaram
    (DW3: 9 mensagens do dono com gates de marco de 30 a 60 min)."""
    if not ticket.get("gates_completos"):
        return "ligado"
    if esteira_nova.ligada(ticket, "gate_uma_passada"):
        if key in ("gates-0", "gates"):
            db.event(job["id"], "info", "Gate de marco numa passada só (esteira nova gate_uma_passada): a suíte inteira com o "
                     "cache dos grupos que não mudaram.", key)
        return "ligado"
    return "completo"


def sem_cota_agora(job: dict, model: dict) -> str | None:
    """A recusa de cota ("provedor: <cli> (<modelo>) recusou: cota esgotada (...)", cotas.RECUSA) quando o provedor do
    modelo do passo está marcado sem cota agora; None quando não está, ou quando não deu para ler as marcas."""
    agente, modelo = model.get("agent") or job.get("agent"), model.get("model")
    if not agente or agente == roteador.AUTO:
        return None
    prov = cotas.provedor(agente, modelo)
    if prov not in roteador.sem_cota():
        return None
    return f"provedor: {agente}" + (f" ({modelo})" if modelo else "") + f" recusou: cota esgotada ({prov} já está marcado sem cota)"


def teto_conduzido(agentes) -> int | None:
    """O maior teto que os workers vivos dão a uma das CLIs conduzidas (capability "conduzido", com "teto_s"), ou None
    quando nenhuma das CLIs é conduzida."""
    ids = set(agentes)
    if not ids:
        return None
    tetos = [int(c.get("teto_s") or 0) for r in db.q("SELECT info FROM workers WHERE last_seen > now() - interval '10 minutes'") or []
             for c in ((r.get("info") or {}).get("capabilities") or []) if isinstance(r, dict)
             if isinstance(c, dict) and c.get("id") in ids and c.get("conduzido")]
    return max(tetos) if tetos and max(tetos) > 0 else None


def _dispatch(job: dict, key: str, step: str, extra: dict | None, timeout_s: int, rota: dict | None = None) -> dict:
    if (db.one("SELECT status FROM jobs WHERE id = %s", job["id"]) or {}).get("status") == "cancelled":
        raise graph.Cancelled(key)
    ticket = (db.one("SELECT ticket FROM jobs WHERE id = %s", job["id"]) or {}).get("ticket") or {}
    nova = not db.one("SELECT 1 FROM tasks WHERE job_id = %s AND key = %s", job["id"], key)
    model, extra = graph.extra_do_passo(job, ticket, key, step, extra or {}, rota, nova=nova)
    if nova and (recusa := sem_cota_agora(job, model)):
        # O provedor já está marcado sem cota (o teste da chave no worker ou outro passo): o passo não sai para a fila. O
        # OpenCode sem cota fica mudo até o tempo do passo acabar (vídeo, job 530, 10/11: três Revisores calados por 10
        # min cada, com o "Go usage limit exceeded" já registrado); assim a recusa segue o caminho da cota (esperar_cota,
        # ou o próximo candidato do roteador).
        raise graph.StepFailed(f"{key}: {recusa}")
    resolver = ticket.get("resolver_conflito") if ticket.get("kind") == "projeto" else None
    payload = {"step": step, "job": {**{k: job[k] for k in ("id", "title", "issue", "repo", "agent")}, **model,
                                     # Job de conflito (conflicts.py): a pasta do job começa com o merge dessa branch.
                                     # Conflito de um item de projeto (projetos.a_resolver): a branch do PR com o merge da principal.
                                     "merge_from": ticket.get("merge_from") if ticket.get("kind") == "merge_conflict" else (resolver or {}).get("merge_from"),
                                     # Continuação (conversa.py): a pasta parte da branch do job anterior e a entrega volta para ela.
                                     "continue_from": (ticket.get("continuacao") or {}).get("branch") or (resolver or {}).get("branch")}, **(extra or {})}
    # A cadeia com o disjuntor aberto (três falhas de início, parada.py) não despacha nada até uma pessoa reabrir.
    parada.exigir_fechado(job["id"], key)
    from . import esteira_visual
    aguarda = esteira_visual.agendar(job["id"], key, step, payload)
    if not db.job_rodando(job["id"], current_step=key):
        # Cancelado enquanto o passo se montava: o passo que acabou de entrar sai da fila, como o Cancelar faz.
        db.q("UPDATE tasks SET status = 'cancelled', error = 'job cancelado', finished_at = now() WHERE job_id = %s AND key = %s "
             "AND status IN ('queued', 'aguardando_pessoa')", job["id"], key)
        raise graph.Cancelled(key)
    db.event(job["id"], "step", f"{key}: aguardando aprovação em Configuração › Esteira" if aguarda else f"{key}: na fila do execution plane", key)
    # O agente conduzido (o relay: uma pessoa conduz um chat que age no repositório) trabalha no ritmo da conversa: o
    # worker dá ao passo o teto dele (clis.teto_conduzido) e o relay para sozinho quando o chat fica parado; aqui o
    # tempo limite acompanha esse teto, com a mesma folga de 5 min para a fila e a volta do resultado.
    agentes = [model.get("agent") or job.get("agent"), ((extra or {}).get("reviewer") or {}).get("agent")]
    if (teto := teto_conduzido(a for a in agentes if isinstance(a, str))) and teto + 900 > timeout_s:
        timeout_s = teto + 900
        db.event(job["id"], "info", f"{key}: agente conduzido por uma pessoa; tempo limite do passo {timeout_s} s", key)
    # O relógio do "sem resposta" só anda com o passo nas mãos de um worker (status running): o tempo na fila, esperando
    # vaga numa lane ou devolvido pela drenagem ou pelo lease, fica de fora (DW3, job 375: 6300 s na fila viraram falha).
    restante, antes, rodando = float(timeout_s), time.monotonic(), False
    if (q := estimadores.tempo_limite(job.get("repo"), step.split("-", 1)[0])) and q["valor"] != int(timeout_s):
        # Em sombra (estimadores.py): o tempo limite que o p99 × 1,5 das durações medidas daria, ao lado do de hoje.
        db.event(job["id"], "info", f"{key}: o quantil daria {q['valor']} s de tempo limite (p99 × 1,5 em {q['chave']}, peso "
                 f"{q['peso']}); vale o de hoje, {int(timeout_s)} s (sombra)", key)
    # O passo que muda de status avisa pelo Postgres (LISTEN/NOTIFY, replicas.py); a consulta a cada 5 s é a rede de segurança.
    with replicas.task_waiter(job["id"], key) as changed:
        while True:
            agora = time.monotonic()
            if rodando:
                restante -= agora - antes
            antes = agora
            if restante <= 0:
                break
            if replicas.lost(job["id"]):
                raise graph.Cancelled(key)  # esta réplica ficou sem sinal e outra conduz o job agora
            changed.clear()
            task = db.one("SELECT status, result, error FROM tasks WHERE job_id = %s AND key = %s", job["id"], key)
            rodando = bool(task) and task["status"] == "running"
            if task and task["status"] == "done":
                db.event(job["id"], "step", f"{key}: concluído", key)
                if isinstance((extra or {}).get("limits"), dict) and not teto_turnos.retomada(key):
                    teto_turnos.dentro(model.get("agent") or job.get("agent"), model.get("model"), step)
                estimadores.observar_passo(job, key, step, task)  # a duração e os MCPs medidos, para os quantis
                # O que o worker quer à vista sem falhar o passo (o vvbuilder.json da principal que não abriu, por exemplo).
                for aviso in ((task["result"] or {}).get("avisos") or [])[:5] if isinstance(task["result"], dict) else []:
                    db.event(job["id"], "error", f"{key}: {str(aviso)[:500]}", key)
                result = task["result"] or {}
                required = payload.get("required_checks")
                if step == "gates" and required and not payload.get("preview") and result.get("ok"):
                    gates = result.get("gates") or {}
                    if result.get("verified_checks") != required or any(
                            (gates.get(k) or {}).get("ok") is not True for k in required):
                        raise graph.StepFailed(f"{key}: worker sem evidência dos controles exigidos. Atualize o worker.")
                return result
            if task and task["status"] == "failed":
                cotas.do_passo(job["id"], task["error"])
                if teto_turnos.e_teto(task["error"]) and step not in ("gates", "release"):
                    f = teto_turnos.bateu(model.get("agent") or job.get("agent"), model.get("model"), step)
                    db.event(job["id"], "info", f"{key}: o teto de turnos deste modelo sobe para o fator {f:.2f} (teto_turnos)", key)
                    raise teto_turnos.TetoDeTurnos(key, task["error"])
                if budget.step_failed(job["id"], key, task["error"]):
                    raise graph.Cancelled(key)
                db.event(job["id"], "error", f"{key}: falhou: {task['error']}", key)
                raise graph.StepFailed(f"{key}: {task['error']}")
            if task and task["status"] == "cancelled":
                raise graph.Cancelled(key)
            changed.wait(5)
    # O tempo esgotado não prova que o agente parou (parada.py): o passo que ainda roda é cancelado (o worker para pelo
    # ping), e a parada fica desconhecida até o worker ou uma prova confirmar; o Retomar espera essa confirmação.
    pedida = db.q("UPDATE tasks SET status = 'cancelled', finished_at = now(), error = %s WHERE job_id = %s AND key = %s "
                  "AND status = 'running' RETURNING worker", f"tempo esgotado ({timeout_s} s): parada pedida ao worker", job["id"], key)
    if pedida:
        db.event(job["id"], "error", f"{key}: tempo esgotado; a parada foi pedida a {pedida[0]['worker'] or 'o worker'} e fica "
                 "desconhecida até ele confirmar", key)
    raise graph.StepFailed(f"{key}: sem resposta do worker em {timeout_s} s")
