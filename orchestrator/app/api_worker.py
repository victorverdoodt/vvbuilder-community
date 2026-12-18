"""A API dos workers (execution plane): heartbeat, claim dos passos, eventos, artefatos, conclusão e checkpoint."""

from __future__ import annotations

import os

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from . import agent_keys, ambiente, parada, benchmark, clients, contas, cotas, db, limites, drenagem, fatos, fila_sombra, github, gitlab_repo, largada, leases, extensoes, notas_gerente, observability, projetos, provedor_worker, recursos, rodadas, roteador


router = APIRouter()


def worker_auth(request: Request) -> str | None:
    """Worker do Compose (None, token compartilhado) ou máquina pareada pelo certificado mTLS (o nome dela)."""
    return extensoes.identidade(request)


class Heartbeat(BaseModel):
    name: str
    capabilities: list[dict] = []
    repos: list[str] = []
    tenant: bool | None = None
    # X25519: o painel cifra para ela as chaves dos agentes coladas lá (agent_keys.py).
    public_key: str | None = None
    # ML-KEM-768 (envelope v2, pós-quântico): o painel e os outros workers cifram com as duas quando ela vem.
    public_key_pq: str | None = None
    # CPU, memória, passos rodando e vagas esperando a admissão (worker/vvbuilder_worker/carga.py).
    carga: dict | None = None
    # O maior sandbox que a máquina dá a um passo (MB): o item que declara memória só vai para quem comporta.
    comporta_mb: int | None = None
    # O OpenSSL do worker e se ele oferece a troca de chaves híbrida pós-quântica (worker conexao.tls_local).
    tls: dict | None = None
    # x86_64, arm64: os jobs de um item ficam na arquitetura em que ele começou (recursos.py).
    arch: str | None = None
    # Um id por processo do worker: a drenagem vale para o processo que estava no ar (drenagem.py).
    boot: str | None = None
    drenando: bool | None = None
    pausando: bool | None = None
    # O teste das chaves coladas no painel no provedor (worker agent_keys.testar): variável -> {ok, status, erro, em}.
    chaves: dict[str, dict] = {}
    # Os limites de uso dos planos lidos do provedor (worker limites.py): janela, uso, reset e saldo.
    limites: list[dict] = []
    # As formas de entrar das CLIs da máquina, dos manifestos dos kits (worker autenticacao.py; orchestrator autenticacao.py).
    autenticacao: dict[str, dict] = {}
    # Os jobs com sandbox de pé na máquina: os que já terminaram voltam em "encerrados", e o worker tira o sandbox
    # deles sem esperar o tempo ocioso do worker (o job 313 do DW3 falhou e o contêiner ficou de pé, ocioso).
    sandboxes: list[int] = []
    # Os jobs com pasta no disco da máquina: os terminados há mais de RETENCAO_DIAS voltam em "limpar_pastas" e o
    # worker apaga a pasta, guardando a mídia da evidência (worker/vvbuilder_worker/disco.py).
    pastas: list[int] = []
    # Os passos que a máquina roda agora (ids): o passo em estado desconhecido dela que não está aqui parou (parada.py).
    # None no worker antigo, que não manda a lista: aí a falta não prova nada.
    passos: list[int] | None = None
    # As ferramentas de kit da máquina, com o plugin de cada uma (worker relay_portao.kits_do_relay): as regras da
    # esteira (GET /api/esteira/regras) listam por elas os plugins instalados e o plugin:<id>/* de cada um.
    kits: list[dict] = []


@router.post("/api/worker/heartbeat")
def heartbeat(body: Heartbeat, who: str | None = Depends(worker_auth)):
    extensoes.conferir_nome(who, body.name)
    db.q("INSERT INTO workers (name, last_seen, info) VALUES (%s, now(), %s) ON CONFLICT (name) DO UPDATE SET last_seen = now(), info = EXCLUDED.info",
         body.name, db.j(body.model_dump()))
    limites.gravar(body.name, body.limites)  # antes das cotas: a cota registrada já leva a hora em que volta
    cotas.dos_testes(body.chaves)
    parada.da_maquina(body.name, body.passos)
    for name in body.repos:
        # Os repositórios de exemplo do worker entram como locais (sem GitHub).
        db.q("INSERT INTO repos (name, kind) VALUES (%s, 'local') ON CONFLICT (name) DO NOTHING", name)
    # Quem já tem credenciais de agente cifra uma cópia para as máquinas recém-pareadas.
    ready = any(c.get("installed") and c.get("configured") and c.get("id") != "simulado" for c in body.capabilities)
    return {"ok": True, "handoffs": extensoes.entregas_pendentes(body.name) if ready or who is None else [],
            "agent_keys": agent_keys.for_worker(body.name), "repassar": agent_keys.a_repassar(body.name), "drenar": drenagem.drenando(body.name), "pausar": drenagem.pausando(body.name),
            "encerrados": encerrados(body.sandboxes), "limpar_pastas": limpar_pastas(body.pastas), "contas": contas.para_worker(body.name),
            "conversas_em_paralelo": conversas_em_paralelo()}


