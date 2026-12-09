"""O fim de cada item: a auto-cura do que parou por tempo, a cota, o merge pendente e o que acontece quando o job do item termina."""

from __future__ import annotations

import json
import time

from . import cotas, db, decisoes, parada, delegacao, esteira_nova, ficha, github, mesmo_estado, projetos, roteador


# A auto-cura (esteira nova auto_cura): quantas vezes o item parado por tempo ou pela máquina volta sozinho, e quanto
# tempo depois de parar. No DW3, 37 mensagens do dono eram "retoma", depois de o Docker ou o disco voltar.
AUTO_CURA_MAX = 2
AUTO_CURA_ESPERA_S = 600


def worker_saudavel() -> str | None:
    """Um worker com heartbeat no último minuto e meio, com folga de disco e sem drenar, ou None."""
    from . import drenagem  # drenagem não importa este módulo, mas o esquema dela é do db

    r = db.one(f"""SELECT w.name FROM workers w WHERE w.last_seen > now() - interval '90 seconds'
                   AND coalesce((w.info->'carga'->'disco'->>'pouco')::boolean, false) = false
                   AND NOT {drenagem.sql_drenando('w.name')} ORDER BY w.last_seen DESC LIMIT 1""")
    return r["name"] if r else None


def curavel(p: dict, i: dict) -> bool:
    """O item parado por tempo que a auto-cura ainda vai devolver: o projeto espera por ele em vez de parar."""
    return (i["status"] == "parado" and i.get("parado_por") == "tempo" and int(i.get("auto_curas") or 0) < projetos.AUTO_CURA_MAX
            and not (i.get("tentativas") and cotas.do_erro(i["tentativas"][-1].get("erro")))
            and ("auto_cura" in esteira_nova.ligadas(p["id"]) or delegacao.vale(p, "retomar", i["id"]))
            and not _nada_mudou(p, i))


def _nada_mudou(p: dict, i: dict) -> bool:
    """O item parado por repetir o mesmo estado (mesmo_estado.py) só volta sozinho quando alguma coisa mudou."""
    if not i.get("mesmo_estado"):
        return False
    erro = (i.get("tentativas") or [{}])[-1].get("erro")
    return mesmo_estado.do_item(p, i, erro) in (None, i["mesmo_estado"])


def _curar_parados_por_tempo(p: dict) -> None:
    """O item parado por tempo ou pela máquina (TEMPO_MAX vezes seguidas, sem ser a cota) volta sozinho para a fila,
    como no Retomar, AUTO_CURA_MAX vezes por item, AUTO_CURA_ESPERA_S depois de parar e só com um worker saudável no ar
    (heartbeat recente, folga de disco, sem drenar). Passou disso, fica parado para uma pessoa, como hoje."""
    agora = time.time()
    parados = [i for i in p["itens"] if projetos.curavel(p, i) and agora - float(i.get("parado_em") or 0) >= projetos.AUTO_CURA_ESPERA_S]
    if not parados or not (w := projetos.worker_saudavel()):
        return
    for i in parados:
        i.pop("parado_por", None)
        i.pop("mesmo_estado", None)
        i.pop("parado_em", None)
        i["status"], i["auto_curas"] = "pendente", int(i.get("auto_curas") or 0) + 1
        for t in i["tentativas"]:
            if t.get("status") == "tempo":
                t["status"] = "tempo_retomado"
        if i["tentativas"]:
            i["herdar"] = i["tentativas"][-1]["job_id"]
    db.log("projetos", f"projeto #{p['id']}: auto-cura: o(s) item(ns) {', '.join(i['id'] + ' (' + str(i['auto_curas']) + '/' + str(projetos.AUTO_CURA_MAX) + ')' for i in parados)} "
           f"voltaram para a fila sozinhos, com o worker {w} no ar (esteira nova auto_cura ou a delegação retomar)")
    projetos._salvar(p)


