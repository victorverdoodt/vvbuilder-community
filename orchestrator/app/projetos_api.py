"""A API dos projetos: criar, ver, ajustar, retomar e cancelar, e a adoção de um job por um item."""

from __future__ import annotations

import re
import time

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from . import db, esteira_nova, faltantes, parada, projetos, recursos


# ------------------------------------------------------------------ API

class ProjetoInput(BaseModel):
    repo: str = Field(min_length=1, max_length=200)
    objetivo: str = Field(min_length=10, max_length=20000)
    agent: str | None = Field(default=None, max_length=40)
    # O modo de investigação só oferece o REA ao DeepSeek (worker/vvbuilder_worker/mcps.py).
    model: str | None = Field(default=None, max_length=120)
    teto_usd: float = Field(gt=0, le=5000)
    max_itens: int = Field(default=30, ge=1, le=200)
    # Passadas do Revisor (graph.revisor_passadas): "auto" é uma só em item pequeno, duas no resto.
    revisor_passadas: str | None = Field(default=None, pattern="^(1|2|auto)$")
    # Quando o item entra sem uma pessoa (graph.aprovacao_automatica): nunca, sem_importantes (padrão) ou sem_bloqueantes.
    aprovacao_automatica: str | None = Field(default=None, pattern="^(nunca|sem_importantes|sem_bloqueantes)$")
    # Itens prontos rodando juntos; 1 é um por vez. Mais que 2 só depois de medir no worker (CPU, memória e conflitos).
    paralelo: int = Field(default=1, ge=1, le=projetos.PARALELO_MAX)
    # Liga a ferramenta ver_frame (o agente continua no modelo do projeto; a visão é outro modelo, com custo no projeto).
    modelo_visao: str | None = Field(default=None, max_length=120, pattern=r"^[A-Za-z0-9._:/-]*$")
    # Chamadas de visão por passo; sem ele, metade do teto de turnos do passo (no mínimo o padrão do worker, 30).
    visao_max: int | None = Field(default=None, ge=1, le=300)
    # Os grupos de teste que já passaram com os mesmos arquivos não rodam de novo; o item que fecha um marco roda tudo.
    cache_gates: bool | None = None
    # O item desatualizado pela principal junta sem agente e roda os gates sobre o merge; null segue o padrão (ligado).
    juntar_com_gates: bool | None = None
    # O conflito sai na hora: resolução fora das vagas e ensaio do merge na espera da vez; null segue o padrão (ligado).
    adiantar_conflitos: bool | None = None
    # O trem de merge (trem.py): os PRs entram em lote, com os grupos "lote" do vvbuilder.json uma vez por lote. Desligado.
    trem: bool = False
    trem_lote: int | None = Field(default=None, ge=1, le=16)
    trem_espera_s: int | None = Field(default=None, ge=0, le=86400)
    # As mudanças da esteira nova ligadas no projeto (esteira_nova.MUDANCAS); [] volta à esteira de hoje.
    esteira_nova: list[str] | None = None
    note: str | None = Field(default=None, max_length=300)


