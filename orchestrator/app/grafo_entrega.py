"""A entrega: o PR, a vez de cada item no merge (por arquivo), o ensaio do merge e o juntar do item com os gates."""

from __future__ import annotations

import base64
import fnmatch
import json
import os
import time

from . import db, extensoes, github, gitlab_repo, graph, replicas, tickets, trem

# Status da revalidação de segurança que o worker devolve, para o evento que a pessoa lê.
ROTULOS = {"passed": "passou", "failed": "falhou", "unavailable": "indisponível"}


def job_branch(job: dict) -> str:
    repo = db.one("SELECT default_branch FROM repos WHERE name = %s", job["repo"])
    return repo["default_branch"] if repo else "branch principal"


def gates_failed(state: graph.State) -> graph.State:
    """Os gates de qualidade não passaram nem depois das correções: o job para sem PR."""
    failing = [k for k, g in state["gates"].get("gates", {}).items() if not g.get("ok")]
    db.set_job(state["job_id"], status="gates_failed", current_step=None)
    tickets.notify(state["job_id"], f"Parei sem abrir PR: {', '.join(failing) or 'os gates'} não passou depois de {state.get('fixes', 0)} "
                   f"correção(ões). Comente aqui o que ajustar, ou use Retomar em {tickets.link(state['job_id'])}")
    return {}


def deliver(state: graph.State) -> graph.State:
    job = graph.job_of(state)
    repo = db.one("SELECT kind, connection_id, full_name, default_branch, html_url FROM repos WHERE name = %s", job["repo"])
    if (motivo := graph.continuacao_sem_pr(job, repo)):
        db.set_job(job["id"], status="nothing_to_do", current_step=None)
        db.merge_result(job["id"], {"nothing": motivo})
        db.event(job["id"], "info", f"Não entreguei: {motivo}", "deliver")
        return {"delivery": {"sem_entrega": motivo}}
    extra = {"approvedBy": state["approval"].get("by")}
    if control := job.get("security_control"):
        extra["security_control"] = control
    r = graph.dispatch(job, "deliver", "deliver", extra)
    if control:
        proof = r.get("security") or {}
        db.event(job["id"], "info", f"Revalidação {control} · {ROTULOS.get(proof.get('status'), proof.get('status') or 'indisponível')} · {r.get('commit', '')}", "deliver")
    if repo and repo["kind"] == "github" and repo["connection_id"]:
        pr = github.open_pull_request(repo["connection_id"], repo["full_name"], r["branch"], repo["default_branch"], job["title"], graph.pr_body(job, state, r, repo["full_name"]))
        r["pr_url"] = pr.get("html_url")
        r["pr_number"] = pr.get("number")
        db.event(job["id"], "info", f"PR aberto: {r['pr_url']}", "deliver")
        ticket = (db.one("SELECT ticket FROM jobs WHERE id = %s", job["id"]) or {}).get("ticket") or {}
        cont = ticket.get("continuacao") or {}
        tickets.notify(job["id"], f"Atualizei este PR com o pedido de @{cont.get('autor') or '?'} (job #{job['id']})." if cont
                       else f"Pronto para revisão: [PR #{r.get('pr_number')}]({r['pr_url']}).")
        if ticket.get("kind") == "projeto" and r.get("pr_number") and trem.do_job(ticket):
            # Trem de merge (trem.py): o PR espera o lote, que roda a suíte inteira uma vez e junta na ordem.
            r["no_trem"] = True
            db.event(job["id"], "info", f"O PR #{r['pr_number']} entra pelo trem de merge do projeto #{ticket.get('projeto')}: "
                     "espera o lote, que roda os gates inteiros uma vez com os outros PRs.", "deliver")
        elif ticket.get("kind") == "projeto" and r.get("pr_number"):
            # Projeto (projetos.py): o PR aprovado entra na branch principal, e o próximo item parte dele.
            if not graph.esperar_a_vez(job, ticket, repo, r):
                graph.juntar_item(job, repo, ticket, r)
    elif repo and repo["kind"] == "gitlab" and repo["connection_id"] and r.get("branch"):
        ticket = (db.one("SELECT ticket FROM jobs WHERE id = %s", job["id"]) or {}).get("ticket") or {}
        mr = gitlab_repo.abrir_mr(repo, r["branch"], repo["default_branch"], job["title"],
                                  gitlab_repo.corpo(graph.pr_body(job, state, {**r, "screenshots": None}), r, ticket, repo))
        r["pr_url"], r["pr_number"], r["mr"] = mr.get("web_url"), mr.get("iid"), True
        db.event(job["id"], "info", f"Merge request aberto: {r['pr_url']}", "deliver")
        tickets.notify(job["id"], f"Pronto para revisão: [merge request !{r.get('pr_number')}]({r['pr_url']}).")
    elif repo and repo["kind"] == "vvpost" and r.get("branch"):
        ticket = (db.one("SELECT ticket FROM jobs WHERE id = %s", job["id"]) or {}).get("ticket") or {}
        if ticket.get("kind") != "projeto" or not graph.esperar_a_vez(job, ticket, repo, r):
            # Workspace do VVPost: sem PR, a aprovação já é o merge. O item de projeto (na vez dele) e a execução avulsa
            # entram na principal do orquestrador, e o workspace os traz como vvbuilder/principal.
            graph.juntar_vvpost(job, repo, ticket, r)
    db.merge_result(job["id"], {"delivery": r})
    db.set_job(job["id"], status="delivered", current_step=None)
    app = graph.app_of(job) if extensoes.pronto().implantacao else None
    if app and r.get("pr_number"):
        # App de celular: sem homologação no VVCloud, o PR entra na default_branch e ela vai para a branch de produção,
        # onde o commit novo vira o pedido da versão (pipeline.poll_mobile), aprovado no painel do VVCloud.
        graph.promote(job, app, r, {"staging": app["default_branch"], "production": (app["mobile_release"] or {}).get("branch") or "main"}, app=True)
    return {"delivery": r}