def _devolver_parados_por_cota(p: dict) -> None:
    """O item parado por tempo porque a cota do provedor acabou (o item 46 do DW3, 03/11, antes de o passo esperar a cota
    em graph.esperar_cota) volta sozinho quando a cota volta, com a contagem zerada e o checkpoint da última tentativa,
    como no Retomar."""
    parados = [i for i in p["itens"] if i["status"] == "parado" and i.get("parado_por") == "tempo" and i.get("tentativas")
               and cotas.do_erro(i["tentativas"][-1].get("erro"))]
    if not parados:
        return
    sem = roteador.sem_cota()
    voltaram = []
    for i in parados:
        prov = cotas.do_erro(i["tentativas"][-1].get("erro"))[0]
        if prov in sem:
            continue
        i.pop("parado_por", None)
        i["status"], i["herdar"] = "pendente", i["tentativas"][-1]["job_id"]
        for t in i["tentativas"]:
            if t.get("status") == "tempo":
                t["status"] = "tempo_retomado"
        voltaram.append(f"{i['id']} ({prov})")
    if voltaram:
        db.log("projetos", f"projeto #{p['id']}: a cota voltou e o(s) item(ns) {', '.join(voltaram)} voltaram para a fila, "
               "sem gastar tentativa")
        projetos._salvar(p)


def _largar_passos(job_id: int | None, motivo: str) -> None:
    """O item deixou este job para uma tentativa nova: o passo dele que ainda está na fila ou rodando numa máquina é
    cancelado, e o worker para no próximo ping do log (api_worker.py devolve cancelled). DW3, 03/11: o job 375 caiu por "sem
    resposta do worker" com o code ainda rodando no operador; o 380 retomou o item e o passo antigo seguiu gastando."""
    if not job_id:
        return
    for t in db.q("""UPDATE tasks SET status = 'cancelled', error = %s, finished_at = now()
                     WHERE job_id = %s AND status IN ('queued', 'running') RETURNING key, worker""", motivo, job_id) or []:
        db.event(job_id, "info", f"{t['key']}: {motivo}" + (f" (parado em {t['worker']})" if t.get("worker") else ""), t["key"])


def _por_tempo(p: dict, rodando: dict, erro: str) -> None:
    """O item parou pela máquina (tempo, worker, GitHub fora): volta para a fila sem gastar tentativa; TEMPO_MAX vezes
    seguidas o param, e o Retomar do projeto o devolve."""
    projetos._largar_passos(rodando.get("job_id"), "cancelado: o item volta para a fila numa tentativa nova")
    job_id = rodando["job_id"]
    estado = mesmo_estado.do_item(p, rodando, erro)
    rodando["tentativas"].append({"job_id": job_id, "status": "tempo", "erro": erro[:300], **({"estado": estado} if estado else {})})
    rodando["status"], rodando["job_id"] = "pendente", None
    seguidas = 0
    for t in reversed(rodando["tentativas"]):
        if t.get("status") != "tempo":
            break
        seguidas += 1
    igual = mesmo_estado.repete(rodando["tentativas"])
    regra_antiga = "parar" if seguidas >= projetos.TEMPO_MAX else "repetir"
    registro = dict(job_id=job_id, repo=p.get("repo"), item=rodando["id"], projeto=int(p["id"]),
                    contexto={"projeto": p["id"], "seguidas": seguidas, "mesmo_estado": igual,
                              "tentativas": len(rodando["tentativas"]), "erro": decisoes.assinatura(erro)[:80]})
    if igual or seguidas >= 2 * projetos.TEMPO_MAX:
        # Trilhos: repetir o mesmo estado daria no mesmo, e o dobro do teto nunca se repete, decida o aprendiz o que for.
        escolha = "parar" if igual or seguidas >= projetos.TEMPO_MAX else "repetir"
        decisoes.registrar("repetir", escolha, regra=regra_antiga, opcoes=["repetir", "parar"],
                           trilhos=["mesmo_estado"] if igual else ["teto"], **registro)
    else:
        from . import aprendiz

        escolha, _ = aprendiz.decidir("repetir", regra_antiga, ["repetir", "parar"], caro=True, **registro)
    if igual and seguidas < projetos.TEMPO_MAX:
        rodando["status"], rodando["parado_por"], rodando["parado_em"] = "parado", "tempo", time.time()
        rodando["mesmo_estado"] = estado
        db.log("projetos", f"projeto #{p['id']}: o item {rodando['id']} parou de novo pela máquina com o mesmo estado da tentativa "
               f"anterior (mesmo item, notas, principal, esteira, worker e erro: {erro[:160]}); repetir daria no mesmo. Ele "
               "volta sozinho quando algo mudar (worker atualizado ou reiniciado, nota nova, item editado), ou pelo Retomar", "warn")
    elif escolha == "parar":
        rodando["status"], rodando["parado_por"], rodando["parado_em"] = "parado", "tempo", time.time()
        db.log("projetos", f"projeto #{p['id']}: o item {rodando['id']} parou por tempo ou pela máquina {seguidas} vezes "
               f"seguidas (último: {erro[:200]}); os outros seguem, e o Retomar do projeto o devolve", "warn")
    else:
        db.log("projetos", f"projeto #{p['id']}: o item {rodando['id']} parou por tempo ou pela máquina ({erro[:200]}); volta "
               "para a fila sem gastar tentativa, a partir do que a tentativa fez")
    projetos._salvar(p)