def criar(body: ProjetoInput) -> dict:
    repo = db.one("SELECT kind, connection_id FROM repos WHERE name = %s", body.repo)
    if repo is None:
        raise HTTPException(400, f"Repositório {body.repo} não está cadastrado.")
    if repo["kind"] == "vvpost":
        # O workspace do VVPost (repo_vvpost.py): a principal fica no orquestrador, que lê o backlog e junta os itens
        # (principal_vvpost.py). Sem nenhum commit ainda, o projeto pede o repositório vazio antes.
        from . import principal_vvpost
        if not principal_vvpost.head({"name": body.repo}):
            raise HTTPException(409, f"{body.repo} ainda não tem a principal: mande o repositório pelo VVPost, ou cadastre-o vazio "
                                     "(POST /api/repos/vvpost com vazio) para o projeto começar do zero.")
    elif repo["kind"] != "github" or not repo["connection_id"]:
        raise HTTPException(400, "O projeto precisa de um repositório com a principal que o VVBuilder junta: do GitHub com conexão, "
                                 "ou o workspace do VVPost (ligado pela página do VVBuilder no VVPost).")
    if db.one("SELECT id FROM projetos WHERE repo = %s AND status IN ('planejando', 'executando')", body.repo):
        raise HTTPException(409, f"Já há um projeto em andamento em {body.repo}.")
    from . import esteira

    try:
        mudancas = esteira_nova.normalizar(body.esteira_nova or [])
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    agent = (body.agent or "").strip() or esteira.regras(body.repo)["default_agent"]
    p = db.one("""INSERT INTO projetos (repo, objetivo, agent, model, teto_usd, max_itens, revisor_passadas, paralelo, modelo_visao,
                  visao_max, cache_gates, note, aprovacao_automatica, juntar_com_gates, adiantar_conflitos, trem, trem_lote,
                  trem_espera_s, esteira_nova)
                  VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                  RETURNING *""",
               body.repo, body.objetivo.strip(), agent,
               (body.model or "").strip() or None, body.teto_usd, body.max_itens, body.revisor_passadas, body.paralelo,
               body.modelo_visao or None, body.visao_max, body.cache_gates, body.note, body.aprovacao_automatica,
               body.juntar_com_gates, body.adiantar_conflitos, body.trem, body.trem_lote, body.trem_espera_s, db.j(mudancas))
    assert p is not None
    job_id = projetos._criar_job(p, "planejamento", f"[projeto #{p['id']}] Planejar: {body.objetivo.strip().splitlines()[0]}", projetos.prompt_plano(p))
    db.q("UPDATE projetos SET plano_job = %s WHERE id = %s", job_id, p["id"])
    db.log("projetos", f"projeto #{p['id']} em {body.repo}: planejamento no job #{job_id}, teto US$ {body.teto_usd:.2f}")
    return {"id": p["id"], "plano_job": job_id}


def ver(projeto_id: int) -> dict:
    p = db.one("SELECT * FROM projetos WHERE id = %s", projeto_id)
    if p is None:
        raise HTTPException(404)
    dono = projetos.dono_da_vez(p["itens"])
    fila = db.q("""SELECT id AS job, ticket->>'item' AS item, result->'esperando_vez'->>'desde' AS desde FROM jobs
                   WHERE ticket->>'kind' = 'projeto' AND ticket->>'projeto' = %s AND status = 'running'
                     AND result ? 'esperando_vez' ORDER BY id""", str(projeto_id))
    from . import trem  # trem importa este módulo
    return {**p, "gasto_usd": projetos.gasto(projeto_id), "conflitos": projetos.conflitos(projeto_id), "trem_de_merge": trem.estado(p),
            "vez": {"item": dono["id"], "conflitos": projetos.n_conflitos(dono), "esperando": fila} if dono else None,
            "feitos": sum(1 for i in p["itens"] if i["status"] == "feito"), "total": len(p["itens"])}


class RetomarInput(BaseModel):
    teto_usd: float | None = Field(default=None, gt=0, le=5000)


class RecursoInput(BaseModel):
    """O gerente atende um pedido da esteira (faltantes.py): registra um recurso (tipo e ref) ou decide sem registrar."""
    tipo: str | None = Field(default=None, pattern="^(" + "|".join(faltantes.RECURSOS) + ")$")
    # repositório: dono/nome do GitHub (entra em /entrada/repos/ só leitura); página: a URL; arquivo e mídia: o nome em
    # /entrada; credencial: só o nome do segredo no worker; voz: "elevenlabs" ou o arquivo da narração em /entrada.
    ref: str | None = Field(default=None, max_length=500)
    descricao: str | None = Field(default=None, max_length=300)
    # A resposta sem recurso, para o item que pediu: prototipar (só produto), seguir (sem ele) ou parar (o projeto).
    item: str | None = Field(default=None, max_length=40)
    decisao: str | None = Field(default=None, pattern="^(prototipar|seguir|parar)$")