ESPERA_VEZ_S = 15
# Na espera da vez, de quanto em quanto tempo o PR é olhado contra a principal (ensaiar_merge), e quantos ensaios no máximo.
ENSAIO_S = 60.0
ENSAIOS_MAX = 5
# A vez só segura quem divide arquivo com o dono (colide_com_o_dono; VVBUILDER_VEZ_POR_ARQUIVO, 0 volta a segurar todos).
VEZ_POR_ARQUIVO = (os.environ.get("VVBUILDER_VEZ_POR_ARQUIVO") or "1") != "0"
# Os arquivos que dois itens tocam sem colidir: os do gerente e os de acréscimo, que o deliver junta sem agente (worker
# conflito_gerente.PADRAO e UNIAO), mais os "conflitos.uniao" do vvbuilder.json da principal.
SEM_COLISAO_GERENTE = ["projeto/backlog.json", "backlog.json", "AGENTS.md", "*/AGENTS.md", "NOTAS-GERENTE.md",
                       "*/NOTAS-GERENTE.md", "docs/adr/*", "*/docs/adr/*"]
SEM_COLISAO_UNIAO = ["*.jsonl", "CHANGELOG.md", "*/CHANGELOG.md"]


def esperar_a_vez(job: dict, ticket: dict, repo: dict | None = None, r: dict | None = None) -> bool:
    """Fila de merge do projeto (projetos.dono_da_vez): o item que já conflitou várias vezes segura o merge dos vizinhos
    até entrar. Os outros esperam aqui, com o PR aberto, por no máximo projetos.VEZ_MAX_S; o painel mostra quem espera.
    Com o conflito adiantado (projetos.adiantar_conflitos), quem espera ensaia o merge com a principal nova a cada
    ENSAIO_S (ensaiar_merge): o conflito que dá para juntar sem agente entra na branch já com os gates, e o de código sai
    da fila na hora (devolve True, com r["conflito"]), para o job de resolução rodar enquanto o dono da vez não entra."""
    from . import projetos
    item = str(ticket.get("item") or "")
    inicio, avisado, ensaios, proximo_ensaio = time.time(), False, 0, time.time() + graph.ENSAIO_S
    colisao: dict = {}  # o dono e quando a interseção foi olhada
    try:
        while True:
            p = db.one("SELECT * FROM projetos WHERE id = %s", ticket.get("projeto"))
            dono = projetos.dono_da_vez(p["itens"]) if p else None
            if not dono or str(dono["id"]) == item:
                if avisado:
                    db.event(job["id"], "info", "A vez no merge passou: o merge segue.", "deliver")
                return False
            if time.time() - inicio > projetos.VEZ_MAX_S:
                db.event(job["id"], "info", f"Esperou {projetos.VEZ_MAX_S // 60} min a vez do item {dono['id']}: o merge segue sem ela.", "deliver")
                return False
            if graph.VEZ_POR_ARQUIVO and repo and r and r.get("pr_number") and \
                    (colisao.get("dono") != dono["id"] or time.time() - colisao.get("em", 0) >= graph.ENSAIO_S):
                colisao = {"dono": dono["id"], "em": time.time()}
                if not graph.colide_com_o_dono(repo, int(r["pr_number"]), dono):
                    db.event(job["id"], "info", f"O PR #{r['pr_number']} não divide arquivo com o do item {dono['id']} (o "
                             "dono da vez): o merge segue sem esperar.", "deliver")
                    return False
            if repo and r and r.get("pr_number") and projetos.adiantar_conflitos(p) and ensaios < graph.ENSAIOS_MAX \
                    and time.time() >= proximo_ensaio:
                proximo_ensaio = time.time() + graph.ENSAIO_S
                ensaio = graph.ensaiar_merge(job, repo, ticket, int(r["pr_number"]), ensaios + 1)
                if ensaio is not None:
                    ensaios += 1
                    if ensaio:
                        r["conflito"] = True
                        db.event(job["id"], "error", f"O ensaio do merge na espera da vez achou conflito com a "
                                 f"{repo['default_branch']}: {ensaio}. O item sai da fila e o conflito é resolvido já, "
                                 f"sem esperar o item {dono['id']} entrar.", "deliver")
                        return True
            if not avisado:
                avisado = True
                db.merge_result(job["id"], {"esperando_vez": {"item": dono["id"], "desde": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}})
                db.event(job["id"], "info", f"Na fila de merge: o item {dono['id']} já conflitou {projetos.n_conflitos(dono)} vezes e entra antes.", "deliver")
            if (db.one("SELECT status FROM jobs WHERE id = %s", job["id"]) or {}).get("status") == "cancelled" or replicas.lost(job["id"]):
                raise graph.Cancelled("deliver")
            time.sleep(graph.ESPERA_VEZ_S)
    finally:
        if avisado:
            db.q("UPDATE jobs SET result = result - 'esperando_vez' WHERE id = %s", job["id"])