# O merge do item que o GitHub não aceitou por 5xx ou sem resposta (graph.juntar_item marca merge_pendente) é refeito
# pelo tick, sem job novo: a primeira repetição depois de MERGE_PENDENTE_ESPERA_S, dobrando a cada falha, até
# MERGE_PENDENTE_MAX vezes (~30 min com o padrão); depois disso o item volta para a fila como falha da máquina.
MERGE_PENDENTE_ESPERA_S = 60.0
MERGE_PENDENTE_MAX = 5


def _entrega(job_id: int, campos: dict, tirar: tuple[str, ...] = ()) -> None:
    db.q("UPDATE jobs SET result = jsonb_set(result, '{delivery}', ((result->'delivery') - %s::text[]) || %s::jsonb) "
         "WHERE id = %s", list(tirar), json.dumps(campos), job_id)


def _repetir_merge(p: dict, rodando: dict, job: dict, entrega: dict) -> bool:
    """Refaz o merge pendente. Devolve True quando o caminho de sempre deve seguir (o PR não junta por conflito ou foi
    fechado); False quando o item já foi resolvido aqui (entrou, segue esperando ou voltou para a fila)."""
    vezes = int(entrega.get("merge_retentativas") or 0)
    if time.time() < float(entrega.get("merge_proxima") or 0):
        return False
    repo = db.one("SELECT connection_id, full_name, default_branch FROM repos WHERE name = %s", p["repo"])
    pr = int(entrega["pr_number"])
    try:
        github.merge_pull_request(repo["connection_id"], repo["full_name"], pr, job.get("title") or f"item {rodando['id']}",
                                  esperas=[])
    except github.GitHubError as e:
        if github.transitorio(e):
            vezes += 1
            if vezes >= projetos.MERGE_PENDENTE_MAX:
                projetos._entrega(rodando["job_id"], {"merge_retentativas": vezes, "merge_pendente": str(e)[:300]})
                projetos._por_tempo(p, rodando, f"merge do PR #{pr}: {e}")
                return False
            projetos._entrega(rodando["job_id"], {"merge_retentativas": vezes, "merge_pendente": str(e)[:300],
                                         "merge_proxima": time.time() + projetos.MERGE_PENDENTE_ESPERA_S * 2 ** (vezes - 1)})
            db.log("projetos", f"projeto #{p['id']}: o merge do PR #{pr} (item {rodando['id']}) falhou de novo pelo GitHub "
                   f"({vezes}/{projetos.MERGE_PENDENTE_MAX}): {str(e)[:200]}", "warn")
            return False
        # Não é da máquina: 405/409 é o conflito de sempre; o resto (PR fechado, permissão) é o "sem merge".
        conflito = e.status in (405, 409)
        projetos._entrega(rodando["job_id"], {"conflito": True} if conflito else {"erro_merge": str(e)[:300]}, ("merge_pendente",))
        job["delivery"] = {**{k: v for k, v in entrega.items() if k != "merge_pendente"}, **({"conflito": True} if conflito else {})}
        db.event(rodando["job_id"], "error", f"O PR #{pr} não entrou na {repo['default_branch']}: {e}", "deliver")
        return True
    projetos._entrega(rodando["job_id"], {"merged": True}, ("merge_pendente", "merge_proxima"))
    db.event(rodando["job_id"], "info", f"PR #{pr} juntado na {repo['default_branch']} na repetição do merge "
             f"(projeto #{p['id']}), sem refazer o item.", "deliver")
    rodando["status"] = "feito"
    projetos.documentar(p, rodando)
    projetos._reler(p, f"depois do item {rodando['id']}")
    projetos._salvar(p)
    return False