def registrar_recurso(projeto_id: int, body: RecursoInput) -> dict:
    p = db.one("SELECT * FROM projetos WHERE id = %s", projeto_id)
    if p is None:
        raise HTTPException(404)
    if body.decisao:
        if not body.item:
            raise HTTPException(422, "decisao pede o item que fez o pedido")
        try:
            feito = faltantes.responder(p, body.item, body.decisao)
        except ValueError as e:
            raise HTTPException(409, str(e)) from e
        if feito == "parar":
            projetos._parar(p, f"o gerente parou o projeto no pedido do item {body.item}")
            return projetos.ver(projeto_id)
        db.log("projetos", f"projeto #{projeto_id}: o gerente respondeu {feito} ao pedido do item {body.item}")
        voltaram = [body.item]
    else:
        if not body.tipo or not (body.ref or "").strip():
            raise HTTPException(422, "tipo e ref, ou item e decisao")
        if body.tipo == "repositorio" and not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", body.ref.strip()):
            raise HTTPException(422, "repositorio: dono/nome do GitHub")
        if body.tipo == "pagina" and not body.ref.strip().startswith(("http://", "https://")):
            raise HTTPException(422, "pagina: um endereço http(s)")
        voltaram = faltantes.registrar(p, {"tipo": body.tipo, "ref": body.ref.strip(), **({"descricao": body.descricao} if body.descricao else {}),
                                           "origem": "gerente"})
        db.log("projetos", f"projeto #{projeto_id}: recurso {body.tipo} {body.ref.strip()} registrado pelo gerente"
               + (f"; voltam para a fila: {', '.join(voltaram)}" if voltaram else ""))
    db.q("UPDATE projetos SET itens = %s, recursos = %s, pedidos = %s WHERE id = %s", db.j(p["itens"]), db.j(p.get("recursos") or []),
         db.j(p.get("pedidos") or []), projeto_id)
    return {**projetos.ver(projeto_id), "voltaram": voltaram}


def item_do_job(job_id: int) -> int | None:
    """O job que o item do projeto deste job segue agora (o atual dele), ou None."""
    ticket = (db.one("SELECT ticket FROM jobs WHERE id = %s", job_id) or {}).get("ticket") or {}
    if ticket.get("kind") != "projeto" or not ticket.get("item") or not ticket.get("projeto"):
        return None
    p = db.one("SELECT itens FROM projetos WHERE id = %s", ticket["projeto"]) or {}
    it = next((i for i in p.get("itens") or [] if i["id"] == ticket["item"]), None)
    return (it or {}).get("job_id")


def _modelo_atual(job_id: int, ticket: dict, p: dict) -> None:
    """O job retomado roda no modelo de agora do item ou do projeto. A troca do modelo do projeto (patch_projeto) só
    atualiza os jobs abertos: o que já tinha terminado (gates_failed) voltava no modelo antigo (vídeo, 11/11: o 648
    retomado depois da troca do Nemotron para o MiniMax seguia no Nemotron)."""
    novo = projetos.modelo_do_item(p["id"], ticket["item"]) or p.get("model")
    if not novo or novo == ticket.get("model"):
        return
    db.q("UPDATE jobs SET ticket = jsonb_set(ticket, '{model}', to_jsonb(%s::text)) WHERE id = %s", novo, job_id)
    db.event(job_id, "info", f"Retomado no modelo de agora do projeto: {ticket.get('model') or 'o padrão'} → {novo}.")


def adotar(job_id: int) -> str | None:
    """O Retomar de um job de uma tentativa anterior do item (POST /api/jobs/{id}/retry): o item passa a seguir esse job,
    sem despachar outro, e fica feito quando ele entrar. Sem isso, o projeto só via o job atual, e o retomado entregava
    sem marcar o item (no DW3, um ciclo de nada_a_fazer). O job atual que ainda roda fica nas tentativas como
    "substituido", sem contar. Devolve o que mudou, ou None (o job não é de item, ou o item já foi feito)."""
    ticket = (db.one("SELECT ticket FROM jobs WHERE id = %s", job_id) or {}).get("ticket") or {}
    if ticket.get("kind") != "projeto" or not ticket.get("item") or not ticket.get("projeto"):
        return None
    p = db.one("SELECT * FROM projetos WHERE id = %s", ticket["projeto"])
    if p is None or p["status"] in ("concluido", "cancelado"):
        return None
    _modelo_atual(job_id, ticket, p)
    it = next((i for i in p["itens"] if i["id"] == ticket["item"]), None)
    if it is not None and it["status"] == "parado" and it.get("job_id") == job_id:
        it["status"] = "rodando"  # o job do item parado no teto dele foi retomado pelo botão do job
        projetos._salvar(p)
        return None
    if it is None or it["status"] == "feito" or (it["status"] == "rodando" and it.get("job_id") == job_id):
        return None
    tentativas = [t for t in it.get("tentativas", []) if t.get("job_id") != job_id]
    if it["status"] in ("rodando", "parado") and it.get("job_id"):
        tentativas.append({"job_id": it["job_id"], "status": "substituido", "por": job_id})
    it["tentativas"], it["status"], it["job_id"] = tentativas, "rodando", job_id
    # O job já conta como rodando: o tick que vier antes de o grafo andar não o lê como mais uma falha do item.
    db.q("UPDATE jobs SET status = 'running', updated_at = now() WHERE id = %s", job_id)
    projetos._salvar(p)
    texto = f"projeto #{p['id']}: o item {it['id']} adotou o job #{job_id}, retomado (sem despachar outro)"
    db.log("projetos", texto)
    return texto