def conversas_em_paralelo() -> int:
    """Quantos turnos de conversa do painel rodam juntos (regra conversas_em_paralelo, PUT /api/settings)."""
    try:
        return max(1, int(db.settings().get("conversas_em_paralelo") or 3))
    except (TypeError, ValueError):
        return 3


def encerrados(jobs: list[int]) -> list[int]:
    """Dos jobs com sandbox na máquina, os que não andam mais: fora dos estados em andamento e sem passo na fila ou
    rodando. Um passo novo (uma continuação, a release) cria o sandbox de novo.

    O caso do benchmark que ainda espera o passo oracle também fica: entre o deliver e o tick que enfileira o oracle, o
    job fica sem passo, e o worker removia o sandbox enquanto o oracle chegava ("container is marked for removal",
    rodada 8 de 07/11, job 440)."""
    if not jobs:
        return []
    bench = ("AND NOT EXISTS (SELECT 1 FROM bench_results b WHERE b.job_id = j.id AND b.status IN ('running', 'oracle'))"
             if db.one("SELECT to_regclass('bench_results') IS NOT NULL AS ok")["ok"] else "")
    rows = db.q(f"""SELECT j.id FROM jobs j WHERE j.id = ANY(%s)
                    AND j.status NOT IN ('queued', 'running', 'awaiting_approval', 'awaiting_answer', 'paused', 'conversa')
                    AND NOT EXISTS (SELECT 1 FROM tasks t WHERE t.job_id = j.id AND t.status IN ('queued', 'running'))
                    {bench}""",
                [int(j) for j in jobs[:500]])
    return sorted(r["id"] for r in rows)


RETENCAO_DIAS = float(os.environ.get("VVBUILDER_RETENCAO_DIAS") or "2")
# Job entregue com PR que o VVBuilder não viu entrar (o merge feito no GitHub não marca "merged"): a pasta fica mais.
RETENCAO_PR_DIAS = 14.0


def limpar_pastas(jobs: list[int]) -> list[int]:
    """Das pastas de job na máquina, as que podem sair: o job não anda mais (como em encerrados) há mais de
    RETENCAO_DIAS, ou de RETENCAO_PR_DIAS quando tem PR aberto. Job que o banco não conhece fica (outro orquestrador?)."""
    if not jobs:
        return []
    rows = db.q("""SELECT j.id FROM jobs j WHERE j.id = ANY(%s)
                    AND j.status NOT IN ('queued', 'running', 'awaiting_approval', 'awaiting_answer', 'paused', 'conversa')
                    AND NOT EXISTS (SELECT 1 FROM tasks t WHERE t.job_id = j.id AND t.status IN ('queued', 'running'))
                    AND j.updated_at < now() - make_interval(secs => %s)
                    AND (j.status <> 'delivered' OR j.result->'delivery'->>'pr_url' IS NULL
                         OR coalesce((j.result->'delivery'->>'merged')::boolean, false)
                         OR j.updated_at < now() - make_interval(secs => %s))""",
                [int(j) for j in jobs[:5000]], RETENCAO_DIAS * 86400, RETENCAO_PR_DIAS * 86400)
    return sorted(r["id"] for r in rows)


# A ordem em que a fila sai: deploy e release antes da documentação, a análise de um erro antes de um job de
# desenvolvimento; num job de desenvolvimento, o passo mais perto da entrega primeiro (a revisão, depois a correção, e só
# então o código de um job novo: no DW3 a crítica esperava até 11 min por vaga no p90), e dentro de cada um, o mais antigo.
PRIORITY = ("CASE t.step WHEN 'deploy' THEN 0 WHEN 'release' THEN 0 WHEN 'app_tag' THEN 0 WHEN 'app_play' THEN 1 WHEN 'docs' THEN 1 WHEN 'conversa' THEN 1 WHEN 'analyze' THEN 2"
            " WHEN 'critique' THEN 3 WHEN 'fix' THEN 4 ELSE 5 END")