def documentar(p: dict, item: dict) -> None:
    """Esteira nova documentar: a ficha do item que entrou (ficha.py), antes de salvar o projeto, para o vigia já achar."""
    ligadas = esteira_nova.ligadas(p["id"])
    if "documentar" in ligadas:
        ficha.registrar(p, item)
    if "memoria_itens" in ligadas:
        from . import provas
        provas.registrar(int(p["id"]), item)


def _fim_do_item(p: dict, rodando: dict) -> str | None:
    """Olha o job do item rodando: entrou (feito, e o backlog é relido), falhou (volta ou falha o item) ou segue.
    Devolve o motivo para parar o projeto, ou None."""
    job = projetos._job(rodando["job_id"])
    if projetos.entrou(job):
        rodando["status"] = "feito"
        projetos.documentar(p, rodando)
        projetos._reler(p, f"depois do item {rodando['id']}")
        projetos._salvar(p)
        return None
    if (sem := projetos.SEM_TENTATIVA.get(job.get("status") or "")) and not (job.get("ticket") or {}).get("resolver_conflito"):
        # Não gasta tentativa: o item volta para a fila, e o backlog é relido (o Planner pode ter mudado o depende_de).
        feitos = sum(1 for i in p["itens"] if i["status"] == "feito")
        rodando["tentativas"].append({"job_id": rodando["job_id"], "status": sem, "feitos": feitos})
        rodando["status"], rodando["job_id"] = "pendente", None
        db.log("projetos", f"projeto #{p['id']}: o item {rodando['id']} voltou para a fila ({sem}, job #{rodando['tentativas'][-1]['job_id']}), "
               "sem gastar tentativa")
        projetos._reler(p, f"depois do item {rodando['id']} ({sem})")
        projetos._salvar(p)
        return None
    if job.get("status") == "budget_exceeded" and not projetos._teto_geral(p, rodando["job_id"]):
        # O teto do próprio job (o gasto por job, os turnos de um passo) para só o item: os outros seguem, os que
        # dependem dele esperam, e o Retomar do job (ou do projeto) o devolve. O 313 do DW3 parava o projeto inteiro.
        rodando["status"] = "parado"
        projetos._salvar(p)
        db.log("projetos", f"projeto #{p['id']}: o item {rodando['id']} parou no teto do job #{rodando['job_id']}; os outros "
               "seguem (Retomar no job o devolve)", "warn")
        return None
    if job.get("status") == "budget_exceeded":
        # O teto (do projeto ou do cliente) parou o job no meio: o item segue com ele, e o projeto para para a
        # pessoa subir o teto no Retomar, que retoma o job. Antes, o item ficava "rodando", o tick não despachava outro
        # (o teto) nem parava (havia um rodando), e o teto do projeto só se muda no Retomar: um estado sem saída.
        return (f"o teto parou o job #{rodando['job_id']} do item {rodando['id']}: suba o teto e retome; o job continua de "
                "onde parou, sem gastar tentativa")
    if job.get("status") not in projetos.FALHOU and job.get("status") not in projetos.ENTREGUE:
        return None  # rodando, esperando uma pessoa, ou parado pelo botão de parar (volta sozinho quando ele é desligado)
    if job.get("status") in projetos.FALHOU and (d := parada.aberto(rodando["job_id"])):
        # Três falhas de início no item (parada.py): nem tentativa nova nem auto-cura; só a pessoa reabre.
        rodando["status"], rodando["parado_por"], rodando["parado_em"] = "parado", "disjuntor", time.time()
        projetos._salvar(p)
        return (f"o disjuntor do item {rodando['id']} abriu ({d['falhas']} falhas de início em {d['key']}, job "
                f"#{rodando['job_id']}): olhe a máquina e use o Retomar do projeto, que reabre o disjuntor")
    if job.get("status") == "failed" and not job.get("falha_infra") and (erro := projetos.falha_por_tempo(rodando["job_id"])):
        projetos._por_tempo(p, rodando, erro)
        return None
    entrega = job.get("delivery") or {}
    if job.get("status") in projetos.ENTREGUE and entrega.get("no_trem") and not entrega.get("merged"):
        # Trem de merge (trem.py): o PR aprovado espera o lote; a vaga do paralelo fica livre.
        rodando["status"] = "no_trem"
        rodando["trem"] = {"pr": entrega.get("pr_number"), "branch": entrega.get("branch"), "job_id": rodando["job_id"],
                           "desde": time.time()}
        db.log("projetos", f"projeto #{p['id']}: o item {rodando['id']} espera o trem de merge com o PR #{entrega.get('pr_number')}")
        projetos._salvar(p)
        return None
    if job.get("status") in projetos.ENTREGUE and entrega.get("merge_pendente"):
        if not projetos._repetir_merge(p, rodando, job, entrega):
            return None
        entrega = job.get("delivery") or {}  # o merge refeito deu 405/409 (conflito) ou outro erro: segue o caminho de sempre
    if job.get("status") == "failed" and job.get("falha_infra"):
        # O job falhou no worker com o código já aprovado (graph.evidence): não gasta tentativa nem perde o código. O item
        # segue com o mesmo job, o projeto para, e o Retomar (o do projeto ou o do job) refaz o job de onde ele parou.
        return (f"o worker falhou no item {rodando['id']} com o código já aprovado (job #{rodando['job_id']}): corrija o "
                "worker e retome; o job continua de onde parou, sem gastar tentativa")
    conflito = job.get("status") in projetos.ENTREGUE and bool(entrega.get("conflito"))
    resolucao = bool((job.get("ticket") or {}).get("resolver_conflito"))
    if conflito:
        t = {"job_id": rodando["job_id"], "status": "conflito", "branch": entrega.get("branch"), "pr": entrega.get("pr_number")}
    elif resolucao:
        # A resolução que não deu certo não conta como falha do item; depois de RESOLUCOES, o item é replanejado.
        t = {"job_id": rodando["job_id"], "status": "resolucao_falhou", "motivo": job["status"]}
    else:
        t = {"job_id": rodando["job_id"], "status": job["status"] if job["status"] in projetos.FALHOU else "sem merge"}
    if resolucao:
        t["resolucao"] = True
    projetos._largar_passos(rodando["job_id"], "cancelado: o job terminou e o item segue sem ele")
    rodando["tentativas"].append(t)
    rodando["status"], rodando["job_id"] = "pendente", None
    # As falhas contam desde a última entrega do item (o PR que conflitou ou voltou do trem foi entregue): a falha de
    # antes dela já foi superada (DW3, item 68, 07/11: o gates_failed do job 429, anterior ao PR #95, somou com a
    # falha do 469 e parou o projeto).
    ultima_entrega = max((i for i, t in enumerate(rodando["tentativas"]) if t["status"] in ("conflito", "trem")), default=-1)
    falhas = sum(1 for t in rodando["tentativas"][ultima_entrega + 1:]
                 if t["status"] not in ("conflito", "trem", "resolucao_falhou", "substituido", "tempo", "tempo_retomado",
                                        *projetos.SEM_TENTATIVA.values()))
    conflitos = sum(1 for t in rodando["tentativas"] if t["status"] == "conflito")
    projetos._salvar(p)
    if falhas >= projetos.TENTATIVAS or conflitos > projetos.CONFLITOS:
        rodando["status"] = "falhou"
        projetos._salvar(p)
        return (f"o item {rodando['id']} " + (f"falhou {projetos.TENTATIVAS} vezes" if falhas >= projetos.TENTATIVAS else f"conflitou {conflitos} vezes")
                + f" (último job #{rodando['tentativas'][-1]['job_id']})")
    return None