def arquivos_do_pr(repo: dict, pr: int) -> set[str]:
    token = github.installation_token(repo["connection_id"], repo["full_name"])
    out: set[str] = set()
    for pagina in range(1, 31):  # o GitHub lista até 3000 arquivos
        lote = github.call("GET", f"/repos/{repo['full_name']}/pulls/{pr}/files?per_page=100&page={pagina}", token) or []
        out |= {f["filename"] for f in lote} | {f["previous_filename"] for f in lote if f.get("previous_filename")}
        if len(lote) < 100:
            break
    return out


# vvbuilder.json da principal por repositório: (quando, conteúdo); lido de novo a cada MANIFESTO_PRINCIPAL_S.
_MANIFESTO_PRINCIPAL: dict[str, tuple[float, dict]] = {}
MANIFESTO_PRINCIPAL_S = 120.0


def manifesto_da_principal(repo: dict) -> dict:
    """O vvbuilder.json do branch principal pelo GitHub ({} sem ele ou sem resposta), com um cache curto."""
    chave = repo["full_name"]
    agora = time.time()
    visto = graph._MANIFESTO_PRINCIPAL.get(chave)
    if visto and agora - visto[0] < graph.MANIFESTO_PRINCIPAL_S:
        return visto[1]
    try:
        token = github.installation_token(repo["connection_id"], repo["full_name"])
        c = github.call("GET", f"/repos/{repo['full_name']}/contents/vvbuilder.json?ref={repo['default_branch']}", token)
        dados = json.loads(base64.b64decode((c or {}).get("content") or "").decode() or "{}")
        dados = dados if isinstance(dados, dict) else {}
    except (github.GitHubError, ValueError, AttributeError):
        return visto[1] if visto else {}
    graph._MANIFESTO_PRINCIPAL[chave] = (agora, dados)
    return dados


def vagas_da_principal(nome_repo: str) -> dict[str, int]:
    """{grupo: maximo_no_worker} do vvbuilder.json da principal; o worker usa o menor entre ele e o da branch."""
    repo = db.one("SELECT kind, connection_id, full_name, default_branch FROM repos WHERE name = %s", nome_repo)
    if not repo or repo.get("kind") != "github" or not repo.get("connection_id"):
        return {}
    out: dict[str, int] = {}
    for g in ((graph.manifesto_da_principal(repo).get("test") or {}).get("grupos") or []):
        if isinstance(g, dict) and isinstance(g.get("nome"), str):
            m = g.get("maximo_no_worker")
            if isinstance(m, int) and not isinstance(m, bool) and 1 <= m <= 8:
                out[g["nome"]] = m
    return out