# Fila justa entre clientes: depois do deploy, da release e da tag do app (que passam na frente de tudo), a vaga vai ao
# cliente com menos passos rodando, e só então vale a prioridade do passo e a chegada. Um cliente com a fila cheia não
# segura os outros. Sem cliente (uma instalação só), todos empatam e a ordem é a de antes. Pede `t` (tasks) e `j` (jobs).
RODANDO_DO_CLIENTE = ("(SELECT count(*) FROM tasks tr JOIN jobs jr ON jr.id = tr.job_id"
                      " WHERE tr.status = 'running' AND jr.client_id IS NOT DISTINCT FROM j.client_id)")
ORDEM = f"t.step NOT IN ('deploy', 'release', 'app_tag'), {RODANDO_DO_CLIENTE}, {PRIORITY}, t.id"


class Claim(BaseModel):
    name: str
    # Faixa do worker: só pega esses passos (o worker roda uma faixa para os agentes e outra para deploy e docs,
    # para um agente demorado não segurar um deploy). Sem a lista, qualquer passo.
    steps: list[str] | None = None
    # Worker de um passo por vez (o antigo): pedir outro passo quer dizer que o que constava rodando nele morreu.
    # O worker com faixas manda false e avisa o reinício uma vez só, no /boot.
    requeue: bool = True


def revisor_atual(task: dict) -> None:
    """O modelo do Revisor de um job de projeto, resolvido quando o passo (re)começa: o modelo_revisor do item ou do
    projeto mudado depois de a revisão entrar na fila (um PATCH, a volta de uma pausa) vale já nesta execução."""
    ticket = (db.one("SELECT ticket FROM jobs WHERE id = %s", task["job_id"]) or {}).get("ticket") or {}
    if ticket.get("kind") != "projeto":
        return
    forte = projetos.modelo_revisor(ticket.get("projeto"), ticket.get("item"))
    who = task["payload"].get("reviewer") or {}
    alvo = forte or ticket.get("model")
    if alvo and who.get("model") != alvo:
        task["payload"]["reviewer"] = {**who, "model": alvo}
        db.q("UPDATE tasks SET payload = jsonb_set(payload, '{reviewer}', %s) WHERE id = %s", db.j(task["payload"]["reviewer"]), task["id"])
        db.event(task["job_id"], "info", f"{task['key']}: Revisor com {alvo} (modelo do item agora)", task["key"])


def modelo_atual(task: dict) -> None:
    """O modelo de um job de projeto, resolvido quando o passo (re)começa: o passo que entrou na fila antes de um PATCH do
    model do projeto (job #330 do DW3) roda com o modelo novo. O agente "auto" escolhe o modelo pelo roteador e fica
    como está."""
    row = db.one("SELECT agent, ticket FROM jobs WHERE id = %s", task["job_id"]) or {}
    ticket = row.get("ticket") or {}
    if ticket.get("kind") != "projeto" or row.get("agent") == roteador.AUTO or not ticket.get("projeto"):
        return
    try:
        p = db.one("SELECT model, itens FROM projetos WHERE id = %s", int(ticket["projeto"]))
    except Exception as e:  # sem o projeto, o passo segue com o modelo do payload
        db.log("projetos", f"job #{task['job_id']}: modelo do projeto não lido: {e}", "warn")
        return
    if p is None:
        return
    job = task["payload"].get("job") or {}
    # O "modelo" do item no backlog vale no Planner, no Coder e no Fixer; o do projeto, no resto.
    it = next((i for i in p.get("itens") or [] if str(i.get("id")) == str(ticket.get("item"))), None) if ticket.get("item") else None
    do_item = (it or {}).get("modelo") if task.get("step") in projetos.PASSOS_DO_MODELO_DO_ITEM else None
    alvo = do_item or p["model"] or None
    if (job.get("model") or None) == alvo:
        return
    task["payload"]["job"] = {**job, "model": alvo}
    db.q("UPDATE tasks SET payload = jsonb_set(payload, '{job,model}', %s) WHERE id = %s", db.j(alvo), task["id"])
    db.event(task["job_id"], "info", f"{task['key']}: com {alvo or 'o modelo padrão da CLI'} "
             + ("(o modelo do item agora)" if do_item else "(o modelo do projeto agora)"), task["key"])