def refazer_job(job_id: int) -> None:
    """O job que falhou no worker com o código aprovado (falha_infra) volta do último checkpoint, como o Retomar do job."""
    parada.exigir_parados(job_id)
    db.q("DELETE FROM tasks WHERE job_id = %s AND status IN ('failed', 'cancelled')", job_id)
    db.q("UPDATE jobs SET result = result - 'falha_infra', status = 'running', updated_at = now() WHERE id = %s", job_id)
    db.event(job_id, "info", "O projeto foi retomado: o job continua de onde parou (falha do worker, sem gastar tentativa).")
    if projetos._start is None:
        return
    # O job marcado como falho logo antes ainda pode estar soltando o condutor (conducao.drive grava a falha e só então sai):
    # o 409 de "já está rodando" passa em alguns segundos.
    for n in range(20):
        try:
            projetos._start(job_id)
            return
        except HTTPException as e:
            if e.status_code != 409 or n == 19:
                raise
            time.sleep(0.5)


def retomar(projeto_id: int, body: RetomarInput) -> dict:
    p = db.one("SELECT * FROM projetos WHERE id = %s", projeto_id)
    if p is None:
        raise HTTPException(404)
    # O concluído sem item nenhum nunca leu o backlog (um backlog válido tem ao menos um item): volta como o parado.
    if p["status"] not in ("parado", "concluido"):
        raise HTTPException(409, "Só um projeto parado ou concluído é retomado.")
    if p["status"] == "concluido" and p["itens"]:
        # O concluído com itens volta quando a principal tem item novo (DW3, 25/11: o item 73 entrou no backlog depois do
        # fim, e o tick não relê projeto concluído). A releitura é a dos parados (_atualizar_vivos), agora mesmo.
        projetos._relido.pop(projeto_id, None)
        projetos._atualizar_vivos(p)
        if not any(i["status"] == "pendente" for i in p["itens"]):
            raise HTTPException(409, "O projeto concluído não tem item novo no backlog da principal.")
        db.q("UPDATE projetos SET finished_at = NULL WHERE id = %s", projeto_id)
    teto_usd = body.teto_usd or p["teto_usd"]
    if projetos.gasto(projeto_id) >= teto_usd:
        raise HTTPException(409, f"O projeto já gastou US$ {projetos.gasto(projeto_id):.2f}: suba o teto para retomar.")
    db.q("UPDATE projetos SET teto_usd = %s, motivo = NULL WHERE id = %s", teto_usd, projeto_id)
    # O Retomar do projeto é a pessoa: os disjuntores dos itens (parada.py) reabrem.
    parada.reabrir_projeto(projeto_id, "o Retomar do projeto")
    if not projetos.entrou(projetos._job(p["plano_job"])):
        p["teto_usd"] = teto_usd
        job_id = projetos._criar_job(p, "planejamento", f"[projeto #{projeto_id}] Planejar de novo", projetos.prompt_plano(p))
        db.q("UPDATE projetos SET status = 'planejando', plano_job = %s WHERE id = %s", job_id, projeto_id)
        return {"ok": True, "plano_job": job_id}
    if not p["itens"]:
        # O plano entrou, mas o projeto parou antes de ler o backlog: quem lê é o tick do planejamento, não a execução
        # (que, sem item nenhum, concluiria o projeto vazio).
        db.q("UPDATE projetos SET status = 'planejando', finished_at = NULL WHERE id = %s", projeto_id)
        return {"ok": True}
    # O item que ficou "rodando" com o job já terminado (o projeto parou antes de olhá-lo) conta o fim agora, para não
    # parar o projeto de novo no primeiro tick; o que falhou de vez volta com as tentativas zeradas, como os outros.
    for i in [i for i in p["itens"] if i["status"] in ("rodando", "parado") and i.get("job_id")]:
        job = projetos._job(i["job_id"])
        if job.get("status") == "failed" and job.get("falha_infra"):
            projetos.refazer_job(i["job_id"])
            continue
        if job.get("status") == "budget_exceeded":
            from . import budget  # budget importa este módulo

            budget.resume(i["job_id"])
            i["status"] = "rodando"
            continue
        projetos._fim_do_item(p, i)
    for i in p["itens"]:
        if i["status"] == "falhou":
            i["status"], i["tentativas"] = "pendente", []
        elif i["status"] == "parado" and i.pop("parado_por", None):
            i.pop("mesmo_estado", None)
            # Parou por tempo: volta com a contagem zerada, e a próxima tentativa ainda parte do checkpoint da última.
            i["status"] = "pendente"
            for t in i["tentativas"]:
                if t.get("status") == "tempo":
                    t["status"] = "tempo_retomado"
            if i["tentativas"]:
                i["herdar"] = i["tentativas"][-1]["job_id"]
    db.q("UPDATE projetos SET status = 'executando', itens = %s WHERE id = %s", db.j(p["itens"]), projeto_id)
    return {"ok": True}


