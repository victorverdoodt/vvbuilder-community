"""A condução do projeto pelo líder: os jobs que ele cria, o tick do plano e da execução, as estimativas e o teto de gasto."""

from __future__ import annotations

import json
import re
import time

from . import db, esteira_nova, faltantes, github, projetos


# ------------------------------------------------------------------ gasto e teto

def gasto(projeto_id: int) -> float:
    row = db.one("""SELECT coalesce(sum(a.cost_usd), 0)::float AS s FROM agent_runs a JOIN jobs j ON j.id = a.job_id
                    WHERE j.ticket->>'kind' = 'projeto' AND j.ticket->>'projeto' = %s""", str(projeto_id))
    return float((row or {}).get("s") or 0)


def conflitos(projeto_id: int) -> dict:
    """As resoluções de conflito no lugar do projeto: quantas, quantas entraram, quantas entregues sem o Coder nem o Fixer
    (o merge limpo, os arquivos do gerente e os de acréscimo, worker/vvbuilder_worker/conflito_gerente.py) e o custo."""
    row = db.one("""SELECT count(*)::int AS resolucoes,
                           count(*) FILTER (WHERE j.status IN ('delivered', 'released') AND (j.result->'delivery'->>'merged')::boolean)::int AS entraram,
                           coalesce(sum((SELECT sum(a.cost_usd) FROM agent_runs a WHERE a.job_id = j.id)), 0)::float AS custo_usd,
                           count(*) FILTER (WHERE j.status IN ('delivered', 'released') AND NOT EXISTS (
                               SELECT 1 FROM agent_runs a WHERE a.job_id = j.id AND a.step IN ('code', 'fix')))::int AS sem_agente
                    FROM jobs j WHERE j.ticket->>'kind' = 'projeto' AND j.ticket->>'projeto' = %s AND j.ticket ? 'resolver_conflito'""",
                 str(projeto_id)) or {}
    return {"resolucoes": int(row.get("resolucoes") or 0), "entraram": int(row.get("entraram") or 0),
            "sem_agente": int(row.get("sem_agente") or 0), "custo_usd": round(float(row.get("custo_usd") or 0), 4)}


def teto(ticket: dict | None) -> dict | None:
    """O teto do projeto do job (budget.check): {"id", "teto_usd", "gasto"}, ou None fora de projeto."""
    if not ticket or ticket.get("kind") != "projeto":
        return None
    p = db.one("SELECT id, teto_usd FROM projetos WHERE id = %s", ticket.get("projeto"))
    return {"id": p["id"], "teto_usd": float(p["teto_usd"]), "gasto": projetos.gasto(p["id"])} if p else None


# ------------------------------------------------------------------ jobs