def requeue_worker(name: str) -> None:
    """O que ainda consta como rodando no worker morreu junto com o processo (reinício, atualização: o boot limpa os
    sandboxes de antes): é a prova de parada (parada.py), e o passo volta para a fila, na mesma máquina."""
    parada.provar("t.worker = %s", name, prova=f"{name} reiniciou no meio do passo")


@router.post("/api/worker/boot")
def boot(body: Claim, who: str | None = Depends(worker_auth)):
    extensoes.conferir_nome(who, body.name)
    requeue_worker(body.name)
    # O worker que subiu de novo (atualizado ou reiniciado) é uma mudança de estado para o item parado por repetir o mesmo
    # estado (mesmo_estado.py).
    db.q("UPDATE workers SET boot_em = now() WHERE name = %s", body.name)
    return {"ok": True}


@router.post("/api/worker/claim")
def claim(body: Claim, who: str | None = Depends(worker_auth)):
    extensoes.conferir_nome(who, body.name)
    db.q("UPDATE workers SET last_seen = now() WHERE name = %s", body.name)
    if body.requeue:
        requeue_worker(body.name)
    if drenagem.drenando(body.name):
        return Response(status_code=204)  # esvaziando para atualizar: os passos que ele tem terminam, nenhum novo
    # Um job fica na máquina que pegou o primeiro passo (o diff e o checkout estão no disco dela) enquanto ela estiver
    # viva; se ela some, ou está drenada (drenagem.sql_solta), outra pega e refaz a pasta do checkpoint (leases.py). Um
    # repositório local (exemplo) só roda em quem o tem.
    task = db.one(
        f"""UPDATE tasks SET status = 'running', worker = %s, claimed_at = now(), heartbeat_at = now()
           WHERE id = (SELECT t.id FROM tasks t JOIN jobs j ON j.id = t.job_id LEFT JOIN repos r ON r.name = j.repo
                       WHERE t.status = 'queued' AND (%s::text[] IS NULL OR t.step = ANY(%s::text[]))
                         AND (j.worker IS NULL OR j.worker = %s OR NOT {leases.alive_sql('j.worker')} OR {drenagem.sql_solta('j.worker')}
                              OR {recursos.sql_migra('j')}
                              OR {recursos.sql_volta_arquitetura('j')} OR {ambiente.sql_foge('j')} OR {provedor_worker.sql_solta('t', 'j')})
                         AND {ambiente.sql_evita('j')}
                         AND NOT EXISTS (SELECT 1 FROM tasks td WHERE td.job_id = t.job_id AND td.desconhecido_em IS NOT NULL)
                         AND (r.kind IS DISTINCT FROM 'local' OR EXISTS (SELECT 1 FROM workers w WHERE w.name = %s AND w.info->'repos' ? r.name))
                         AND {recursos.sql_comporta('j', step='t.step')}
                         AND {recursos.sql_arquitetura('j')}
                         AND {provedor_worker.sql_pode('t')}
                         AND {recursos.sql_preferencia('j', 't')}
                         AND {recursos.sql_passo_da_arquitetura('t')}
                         AND {recursos.sql_worker_do_repo('r')}
                         AND {largada.sql_solta('t', 'j')}
                         AND (t.step <> 'conversa' OR (SELECT count(*) FROM tasks tc WHERE tc.step = 'conversa' AND tc.status = 'running') < %s)
                       ORDER BY {ORDEM} FOR UPDATE OF t SKIP LOCKED LIMIT 1)
           RETURNING id, job_id, key, step, payload""", body.name, body.steps, body.steps, body.name, body.name, body.name, body.name, body.name, body.name, body.name, body.name, body.name,
        *([body.name] if recursos.LEVES_PREFEREM else []), body.name, body.name,
        body.name,  # a conta do passo em provedor_worker.sql_pode (o worker que tem a pasta de login dela)
        conversas_em_paralelo() if body.steps is None or "conversa" in body.steps else 10**6)
    if task is None:
        return Response(status_code=204)
    db.event(task["job_id"], "step", f"{task['key']}: pego por {body.name}", task["key"])
    fila_sombra.registrar(task, body.steps)  # a camada global em sombra: o que ela poria na vaga
    if "_retomar_sessao" in task["payload"]:
        # A sessão do passo pausado (drenagem.py) vale para esta volta só: uma retomada depois disso recomeça.
        db.q("UPDATE tasks SET payload = payload - '_retomar_sessao' WHERE id = %s", task["id"])
    if task["step"] == "critique":
        revisor_atual(task)
    modelo_atual(task)
    moved_from = leases.take(task["job_id"], body.name)
    checkpoint = leases.checkpoint_info(task["job_id"])
    if checkpoint and checkpoint.get("forcar"):
        # A volta a uma rodada (rodadas.py) vale para este passo só: ele refaz a pasta, e o checkpoint dele segue normal.
        db.q("UPDATE job_checkpoints SET forcar = false WHERE job_id = %s", task["job_id"])
    if moved_from:
        db.event(task["job_id"], "info", f"{task['key']}: o job passou de {moved_from} (sem sinal, drenada ou sem memória para o item) para {body.name}; "
                                         + ("a pasta volta do checkpoint" if checkpoint else "sem checkpoint, a pasta começa do zero"), task["key"])
    try:
        repo = repo_for_worker(task["payload"]["job"]["repo"])
        # O cliente do job (não o do repositório hoje): o pedido de produção já aberto é no VVCloud de quando o job nasceu.
        job = db.one("SELECT client_id, (ticket->>'memoria_mb')::int AS memoria_mb FROM jobs WHERE id = %s", task["job_id"])
        client = clients.for_worker(job["client_id"] if job else None, task["step"])
        if extra := extensoes.pronto().credencial_do_passo.get(task["step"]):  # ex.: o login do cofre de lojas (ext_vvcloud.py)
            client = extra(client, task["payload"])
    except Exception as e:
        db.q("UPDATE tasks SET status = 'failed', error = %s, finished_at = now() WHERE id = %s", f"credencial do repositório: {e}", task["id"])
        parada.falha_de_inicio(task["job_id"], task["key"], body.name, f"credencial do repositório no claim: {e}")
        return Response(status_code=204)
    if repo["kind"] == "bench" and (caso := benchmark.caso_of_repo(repo["name"])):
        # Repositório do benchmark: o worker cria o repositório local do caso na primeira vez. A correção pronta só vai
        # para o agente simulado (testes sem chave); o oráculo vai só no passo oracle.
        repo["seed"] = benchmark.seed(caso)
        if repo["seed"].get("git"):  # SWE-bench: os gates sem contrato e o commit base da predição (worker swe.py)
            repo["swe"] = {"base": repo["seed"]["commit"], "instancia": caso}
        if task["payload"]["job"].get("agent") == "simulado" and task["step"] in ("plan", "code", "fix"):
            task["payload"]["bench_simulado"] = benchmark.simulated_payload(caso)
    recursos.marcar_arquitetura(task["job_id"], body.name, task["key"], task["step"])
    # A memória do item só nos passos que rodam o código dele (recursos.PASSOS_DA_MEMORIA); os outros, a comum do passo.
    memoria = (job or {}).get("memoria_mb") if recursos.pede_memoria(task["step"]) else None
    if memoria and not moved_from:
        w = db.one("SELECT (info->>'comporta_mb')::int AS mb FROM workers WHERE name = %s", body.name)
        if not w or (w["mb"] or 0) < memoria:
            db.event(task["job_id"], "info", f"{task['key']}: o item pede {memoria} MB e nenhuma máquina viva comporta; "
                                             f"{body.name} pegou com {(w or {}).get('mb') or '?'} MB", task["key"])
    return {"id": task["id"], **task["payload"], "key": task["key"], "repo": repo, **({"client": client} if client else {}),
            **({"memoria_mb": memoria} if memoria else {}), "fila": fila_do_passo(task),
            **({"checkpoint": {"base": checkpoint["base"], "task_key": checkpoint["task_key"], **({"forcar": True} if checkpoint.get("forcar") else {})}}
               if checkpoint else {})}