def cancelar(projeto_id: int, by: str) -> dict:
    p = db.one("SELECT * FROM projetos WHERE id = %s", projeto_id)
    if p is None:
        raise HTTPException(404)
    if p["status"] in ("concluido", "cancelado"):
        raise HTTPException(409, "O projeto já terminou.")
    jobs = [j for j in [p["plano_job"], *(i["job_id"] for i in p["itens"] if i["status"] == "rodando")] if j]
    # O trem de merge que roda (trem.py) para também; os PRs que esperavam ficam abertos.
    jobs += [r["id"] for r in db.q("""SELECT id FROM jobs WHERE ticket->>'kind' = 'trem' AND ticket->>'projeto' = %s
                                      AND status IN ('queued', 'running')""", str(projeto_id)) or []]
    for job_id in jobs:
        db.q("UPDATE tasks SET status = 'cancelled', error = %s, finished_at = now() WHERE job_id = %s AND status IN ('queued', 'running')", f"cancelado por {by}", job_id)
        db.q("UPDATE jobs SET status = 'cancelled', current_step = NULL, updated_at = now() WHERE id = %s AND status <> ALL(%s)",
             job_id, ["cancelled", *projetos.ENTREGUE, *projetos.FALHOU])
    db.q("UPDATE projetos SET status = 'cancelado', motivo = %s, finished_at = now() WHERE id = %s", f"cancelado por {by}", projeto_id)
    return {"ok": True}


@projetos.router.post("/api/projetos", status_code=201)
def post_projeto(body: ProjetoInput):
    return projetos.criar(body)


@projetos.router.get("/api/projetos")
def list_projetos(limit: int = 20):
    return [projetos.ver(r["id"]) for r in db.q("SELECT id FROM projetos ORDER BY id DESC LIMIT %s", max(1, min(limit, 100)))]


@projetos.router.get("/api/projetos/{projeto_id}")
def get_projeto(projeto_id: int):
    return projetos.ver(projeto_id)