def sem_colisao(repo: dict) -> list[str]:
    padroes = (graph.SEM_COLISAO_GERENTE if graph.ARQUIVOS_DO_GERENTE is None else list(graph.ARQUIVOS_DO_GERENTE)) + graph.SEM_COLISAO_UNIAO
    try:
        token = github.installation_token(repo["connection_id"], repo["full_name"])
        c = github.call("GET", f"/repos/{repo['full_name']}/contents/vvbuilder.json?ref={repo['default_branch']}", token)
        extra = (json.loads(base64.b64decode((c or {}).get("content") or "").decode() or "{}").get("conflitos") or {}).get("uniao") or []
        padroes += [str(x) for x in extra if isinstance(x, str)]
    except (github.GitHubError, ValueError, AttributeError):
        pass
    return padroes


def colide_com_o_dono(repo: dict, pr: int, dono: dict) -> bool:
    """O PR do item que espera divide com o PR do dono da vez algum arquivo além dos que juntam sem agente (sem_colisao)?
    Sem o PR do dono (ele refaz do zero, ou a resolução está desligada) ou sem resposta do GitHub, conta como colisão: espera, como antes. O 35 do DW3
    esperou 55 min o 36 sem dividir arquivo com ele."""
    from . import projetos
    alvo = projetos.a_resolver(dono)  # o PR em que o dono resolve o conflito; None: ele refaz do zero, noutro PR
    pr_dono = (alvo or {}).get("pr")
    if not pr_dono or int(pr_dono) == pr:
        return True
    try:
        comuns = graph.arquivos_do_pr(repo, pr) & graph.arquivos_do_pr(repo, int(pr_dono))
        if not comuns:
            return False
        padroes = graph.sem_colisao(repo)
    except github.GitHubError:
        return True
    return any(not any(fnmatch.fnmatch(a, p) for p in padroes) for a in comuns)


def ensaiar_merge(job: dict, repo: dict, ticket: dict, pr: int, n: int) -> str | None:
    """Ensaio do merge na espera da vez: o PR que o GitHub diz que não junta mais (outro item entrou) é atualizado como no
    juntar_item. Devolve None sem ensaio (o PR junta, o GitHub não sabe ainda, ou o passo não rodou), "" quando a branch
    foi atualizada e o PR volta a juntar, ou o motivo do conflito que fica para o job de resolução."""
    try:
        info = github.pull_request(repo["connection_id"], repo["full_name"], pr)
    except github.GitHubError:
        return None
    if info.get("merged") or info.get("state") == "closed" or info.get("mergeable") is not False:
        return None
    extra: dict = {"juntar_principal": True}
    if graph.ARQUIVOS_DO_GERENTE is not None:
        extra["arquivos_do_gerente"] = graph.ARQUIVOS_DO_GERENTE
    com_gates = graph.juntar_com_gates(ticket)
    if com_gates:
        extra["com_gates"] = True
    try:
        a = graph.dispatch(job, f"deliver-ensaio-{n}", "deliver", extra)
        if not a.get("atualizado") and a.get("juntado") and com_gates:
            a = graph.gates_do_juntado(job, pr, n, a, chave=f"ensaio-{n}")
    except graph.StepFailed as e:
        db.event(job["id"], "warn", f"O ensaio do merge do PR #{pr} não rodou ({str(e)[:200]}); o item segue esperando a vez.", "deliver")
        return None
    if a.get("atualizado"):
        db.event(job["id"], "info", f"Ensaio do merge na espera da vez: a branch do PR #{pr} foi atualizada com a "
                 f"principal ({str(a.get('commit') or '')[:10]}), sem agente; o merge fica pronto para a vez.", "deliver")
        return ""
    return a.get("motivo") or "o merge com a principal não juntou"


# Quantas vezes o deliver de um item de projeto atualiza a branch com a principal antes de virar job de conflito
# (0 desliga).
ATUALIZAR_NO_DELIVER = 3