def fila_do_passo(task: dict) -> dict:
    """Para o ajuste adaptativo do worker (ajuste.py): quanto o passo esperou na fila e quantos do mesmo passo esperam.
    Só informação: um erro aqui não pode segurar o claim."""
    try:
        r = db.one("""SELECT EXTRACT(EPOCH FROM (t.claimed_at - t.created_at))::int AS fila_s,
                         (SELECT count(*) FROM tasks o WHERE o.status = 'queued' AND o.step = t.step)::int AS na_fila
                  FROM tasks t WHERE t.id = %s""", task["id"])
    except Exception:
        return {}
    return dict(r) if r else {}


def repo_for_worker(name: str) -> dict:
    """O que o worker precisa do repositório. O token do GitHub é de instalação, de 1 hora e só deste
    repositório; vai na resposta e não fica gravado nem no banco nem no disco do worker."""
    r = db.one("SELECT * FROM repos WHERE name = %s", name)
    if r is None:
        raise ValueError(f"repositório {name} não cadastrado")
    out = {"name": r["name"], "kind": r["kind"], "default_branch": r["default_branch"], "clone_url": r["clone_url"], "full_name": r["full_name"],
           "vvpost": {"project": r["vvpost_project"], "workspace": r["vvpost_workspace"], "environment": r["vvpost_environment"]}}
    if r["kind"] == "github":
        out["token"] = github.installation_token(r["connection_id"], r["full_name"])
    elif r["kind"] == "gitlab":
        out |= gitlab_repo.repo_para_worker(r)
    return out