class AjusteInput(BaseModel):
    # Campo que o PATCH não conhece é 422, não ignorado em silêncio (o model e o teto_usd do DW3 sumiam).
    model_config = ConfigDict(extra="forbid")
    # O teto de gasto: vale no próximo passo; com o projeto parado pelo teto, subir o teto o retoma.
    teto_usd: float | None = Field(default=None, gt=0, le=5000)
    # O modelo do projeto, também nos jobs dele que estão rodando (vale no próximo passo); "" volta ao padrão da CLI.
    model: str | None = Field(default=None, max_length=120, pattern=r"^[A-Za-z0-9._:/-]*$")
    # "" volta ao padrão (o do repositório, senão "auto").
    revisor_passadas: str | None = Field(default=None, pattern="^(|1|2|auto)$")
    aprovacao_automatica: str | None = Field(default=None, pattern="^(|nunca|sem_importantes|sem_bloqueantes)$")
    paralelo: int | None = Field(default=None, ge=1, le=projetos.PARALELO_MAX)
    # "" desliga a visão.
    modelo_visao: str | None = Field(default=None, max_length=120, pattern=r"^[A-Za-z0-9._:/-]*$")
    # 0 volta ao automático (pelo teto de turnos do passo).
    visao_max: int | None = Field(default=None, ge=0, le=300)
    # "repo" volta a seguir o repositório.
    cache_gates: bool | str | None = Field(default=None)
    # "" volta ao modelo do projeto.
    modelo_revisor: str | None = Field(default=None, max_length=120, pattern=r"^[A-Za-z0-9._:/-]*$")
    # {"26": "deepseek/deepseek-v4-pro"}: o modelo do Revisor de itens já no projeto, inclusive o que está rodando (vale
    # na próxima revisão); "" tira. O backlog do repositório pode trocar de novo na releitura dos itens pendentes.
    modelo_revisor_itens: dict[str, str] | None = None
    # O teto de itens do backlog, que a próxima releitura (fim de item, retomar) confere.
    max_itens: int | None = Field(default=None, ge=1, le=200)
    # O Revisor começa junto com os gates (graph.revisor_junto), para medir contra o de depois da evidência.
    revisor_paralelo: bool | None = None
    # O item desatualizado pela principal junta sem agente e roda os gates sobre o merge (graph.juntar_com_gates); "padrao"
    # volta ao padrão (VVBUILDER_JUNTAR_COM_GATES).
    juntar_com_gates: bool | str | None = Field(default=None)
    # O conflito adiantado (adiantar_conflitos); "padrao" volta ao padrão (VVBUILDER_ADIANTAR_CONFLITOS).
    adiantar_conflitos: bool | str | None = Field(default=None)
    # O trem de merge (trem.py). Desligar não tira da fila os PRs que já esperam: o lote deles ainda sai.
    trem: bool | None = None
    # 0 volta ao padrão (trem.LOTE, trem.ESPERA_S).
    trem_lote: int | None = Field(default=None, ge=0, le=16)
    trem_espera_s: int | None = Field(default=None, ge=0, le=86400)
    # As mudanças da esteira nova ligadas no projeto (esteira_nova.MUDANCAS); [] volta à esteira de hoje.
    esteira_nova: list[str] | None = None