def juntar_item(job: dict, repo: dict, ticket: dict, r: dict) -> None:
    """O PR aprovado de um item de projeto entra na branch principal. Não junta porque a principal só mudou nos arquivos
    do gerente (o backlog, as notas) ou nos de acréscimo desde a branch: o worker junta a principal na branch, sem agente
    e sem refazer os gates (worker/vvbuilder_worker/steps.juntar_principal_no_deliver), e o merge tenta de novo, até
    ATUALIZAR_NO_DELIVER vezes. Com código mudado na principal (ou um conflito que sobra), o item vira o job de conflito
    de sempre (projetos.py)."""
    pr = int(r["pr_number"])
    for vez in range(graph.ATUALIZAR_NO_DELIVER + 1):
        try:
            github.merge_pull_request(repo["connection_id"], repo["full_name"], pr, job["title"])
            r["merged"] = True
            db.event(job["id"], "info", f"PR #{pr} juntado na {repo['default_branch']} (projeto #{ticket.get('projeto')})."
                     + (f" Antes, a branch foi atualizada com a principal {vez} vez(es), sem agente." if vez else ""), "deliver")
            if vez:
                r["atualizado_no_deliver"] = vez
            return
        except github.GitHubError as e:
            if github.transitorio(e):
                # 5xx ou sem resposta mesmo depois das esperas (github.ESPERAS_MERGE): é da máquina, não do item. O PR
                # fica aberto e o projeto tenta o merge de novo nos próximos ticks (projetos._fim_do_item), sem job novo.
                r["merge_pendente"] = str(e)[:300]
                db.event(job["id"], "warn", f"O GitHub não respondeu ao merge do PR #{pr} ({e}); o PR segue aberto e o "
                         "merge é tentado de novo, sem refazer o item.", "deliver")
                return
            if e.status not in (405, 409):
                db.event(job["id"], "error", f"O PR #{pr} não entrou na {repo['default_branch']}: {e}", "deliver")
                return
            erro = e
        if vez == graph.ATUALIZAR_NO_DELIVER:
            break
        extra: dict = {"juntar_principal": True}
        if graph.ARQUIVOS_DO_GERENTE is not None:
            extra["arquivos_do_gerente"] = graph.ARQUIVOS_DO_GERENTE
        com_gates = graph.juntar_com_gates(ticket)
        if com_gates:
            extra["com_gates"] = True
        a = graph.dispatch(job, f"deliver-atualizar-{vez + 1}", "deliver", extra)
        if not a.get("atualizado") and a.get("juntado") and com_gates:
            a = graph.gates_do_juntado(job, pr, vez + 1, a)
        if not a.get("atualizado"):
            db.event(job["id"], "info", f"O PR #{pr} conflitou e a branch não foi atualizada no deliver: {a.get('motivo') or 'sem motivo'}.", "deliver")
            break
        db.event(job["id"], "info", f"O PR #{pr} conflitou com a principal só em {', '.join(a.get('arquivos') or [])[:300]}: a branch foi "
                 f"atualizada no deliver ({str(a.get('commit') or '')[:10]}), sem agente; tentando o merge de novo.", "deliver")
        time.sleep(graph.ESPERA_MERGEABLE_S)
    # 405/409: o PR não junta (outro item do projeto entrou antes na mesma parte); o item volta sobre a branch nova.
    r["conflito"] = True
    db.event(job["id"], "error", f"O PR #{pr} não entrou na {repo['default_branch']}: {erro}", "deliver")


def juntar_vvpost(job: dict, repo: dict, ticket: dict, r: dict) -> None:
    """O item aprovado (de projeto ou execução avulsa) no workspace do VVPost entra na principal do orquestrador (principal_vvpost.juntar,
    squash, como o PR no GitHub). O conflito segue o caminho do 405/409 do GitHub: o item volta sobre a principal nova."""
    from . import principal_vvpost
    try:
        m = principal_vvpost.juntar({"name": job["repo"]}, job["id"], job["title"])
    except principal_vvpost.ErroPrincipal as e:
        if e.status == 409:
            r["conflito"] = True
        db.event(job["id"], "error", f"A branch {r['branch']} não entrou na {repo['default_branch']}: {e}", "deliver")
        return
    r["merged"], r["merge_commit"] = True, m["commit"]
    de = f", projeto #{ticket.get('projeto')}" if ticket.get("kind") == "projeto" else ""
    db.event(job["id"], "info", f"A branch {r['branch']} entrou na {repo['default_branch']} do VVBuilder ({m['commit'][:10]}{de}): "
             "o workspace a traz como vvbuilder/principal.", "deliver")


# O GitHub recalcula se o PR junta depois do push.
ESPERA_MERGEABLE_S = 3