class Lines(BaseModel):
    lines: list[str]


@router.post("/api/worker/tasks/{task_id}/events", dependencies=[Depends(worker_auth)])
def task_events(task_id: int, body: Lines, worker: str | None = None):
    # O ping do log também é o lease do passo (leases.py).
    task = leases.heartbeat(task_id, worker)
    if task is None:
        raise HTTPException(404)
    with db.pool.connection() as c:
        with c.cursor() as cur:
            cur.executemany("INSERT INTO job_events (job_id, kind, text, step) VALUES (%s, 'log', %s, %s)",
                            [(task["job_id"], line, task["key"]) for line in body.lines])
    # O worker para o passo quando vê o cancelamento aqui (manda log a cada segundo enquanto roda), e também quando o
    # passo deixou de ser dele (o lease venceu e outro worker pegou, ou voltou para a fila).
    lost = worker is not None and task["status"] != "cancelled" and (task["status"] != "running" or task["worker"] != worker)
    try:
        notas_gerente.alertar(task, body.lines)
    except Exception as e:  # noqa: BLE001 - o alerta ajuda, mas não segura o log
        db.log("notas", f"passo {task_id}: alerta do agente não lido: {e}", "warn")
    # As notas do gerente (notas_gerente.py) chegam ao passo que já roda: o worker grava o arquivo e a continuação as lê.
    return {"ok": True, "cancelled": task["status"] == "cancelled", "lost": lost, "notas_gerente": notas_gerente.do_job(task["job_id"])}


@router.post("/api/worker/logs", dependencies=[Depends(worker_auth)])
def worker_logs(body: Lines, source: str = "worker", level: str = "info"):
    with db.pool.connection() as c:
        with c.cursor() as cur:
            cur.executemany("INSERT INTO service_logs (source, level, text) VALUES (%s, %s, %s)", [(source[:60], level[:10], line[:8000]) for line in body.lines])
    return {"ok": True}


class ArtifactInput(BaseModel):
    name: str
    kind: str
    content: str


@router.post("/api/worker/tasks/{task_id}/artifacts", dependencies=[Depends(worker_auth)])
def task_artifact(task_id: int, body: ArtifactInput):
    task = db.one("SELECT job_id, key FROM tasks WHERE id = %s", task_id)
    if task is None:
        raise HTTPException(404)
    content = body.content
    if body.kind == "midia":
        # Fase 5 do canal: os bytes da mídia vão para os anexos (o volume ou o bucket), e o artefato guarda a referência.
        from . import canal
        content = canal.midia_do_artefato(task["job_id"], task["key"], body.name, content) or content
    db.q("INSERT INTO artifacts (job_id, task_id, name, kind, content) VALUES (%s, %s, %s, %s, %s)", task["job_id"], task_id, body.name, body.kind, content)
    # Esteira nova fatos_projeto: a seção "## Fatos" do caderno vai para o registro do projeto (fatos.py).
    fatos.do_artefato(task["job_id"], body.kind, body.content)
    return {"ok": True}


class Completion(BaseModel):
    ok: bool
    result: dict | None = None
    error: str | None = None
    # Quem terminou: o resultado de um worker que perdeu o lease (o passo voltou para a fila ou é de outro) não vale.
    worker: str | None = None


class Checkpoint(BaseModel):
    base: str
    ref: str | None = None
    patch: str = ""
    merge_head: str | None = None