def _criar_job(p: dict, fase: str, titulo: str, issue: str, item: str | None = None, conflito: dict | None = None) -> int:
    ticket = {"kind": "projeto", "projeto": p["id"], "fase": fase, "item": item, "model": p["model"], "investigacao": True,
              "external_id": f"projeto-{p['id']}-{item or 'plano'}"}
    if conflito:
        # graph._dispatch: a pasta parte da branch do PR com o merge da principal em andamento; sem plano, uma passada do
        # Revisor só no que o conflito mexeu.
        ticket["resolver_conflito"] = conflito
    it = next((i for i in p.get("itens") or [] if i["id"] == item), None)
    # O item que fecha um marco e o último que falta rodam os gates inteiros, sem o cache dos testes.
    if it and it.get("turnos"):
        ticket["turnos"] = it["turnos"]
    if it and it.get("memoria_mb"):
        ticket["memoria_mb"] = it["memoria_mb"]
    if it and it.get("arquitetura"):
        ticket["arquitetura_item"] = it["arquitetura"]
    if it and it.get("smoke"):
        ticket["smoke_item"] = it["smoke"]
    if it and it.get("dividido_de"):
        # O pedaço de um item dividido (esteira nova dividir) usa o caderno e as notas do gerente do item de que saiu.
        ticket["caderno"] = it["dividido_de"]
    if it and (it.get("descobrir") or it.get("marco")):
        ticket["descobrir"] = True
    if it and (it.get("marco") or sum(1 for i in p["itens"] if i["status"] in ("pendente", "rodando", "parado", faltantes.STATUS)) <= 1):
        ticket["gates_completos"] = True
    if it and it.get("produz"):
        ticket["produz"] = it["produz"]  # o worker exige esses caminhos no PR (revisao.py)
    if it and it.get("prototipar"):
        ticket["prototipar"] = True
    if p.get("recursos"):
        # O que o gerente liberou e o que ele liga (faltantes.mecanismos): a página liga a web, a voz liga o audio.
        ticket["recursos"] = [{k: r.get(k) for k in ("tipo", "ref", "descricao") if r.get(k) is not None} for r in p["recursos"]]
        if mec := faltantes.mecanismos(p["recursos"]):
            ticket["mecanismos"] = mec
    herdar = None if conflito else projetos.herdar_de(it)
    max_fixes = int(db.settings().get("max_fixes") or 2)
    # O plano espera uma pessoa; o item segue sozinho quando gates e Revisor deixam (graph.review).
    job = db.one("""INSERT INTO jobs (title, issue, repo, agent, max_fixes, require_approval, ticket) VALUES (%s, %s, %s, %s, %s, %s, %s)
                    RETURNING id""", titulo[:200], issue, p["repo"], p["agent"], max_fixes,
                     fase == "planejamento" or bool(it and it.get("revisao_humana")), db.j(ticket))
    assert job is not None
    if herdar and projetos.herdar_checkpoint(herdar, job["id"]):
        db.event(job["id"], "info", f"A tentativa anterior do item (job #{herdar}) parou por tempo, pela máquina ou só nos gates: "
                 "este job parte da pasta dela (o checkpoint), não do zero.")
    who = p["agent"] + (f" ({p['model']})" if p["model"] else "")
    db.event(job["id"], "info", f"Projeto #{p['id']}, {fase}" + (f" do item {item}" if item else "") + f", com {who}, no modo de investigação."
             + (" O plano espera a aprovação no painel." if fase == "planejamento" else
                (f" Resolve o conflito do PR #{conflito.get('pr')} no lugar, sem replanejar." if conflito else "")
                + (" O item pede revisão humana: aprovado pelos gates e pelo Revisor, o PR espera uma pessoa no painel."
                   if it and it.get("revisao_humana") else " Aprovado pelos gates e pelo Revisor, o PR entra sozinho.")))
    if projetos._start is not None:
        projetos._start(job["id"])
    return job["id"]


def _job(job_id: int | None) -> dict:
    if not job_id:
        return {}
    return db.one("SELECT status, title, result->'delivery' AS delivery, result->'falha_infra' AS falha_infra, ticket FROM jobs "
                  "WHERE id = %s", job_id) or {}


def entrou(job: dict) -> bool:
    return job.get("status") in projetos.ENTREGUE and bool((job.get("delivery") or {}).get("merged"))


def _parar(p: dict, motivo: str) -> None:
    db.q("UPDATE projetos SET status = 'parado', motivo = %s WHERE id = %s", motivo, p["id"])
    db.log("projetos", f"projeto #{p['id']} parou: {motivo}", "warn")


def _reler(p: dict, quando: str) -> None:
    """Relê o backlog da branch principal: os feitos e os rodando ficam; o resto (com o depende_de novo) vem do arquivo."""
    repo = db.one("SELECT id, name, kind, connection_id, full_name, default_branch FROM repos WHERE name = %s", p["repo"])
    fixos = [i["id"] for i in p["itens"] if i["status"] in projetos.FIXOS]
    projetos._relido[p["id"]] = time.monotonic()
    try:
        # Valida o arquivo inteiro: o que passa do max_itens fica de fora da fila, com aviso no projeto (antes o backlog
        # maior que o máximo não era relido, e os itens novos sumiam só com uma linha de log).
        novos = projetos.ler_backlog(projetos.backlog_do_repo(repo), projetos.LER_ATE, fixos)
    except (projetos.BacklogInvalido, github.GitHubError, UnicodeDecodeError) as e:
        db.log("projetos", f"projeto #{p['id']}: backlog não relido {quando} (segue o anterior): {e}", "warn")
        projetos._avisar(p, f"backlog não relido (segue o anterior): {e}")
        return
    for aviso in projetos.avisos_implicitos(p["itens"], novos):
        db.log("projetos", f"projeto #{p['id']}: {aviso}", "warn")
    p["itens"] = projetos.juntar(p["itens"], novos, p["max_itens"])
    na_fila = {i["id"] for i in p["itens"]}
    projetos._avisar(p, projetos.aviso_de_fora([n["id"] for n in novos if n["id"] not in na_fila], p["max_itens"], p["id"]))