# A principal que mudou código desde a branch do item também entra no deliver sem agente, desde que o conflito que sobrar
# seja só nos arquivos do gerente e nos de acréscimo: os gates rodam sobre o merge antes do envio (gates_do_juntado).
# O padrão (VVBUILDER_JUNTAR_COM_GATES, 1); juntar_com_gates no projeto vale acima dele.
JUNTAR_COM_GATES = (os.environ.get("VVBUILDER_JUNTAR_COM_GATES") or "1") != "0"


def juntar_com_gates(ticket: dict) -> bool:
    if ticket.get("kind") != "projeto":
        return False
    v = (db.one("SELECT juntar_com_gates FROM projetos WHERE id = %s", ticket.get("projeto")) or {}).get("juntar_com_gates")
    return graph.JUNTAR_COM_GATES if v is None else bool(v)


def gates_do_juntado(job: dict, pr: int, vez: int, a: dict, chave: str | None = None) -> dict:
    """O merge com a principal ficou na pasta do item (worker steps.juntar_principal_no_deliver): os gates rodam sobre
    ele e, passando, o worker envia. Falhando, o item segue para o job de conflito de sempre (DW3, 03/11: cada um custava
    20 a 40 min e US$ 2 a 4, quase sempre por um item que entrou antes em outra parte)."""
    sha = str(a["juntado"])
    codigo = ", ".join(a.get("codigo") or [])[:300]
    db.event(job["id"], "info", f"O PR #{pr} ficou atrás da principal, que mudou código ({codigo}); o merge juntou sem "
             f"agente ({sha[:10]}) e os gates rodam sobre ele antes do envio.", "deliver")
    try:
        g = graph.dispatch(job, f"gates-{chave or f'atualizar-{vez}'}", "gates", {"iteration": 1, "exige_head": sha})
    except graph.StepFailed as e:
        return {"atualizado": False, "motivo": f"os gates do merge com a principal não rodaram: {str(e)[:300]}"}
    if not g.get("ok"):
        falhou = ", ".join(k for k, v in (g.get("gates") or {}).items() if isinstance(v, dict) and not v.get("ok"))
        return {"atualizado": False, "motivo": f"os gates do merge com a principal falharam ({falhou or 'sem detalhe'})"}
    extra: dict = {"juntar_principal": True, "enviar_juntado": sha}
    return {**graph.dispatch(job, f"deliver-enviar-{chave or vez}", "deliver", extra), "arquivos": a.get("arquivos") or []}


def app_of(job: dict) -> dict | None:
    repo = db.one("""SELECT id, vvcloud_app, kind, connection_id, full_name, default_branch, mobile_release FROM repos
                     WHERE name = %s AND kind = 'github' AND connection_id IS NOT NULL""", job["repo"])
    return repo if repo and repo["mobile_release"] and not repo["vvcloud_app"] else None


def vvcloud_of(job: dict) -> dict | None:
    repo = db.one("SELECT id, vvcloud_app, vvcloud_service, kind, connection_id, full_name, default_branch, deploy_branches FROM repos WHERE name = %s", job["repo"])
    return repo if repo and repo["vvcloud_app"] else None


def after_deliver(state: graph.State) -> str:
    if (state.get("delivery") or {}).get("sem_entrega"):
        return "end"
    if extensoes.pronto().implantacao is None:  # sem extensão de entrega, o job termina no PR
        return "end"
    return "release" if graph.vvcloud_of(graph.job_of(state)) else "end"


def continuacao_sem_pr(job: dict, repo: dict | None) -> str | None:
    """A continuação (conversa.continuar) cujo PR foi fechado ou juntado enquanto ela rodava não entrega: o push iria
    para uma branch sem PR e o deliver abriria outro PR (o 373 do DW3 juntou o #43 vazio)."""
    cont = ((db.one("SELECT ticket FROM jobs WHERE id = %s", job["id"]) or {}).get("ticket") or {}).get("continuacao") or {}
    if not cont.get("pr") or not repo or repo.get("kind") != "github" or not repo.get("connection_id"):
        return None
    try:
        pr = github.pull_request(repo["connection_id"], repo["full_name"], int(cont["pr"]))
    except github.GitHubError:
        return None
    if pr.get("merged"):
        return f"o PR #{cont['pr']} já foi juntado; o pedido de @{cont.get('autor') or '?'} fica para um pedido novo"
    if pr.get("state") == "closed":
        return f"o PR #{cont['pr']} foi fechado sem merge; a continuação não abre outro PR"
    return None