@projetos.router.patch("/api/projetos/{projeto_id}")
def patch_projeto(projeto_id: int, body: AjusteInput):
    """Muda o projeto em andamento; vale a partir do próximo passo de cada job."""
    if db.one("SELECT id FROM projetos WHERE id = %s", projeto_id) is None:
        raise HTTPException(404)
    if body.revisor_passadas is not None:
        db.q("UPDATE projetos SET revisor_passadas = %s WHERE id = %s", body.revisor_passadas or None, projeto_id)
    if body.paralelo is not None:
        db.q("UPDATE projetos SET paralelo = %s WHERE id = %s", body.paralelo, projeto_id)
    if body.aprovacao_automatica is not None:
        db.q("UPDATE projetos SET aprovacao_automatica = %s WHERE id = %s", body.aprovacao_automatica or None, projeto_id)
    if body.modelo_visao is not None:
        db.q("UPDATE projetos SET modelo_visao = %s WHERE id = %s", body.modelo_visao or None, projeto_id)
    if body.modelo_revisor is not None:
        db.q("UPDATE projetos SET modelo_revisor = %s WHERE id = %s", body.modelo_revisor or None, projeto_id)
    if body.modelo_revisor_itens:
        projetos._modelo_revisor_dos_itens(projeto_id, body.modelo_revisor_itens)
    if body.model is not None:
        modelo = body.model.strip() or None
        db.q("UPDATE projetos SET model = %s WHERE id = %s", modelo, projeto_id)
        db.q("""UPDATE jobs SET ticket = jsonb_set(ticket, '{model}', to_jsonb(%s::text)) WHERE ticket->>'kind' = 'projeto'
                AND ticket->>'projeto' = %s AND status IN ('queued', 'running', 'paused', 'awaiting_answer', 'awaiting_approval',
                'budget_exceeded')""", modelo, str(projeto_id))
    if body.revisor_paralelo is not None:
        db.q("UPDATE projetos SET revisor_paralelo = %s WHERE id = %s", body.revisor_paralelo, projeto_id)
    if body.max_itens is not None:
        db.q("UPDATE projetos SET max_itens = %s WHERE id = %s", body.max_itens, projeto_id)
        projetos._relido.pop(projeto_id, None)  # o próximo tick relê com o máximo novo (e limpa o aviso dos itens de fora)
    if body.visao_max is not None:
        db.q("UPDATE projetos SET visao_max = %s WHERE id = %s", body.visao_max or None, projeto_id)
    if body.juntar_com_gates is not None:
        if isinstance(body.juntar_com_gates, str) and body.juntar_com_gates != "padrao":
            raise HTTPException(422, 'juntar_com_gates: true, false ou "padrao"')
        db.q("UPDATE projetos SET juntar_com_gates = %s WHERE id = %s",
             body.juntar_com_gates if isinstance(body.juntar_com_gates, bool) else None, projeto_id)
    if body.adiantar_conflitos is not None:
        if isinstance(body.adiantar_conflitos, str) and body.adiantar_conflitos != "padrao":
            raise HTTPException(422, 'adiantar_conflitos: true, false ou "padrao"')
        db.q("UPDATE projetos SET adiantar_conflitos = %s WHERE id = %s",
             body.adiantar_conflitos if isinstance(body.adiantar_conflitos, bool) else None, projeto_id)
    if body.trem is not None:
        db.q("UPDATE projetos SET trem = %s WHERE id = %s", body.trem, projeto_id)
    if body.esteira_nova is not None:
        try:
            nomes = esteira_nova.normalizar(body.esteira_nova)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        db.q("UPDATE projetos SET esteira_nova = %s WHERE id = %s", db.j(nomes), projeto_id)
    if body.trem_lote is not None:
        db.q("UPDATE projetos SET trem_lote = %s WHERE id = %s", body.trem_lote or None, projeto_id)
    if body.trem_espera_s is not None:
        db.q("UPDATE projetos SET trem_espera_s = %s WHERE id = %s", body.trem_espera_s or None, projeto_id)
    if body.cache_gates is not None:
        if isinstance(body.cache_gates, str) and body.cache_gates != "repo":
            raise HTTPException(422, 'cache_gates: true, false ou "repo"')
        db.q("UPDATE projetos SET cache_gates = %s WHERE id = %s", body.cache_gates if isinstance(body.cache_gates, bool) else None, projeto_id)
    if body.teto_usd is not None:
        p = db.one("SELECT status, motivo FROM projetos WHERE id = %s", projeto_id)
        if p["status"] == "parado" and "teto" in str(p.get("motivo") or ""):
            projetos.retomar(projeto_id, projetos.RetomarInput(teto_usd=body.teto_usd))
        else:
            db.q("UPDATE projetos SET teto_usd = %s WHERE id = %s", body.teto_usd, projeto_id)
    return projetos.ver(projeto_id)


@projetos.router.post("/api/projetos/{projeto_id}/recursos")
def post_recurso(projeto_id: int, body: RecursoInput):
    """O gerente atende um pedido da esteira: registra um recurso ou decide (prototipar, seguir, parar)."""
    return registrar_recurso(projeto_id, body)


@projetos.router.post("/api/projetos/{projeto_id}/retomar")
def post_retomar(projeto_id: int, body: RetomarInput | None = None):
    return projetos.retomar(projeto_id, body or projetos.RetomarInput())


class CancelarInput(BaseModel):
    by: str = Field(default="painel", max_length=80)


@projetos.router.post("/api/projetos/{projeto_id}/cancelar")
def post_cancelar(projeto_id: int, body: CancelarInput | None = None):
    return projetos.cancelar(projeto_id, (body.by if body else "painel").strip() or "painel")


def _memoria(item: dict, item_id: str) -> int | None:
    if "arquitetura" in item and item["arquitetura"] not in ("fixa", "qualquer"):
        raise projetos.BacklogInvalido(f"{projetos.BACKLOG}: o item {item_id}: arquitetura é \"fixa\" ou \"qualquer\"")
    try:
        return recursos.do_item(item)
    except ValueError as e:
        raise projetos.BacklogInvalido(f"{projetos.BACKLOG}: o item {item_id}: {e}") from None