def _atualizar_vivos(p: dict) -> None:
    """Com o projeto parado ou com um item que falhou, a fila não anda, mas segue a principal de RELER_S em RELER_S: os
    CAMPOS_VIVOS (o modelo, o smoke...) dos itens rodando e parados, e os pendentes, que saem quando saem do arquivo e
    entram quando entram. O "falhou" fica como está (só uma pessoa o devolve à fila). Antes, o projeto parado não relia
    nada: o "modelo" do item 28 não valeu para o fix-2 do 423, e os itens 28b, 28c, 62b e 62c tirados da main
    (vvbuilder-DW3#72) seguiam pendentes, sem o 68 novo (DW3, 05/11)."""
    if not p["itens"] or not projetos._na_hora_de_reler(p):
        return
    repo = db.one("SELECT id, name, kind, connection_id, full_name, default_branch FROM repos WHERE name = %s", p["repo"])
    projetos._relido[p["id"]] = time.monotonic()
    fixos_st = (*projetos.FIXOS, "falhou")
    try:
        novos = projetos.ler_backlog(projetos.backlog_do_repo(repo), projetos.LER_ATE, [i["id"] for i in p["itens"] if i["status"] in fixos_st])
    except (projetos.BacklogInvalido, github.GitHubError, UnicodeDecodeError) as e:
        db.log("projetos", f"projeto #{p['id']}: a configuração dos itens rodando não foi relida (segue a anterior): {e}", "warn")
        return
    itens = projetos.juntar(p["itens"], novos, p["max_itens"], fixos_st)
    # O teto corta em silêncio no juntar: o aviso do projeto diz quais ficaram de fora (e some quando tudo cabe).
    na_fila = {i["id"] for i in itens}
    projetos._avisar(p, projetos.aviso_de_fora([n["id"] for n in novos if n["id"] not in na_fila], p["max_itens"], p["id"]))
    if itens == p["itens"]:
        return
    antes = {i["id"]: i for i in p["itens"]}
    depois = {i["id"] for i in itens}
    mudaram = [i["id"] for i in itens if i["id"] in antes and i != antes[i["id"]]]
    sairam = [k for k in antes if k not in depois]
    entraram = [i["id"] for i in itens if i["id"] not in antes]
    p["itens"] = itens
    projetos._salvar(p)
    if mudaram:
        db.log("projetos", f"projeto #{p['id']}: a configuração do(s) item(ns) {', '.join(mudaram)} veio do backlog da principal")
    if sairam or entraram:
        db.log("projetos", f"projeto #{p['id']}: fila relida da principal"
               + (f"; saíram {', '.join(sairam)}" if sairam else "") + (f"; entraram {', '.join(entraram)}" if entraram else ""))


# Até quantos itens a releitura valida; o max_itens do projeto corta depois, com aviso.
LER_ATE = 10_000


def aviso_de_fora(fora: list[str], max_itens: int, projeto_id: int) -> str | None:
    """O aviso dos itens do backlog que ficaram fora da fila por causa do max_itens (null: nenhum)."""
    if not fora:
        return None
    ids = ", ".join(fora[:10]) + (f" e mais {len(fora) - 10}" if len(fora) > 10 else "")
    return (f"{len(fora)} item(ns) do backlog fora da fila ({ids}): o projeto aceita até {max_itens}. "
            f"Suba com PATCH /api/projetos/{projeto_id} {{\"max_itens\": N}} (até 200).")


def _avisar(p: dict, aviso: str | None) -> None:
    """Grava o aviso do backlog no projeto (painel, /api/espera, diagnóstico) quando ele muda."""
    if p.get("aviso_backlog") == aviso:
        return
    p["aviso_backlog"] = aviso
    db.q("UPDATE projetos SET aviso_backlog = %s WHERE id = %s", aviso, p["id"])
    if aviso:
        db.log("projetos", f"projeto #{p['id']}: {aviso}", "warn")