@router.post("/api/worker/tasks/{task_id}/agent-runs", dependencies=[Depends(worker_auth)])
def task_agent_run(task_id: int, body: dict):
    """Uma execução do agente no passo (worker/observe.py): vai para o uso do painel e para o Langfuse."""
    if db.one("SELECT id FROM tasks WHERE id = %s", task_id) is None:
        raise HTTPException(404)
    return observability.record_run(task_id, body)


@router.post("/api/worker/tasks/{task_id}/complete", dependencies=[Depends(worker_auth)])
def task_complete(task_id: int, body: Completion):
    row = db.one("SELECT status, worker, extract(epoch FROM now() - claimed_at)::float AS durou_s, job_id, key FROM tasks WHERE id = %s",
                 task_id)
    if body.worker is not None:
        if row is None:
            raise HTTPException(404)
        if row["status"] != "cancelled" and (row["status"] != "running" or row["worker"] != body.worker):
            raise HTTPException(409, f"o passo não é mais de {body.worker} (lease vencido)")
    db.q("UPDATE tasks SET status = %s, result = %s, error = %s, finished_at = now() WHERE id = %s AND status <> 'cancelled'"
         " AND (%s::text IS NULL OR worker = %s)",
         "done" if body.ok else "failed", db.j(body.result or {}), body.error, task_id, body.worker, body.worker)
    if row is not None:
        parada.concluido(task_id, body.worker, row["status"])
        if (not body.ok and row["status"] == "running" and (body.error or "").startswith(parada.INFRA)
                and row["durou_s"] is not None and row["durou_s"] < parada.INICIO_S):
            parada.falha_de_inicio(row["job_id"], row["key"], body.worker or row["worker"],
                                   f"{body.error[:200]} ({row['durou_s']:.0f} s depois de pegar o passo)")
    return {"ok": True}


@router.get("/api/worker/tasks/{task_id}/repo-token")
def task_repo_token(task_id: int, who: str | None = Depends(worker_auth)):
    """Um token novo do repositório do passo, para o worker que o roda: o do claim pode vencer numa espera longa (o
    preparo do repositório antes do passo, preparo.py)."""
    row = db.one("SELECT t.status, t.worker, j.repo FROM tasks t JOIN jobs j ON j.id = t.job_id WHERE t.id = %s", task_id)
    if row is None:
        raise HTTPException(404)
    if row["status"] != "running" or (who is not None and row["worker"] != who):
        raise HTTPException(409, "o passo não está rodando nesta máquina")
    return {"token": repo_for_worker(row["repo"]).get("token")}


@router.post("/api/worker/tasks/{task_id}/pausar", dependencies=[Depends(worker_auth)])
def task_pausar(task_id: int, body: drenagem.Pausa):
    return drenagem.pausar_passo(task_id, body)


@router.post("/api/worker/tasks/{task_id}/checkpoint", dependencies=[Depends(worker_auth)])
def task_checkpoint(task_id: int, body: Checkpoint):
    """O estado da pasta do job depois de um passo (leases.py): base e patch, para outra máquina continuar."""
    task = db.one("SELECT job_id, key, worker FROM tasks WHERE id = %s", task_id)
    if task is None:
        raise HTTPException(404)
    if len(body.patch) > leases.CHECKPOINT_MAX:
        raise HTTPException(413, f"checkpoint de {len(body.patch)} bytes passa de leases.CHECKPOINT_MAX")
    db.q("""INSERT INTO job_checkpoints (job_id, base, ref, patch, merge_head, task_key, worker, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, now())
            ON CONFLICT (job_id) DO UPDATE SET base = EXCLUDED.base, ref = EXCLUDED.ref, patch = EXCLUDED.patch, merge_head = EXCLUDED.merge_head,
              task_key = EXCLUDED.task_key, worker = EXCLUDED.worker, forcar = false, updated_at = now()""",
         task["job_id"], body.base, body.ref, body.patch, body.merge_head, task["key"], task["worker"])
    rodadas.guardar(task["job_id"], task["key"], body.base, body.ref, body.patch, body.merge_head)
    return {"ok": True}


@router.get("/api/worker/jobs/{job_id}/checkpoint", dependencies=[Depends(worker_auth)])
def job_checkpoint(job_id: int):
    row = db.one("SELECT base, ref, patch, merge_head, task_key FROM job_checkpoints WHERE job_id = %s", job_id)
    if row is None:
        raise HTTPException(404)
    return row