# Quando o backlog foi relido por último, por projeto (no líder). Com vaga e nenhum item pronto, o tick relê de
# RELER_S em RELER_S: um item novo sem dependência que entrou na principal sai sem esperar outro item terminar.
_relido: dict[int, float] = {}
RELER_S = 120


def _entregue_no_parado(p: dict) -> bool:
    """O item rodando do projeto parado cujo job entrou fica feito; se o motivo da parada vinha só dele e nada mais falhou,
    o projeto volta a executar (True). DW3, 05/11: o 62 falhou 2 vezes e parou o projeto, o Retomar do job 421 o devolveu
    a "rodando" (adotar), o Victor aprovou e o PR #78 entrou, e o projeto seguiu parado com o motivo do 62 e o item rodando:
    o tick do parado não olhava o fim dos itens."""
    feitos = []
    for i in [i for i in p["itens"] if i["status"] == "rodando" and i.get("job_id")]:
        if projetos.entrou(projetos._job(i["job_id"])):
            projetos._fim_do_item(p, i)
            feitos.append(i["id"])
            db.log("projetos", f"projeto #{p['id']}: o item {i['id']} entrou com o projeto parado (job #{i['job_id']})")
    if not feitos:
        return False
    partes = [m for m in re.split(r";\s*", p.get("motivo") or "") if m.strip()]
    do_item = all((achado := re.search(r"\bitem ([\w.-]+)", m)) and achado.group(1) in feitos for m in partes)
    if not partes or not do_item or any(i["status"] == "falhou" for i in p["itens"]) or projetos.gasto(p["id"]) >= p["teto_usd"]:
        return True
    db.q("UPDATE projetos SET status = 'executando', motivo = NULL WHERE id = %s", p["id"])
    p["status"], p["motivo"] = "executando", None
    db.log("projetos", f"projeto #{p['id']} voltou a executar: o motivo da parada era do item {', '.join(feitos)}, que entrou")
    return True


def _na_hora_de_reler(p: dict) -> bool:
    return time.monotonic() - projetos._relido.get(p["id"], float("-inf")) >= projetos.RELER_S


def _salvar(p: dict) -> None:
    # Os pedidos (Espera você tipado) e os recursos mudam junto com os itens (faltantes.pedir, faltantes.prototipar): gravar
    # só os itens deixava o item aguardando recurso sem o pedido no painel.
    db.q("UPDATE projetos SET itens = %s, recursos = %s, pedidos = %s WHERE id = %s", db.j(p["itens"]),
         db.j(p.get("recursos") or []), db.j(p.get("pedidos") or []), p["id"])


# ------------------------------------------------------------------ condução

def tick() -> None:
    """O líder conduz os projetos: o fim do plano, o fim de cada item e o próximo item, dentro do teto."""
    from . import projetos_divisao  # importa projetos
    for p in db.q("SELECT * FROM projetos WHERE status IN ('planejando', 'executando', 'parado') ORDER BY id"):
        try:
            if p["status"] in ("executando", "parado"):
                # A divisão que o job de um item que patina pediu (esteira nova dividir), antes de o tick olhar o item.
                projetos_divisao.aplicar(p)
            if p["status"] == "parado":
                # O projeto parado não despacha nem relê a fila, mas os jobs dos itens rodando seguem (DW3, 05/11).
                if not projetos._entregue_no_parado(p):
                    projetos._atualizar_vivos(p)
                continue
            (projetos._tick_plano if p["status"] == "planejando" else projetos._tick_execucao)(p)
        except Exception as e:  # um projeto com problema não segura os outros
            db.log("projetos", f"projeto #{p['id']}: {e}", "error")


def _tick_plano(p: dict) -> None:
    job = projetos._job(p["plano_job"])
    if job.get("status") in projetos.FALHOU or (job.get("status") in projetos.ENTREGUE and not projetos.entrou(job)):
        projetos._parar(p, f"o plano (job #{p['plano_job']}) parou com {job['status']}" + ("" if job["status"] in projetos.FALHOU else ", sem o PR entrar"))
        return
    if not projetos.entrou(job):
        return
    repo = db.one("SELECT id, name, kind, connection_id, full_name, default_branch FROM repos WHERE name = %s", p["repo"])
    try:
        itens = projetos.ler_backlog(projetos.backlog_do_repo(repo), p["max_itens"])
    except (projetos.BacklogInvalido, github.GitHubError, UnicodeDecodeError) as e:
        projetos._parar(p, f"o plano entrou, mas o backlog não foi lido: {e}")
        return
    db.q("UPDATE projetos SET status = 'executando', itens = %s WHERE id = %s", db.j(itens), p["id"])
    db.log("projetos", f"projeto #{p['id']}: plano entrou, {len(itens)} item(ns) no backlog")


def _tick_execucao(p: dict) -> None:
    if not p["itens"]:
        # Executando sem item nenhum é o backlog que não foi lido (um backlog válido tem ao menos um item): volta para o
        # planejamento, que o lê, em vez de concluir o projeto vazio.
        db.q("UPDATE projetos SET status = 'planejando' WHERE id = %s", p["id"])
        db.log("projetos", f"projeto #{p['id']}: executando sem itens, volta a ler o backlog")
        return
    # O item parado no teto do próprio job volta a rodar quando alguém retoma o job (o botão do job ou o do projeto).
    for i in [i for i in p["itens"] if i["status"] == "parado" and i.get("job_id")]:
        if projetos._job(i["job_id"]).get("status") != "budget_exceeded":
            i["status"] = "rodando"
            projetos._salvar(p)
    # Todos os itens rodando são olhados antes de parar: o que falhou junto com outro não fica "rodando" com o job morto.
    motivos = [m for rodando in [i for i in p["itens"] if i["status"] == "rodando"] if (m := projetos._fim_do_item(p, rodando))]
    if motivos:
        projetos._parar(p, "; ".join(motivos))
        return
    from . import trem  # trem importa este módulo
    if motivo := trem.conduzir(p):
        projetos._parar(p, motivo)
        return
    no_trem = any(i["status"] == "no_trem" for i in p["itens"])
    projetos._devolver_parados_por_cota(p)
    projetos._curar_parados_por_tempo(p)
    rodando = sum(1 for i in p["itens"] if i["status"] == "rodando")
    pendentes = [i for i in p["itens"] if i["status"] == "pendente"]
    # Os que esperam um recurso do gerente (faltantes.py): não contam como prontos, e o projeto não conclui nem para por eles.
    aguardando = [i for i in p["itens"] if i["status"] == faltantes.STATUS]
    parados = [i["id"] for i in p["itens"] if i["status"] == "parado"]
    livres = projetos.prontos(p["itens"])
    # O backlog de agora: com vaga, antes de despachar (um depende_de novo na principal vale para o próximo item) e antes
    # de parar por nenhum item poder começar; e, com vaga ou sem, de RELER_S em RELER_S, para o painel e o próximo
    # despacho verem o item novo e as dependências mudadas sem esperar um item terminar (só o despacho depende das vagas).
    vaga = int(p.get("paralelo") or 1) > rodando
    if (pendentes or rodando or parados) and not any(i["status"] == "falhou" for i in p["itens"]) \
            and ((vaga and (livres or not rodando)) or projetos._na_hora_de_reler(p)):
        antes = json.dumps(p["itens"], sort_keys=True)
        projetos._reler(p, "antes de despachar" if vaga and livres else "de tempos em tempos")
        pendentes = [i for i in p["itens"] if i["status"] == "pendente"]
        livres = projetos.prontos(p["itens"])
        if json.dumps(p["itens"], sort_keys=True) != antes:
            projetos._salvar(p)
    else:
        projetos._atualizar_vivos(p)  # com um item que falhou a fila não é relida, mas o item rodando segue
    por_tempo = [i["id"] for i in p["itens"] if i["status"] == "parado" and i.get("parado_por") == "tempo"]
    if por_tempo and not rodando and not livres and not any(projetos.curavel(p, i) for i in p["itens"] if i["id"] in por_tempo):
        # Só sobrou o item parado por tempo (ou o que depende dele): o projeto para com o motivo, e o Retomar o devolve.
        projetos._parar(p, f"o item {', '.join(por_tempo)} parou por tempo ou pela máquina {projetos.TEMPO_MAX} vezes seguidas: veja o tempo "
               "do passo e retome")
        return
    if not pendentes:
        if not rodando and not parados and not no_trem and not aguardando:
            db.q("UPDATE projetos SET status = 'concluido', finished_at = now() WHERE id = %s", p["id"])
            db.log("projetos", f"projeto #{p['id']} concluído: {len(p['itens'])} item(ns) entregues")
        return
    if not livres and not rodando:
        if parados or no_trem or aguardando:
            return  # o que falta depende de um item parado no teto do job dele (espera o Retomar), do trem de merge ou do gerente
        projetos._parar(p, f"nenhum item pode começar: {', '.join(i['id'] for i in pendentes)} esperam dependências que não vão entrar"
               + (" (ou outro item entrar, depois de o Planner não ver o que fazer)" if any(projetos.espera_entrega(i, p["itens"]) for i in pendentes) else ""))
        return
    # O PR do item que conflitou já passou nos gates e no Revisor: com o conflito adiantado, a resolução abre já, fora
    # das vagas, para estar pronta quando chegar a vez dele (antes, esperava um vizinho terminar).
    resolver = [i for i in livres if projetos.a_resolver(i)] if projetos.adiantar_conflitos(p) else []
    escolhidos = resolver + [i for i in livres if i not in resolver][:max(0, int(p.get("paralelo") or 1) - rodando)]
    if (dono := projetos.dono_da_vez(p["itens"])) and dono in livres and dono not in escolhidos:
        # Os vizinhos esperando a vez no deliver ocupam as vagas: o dono da vez roda mesmo assim, senão ninguém entra.
        escolhidos = resolver + [dono]
    for proximo in escolhidos:
        g = projetos.gasto(p["id"])
        # Com itens rodando, o que eles ainda vão gastar entra na conta (a média dos feitos), para o teto valer com paralelo.
        feitos = sum(1 for i in p["itens"] if i["status"] == "feito")
        if esteira_nova.ligada({"kind": "projeto", "projeto": p["id"]}, "reserva_estimativa"):
            # A reserva pela estimativa de cada item rodando, menos o que ele já gastou (já está em g).
            reserva = projetos.reserva_por_estimativa(p)
            projetos.alertar_gasto(p, g)
        else:
            reserva = g / feitos * rodando if feitos and rodando else 0.0
        if g + reserva >= p["teto_usd"]:
            if rodando:
                return  # os que estão rodando terminam; o próximo espera o gasto deles
            projetos._parar(p, f"teto de US$ {p['teto_usd']:.2f} atingido (gasto US$ {g:.2f}); o item {proximo['id']} não começou")
            return
        anterior = proximo["tentativas"][-1] if proximo["tentativas"] else None
        if alvo := projetos.a_resolver(proximo):
            principal = (db.one("SELECT default_branch FROM repos WHERE name = %s", p["repo"]) or {}).get("default_branch") or "main"
            do_trem = alvo.get("status") == "trem"
            proximo["job_id"] = projetos._criar_job(p, "conflito", f"[projeto #{p['id']}] " + ("Consertar o que quebrou o trem: " if do_trem
                                                                                       else "Resolver o conflito: ") + proximo["titulo"],
                                           (projetos.prompt_trem if do_trem else projetos.prompt_conflito)(p, proximo, alvo, principal), proximo["id"],
                                           {"branch": alvo["branch"], "pr": alvo["pr"], "job": alvo["job_id"], "merge_from": principal,
                                            **({"trem": True} if do_trem else {})})
        else:
            # O que o item precisa ter à mão (faltantes.py): com tudo, segue; sem produto para gravar, a receita decide entre
            # pedir ao gerente, prototipar e parar; o resto que falta vai ao gerente como Espera você tipado.
            acao, dados = faltantes.decidir(proximo, p)
            if acao == "pedir":
                faltantes.pedir(p, proximo, dados)
                db.log("projetos", f"projeto #{p['id']}: o item {proximo['id']} espera {dados['tipo']} do gerente: {dados['texto']}")
                projetos._salvar(p)
                continue
            if acao == "parar":
                projetos._parar(p, dados)
                return
            if acao == "prototipar":
                faltantes.prototipar(p, proximo, dados)
                db.log("projetos", f"projeto #{p['id']}: o item {proximo['id']} não tem produto para gravar; a receita mandou prototipar")
            proximo["job_id"] = projetos._criar_job(p, "execucao", f"[projeto #{p['id']}] {proximo['titulo']}", projetos.prompt_item(p, proximo, anterior), proximo["id"])
        proximo["status"] = "rodando"
        rodando += 1
        projetos._salvar(p)


def custo_por_item(projeto_id: int) -> dict[str, float]:
    """O que cada item do projeto gastou com agentes, somando as tentativas e as resoluções de conflito."""
    rows = db.q("""SELECT j.ticket->>'item' AS item, coalesce(sum(a.cost_usd), 0)::float AS s FROM agent_runs a
                     JOIN jobs j ON j.id = a.job_id WHERE j.ticket->>'kind' = 'projeto' AND j.ticket->>'projeto' = %s
                     GROUP BY 1""", str(projeto_id))
    return {str(r["item"]): float(r["s"] or 0) for r in rows if r.get("item")}


def estimativas(p: dict, custos: dict[str, float]) -> dict[str, float]:
    """O custo esperado de cada item que não terminou (esteira nova reserva_estimativa). A base são os itens feitos da
    mesma classe (marco ou comum: o marco e a recompilação custam bem mais) ou, sem nenhum, todos os feitos. Com turnos
    no item, a mediana do custo por turno da base vezes os turnos; sem, a mediana do custo por item da base. Sem item
    feito, nada: não há base, e a reserva é zero como antes."""
    feitos = [i for i in p["itens"] if i["status"] == "feito"]
    if not feitos:
        return {}

    def mediana(xs: list[float]) -> float:
        xs = sorted(xs)
        return (xs[len(xs) // 2] + xs[(len(xs) - 1) // 2]) / 2 if xs else 0.0

    out = {}
    for i in p["itens"]:
        if i["status"] == "feito":
            continue
        base = [f for f in feitos if bool(f.get("marco")) == bool(i.get("marco"))] or feitos
        por_item = mediana([custos.get(f["id"], 0.0) for f in base])
        por_turno = [custos.get(f["id"], 0.0) / f["turnos"] for f in base if isinstance(f.get("turnos"), int) and f["turnos"] > 0]
        t = i.get("turnos")
        out[i["id"]] = t * mediana(por_turno) if por_turno and isinstance(t, int) and t > 0 else por_item
    return out


def reserva_por_estimativa(p: dict) -> float:
    """O que os itens rodando ainda devem gastar: a estimativa de cada um menos o que ele já gastou, nunca abaixo de zero.
    A reserva de antes (a média dos feitos vezes os rodando) contava de novo o que eles já tinham gastado, que já está no
    gasto do projeto, e segurava o despacho com folga no teto (DW3, 03/11 e 04/11)."""
    custos = projetos.custo_por_item(p["id"])
    est = projetos.estimativas(p, custos)
    return sum(max(0.0, est.get(i["id"], 0.0) - custos.get(i["id"], 0.0)) for i in p["itens"] if i["status"] == "rodando")


# Os avisos de gasto do projeto (fração do teto): uma vez por projeto e por nível, enquanto o orquestrador não reinicia.
ALERTAS_GASTO = (0.5, 0.9)
_alertados: dict[int, set[float]] = {}


def alertar_gasto(p: dict, g: float) -> list[float]:
    """Os níveis do teto que o gasto acabou de passar (avisados no log do projeto, com o que falta para concluir)."""
    teto = float(p["teto_usd"] or 0)
    if teto <= 0:
        return []
    ja = projetos._alertados.setdefault(p["id"], set())
    novos = [n for n in projetos.ALERTAS_GASTO if g >= n * teto and n not in ja]
    for n in novos:
        ja.add(n)
        falta = sum(projetos.estimativas(p, projetos.custo_por_item(p["id"])).values())
        db.log("projetos", f"projeto #{p['id']}: gasto US$ {g:.2f}, {n:.0%} do teto de US$ {teto:.2f}; a estimativa do que falta "
               f"é US$ {falta:.2f}", "warn")
    return novos


def _teto_geral(p: dict, job_id: int) -> bool:
    """O teto que parou o job vale para todos os itens: o do projeto ou o do mês do cliente."""
    if projetos.gasto(p["id"]) >= float(p["teto_usd"]):
        return True
    from . import budget  # budget importa este módulo

    cliente = db.one("SELECT c.id, c.limits FROM jobs j JOIN clients c ON c.id = j.client_id WHERE j.id = %s", job_id)
    mes = budget._num(((cliente or {}).get("limits") or {}).get("month_usd"))
    return bool(cliente and mes is not None and budget.month_spent(cliente["id"]) >= mes)
