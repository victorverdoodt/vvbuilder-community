"""As rotas do painel para os jobs: criar, listar, acompanhar, decidir, retomar e cancelar."""

from __future__ import annotations

import base64
import os
import re
from datetime import timezone
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, Field

from . import agent_keys, assumir, budget, central, cotas, db, diagnostico, extensoes, limites, esteira, metrics, observability, parada, passagem, projetos, replicas, roteador, saidas, tickets
from . import central_brief, conducao, notas_diff, notas_gerente, origem_repo
from .api_worker import ORDEM

router = APIRouter()


class JobInput(BaseModel):
    security_control: Literal["node-lock", "python-pins", "env-ignore", "explicit-nonroot", "osv", "gitleaks", "trivy"] | None = None
    title: str = Field(min_length=3, max_length=200)
    issue: str = Field(min_length=3, max_length=20000)
    repo: str
    agent: str | None = None
    max_fixes: int | None = Field(default=None, ge=0, le=5)
    require_approval: bool | None = None
    # Modo de investigação (mecanismos.py): o REA e o kit de PS1 no agente, só com modelo DeepSeek.
    investigacao: bool = False
    # Quem abriu: "central" quando foi a central do VVPost (central.py: tetos e disjuntor só para ela). Ou, como objeto
    # {caminho, remoto, projeto}, o repositório aberto no VVPost (origem_repo.py): fica no ticket e volta como `origem`.
    origem: Annotated[str, Field(max_length=120)] | dict | None = None
    # "documentacao": o pedido é só documentação (specs, diagramas, ADRs). O prompt de cada passo leva o escopo e os gates
    # conferem que o job mudou só documentos, sem a suíte (modo_doc.py). "codigo" é a esteira de sempre. Sem o modo, vale
    # o do repositório (esteira.yaml, desenvolver.modo), senão codigo.
    modo: Literal["codigo", "documentacao"] | None = None

    def quem(self) -> str | None:
        return self.origem if isinstance(self.origem, str) else None


class Decision(BaseModel):
    approved: bool
    by: str = Field(default="painel", max_length=120)
    note: str = Field(default="", max_length=2000)
    # Pedir mudança: não aprova nem recusa; a nota vai para o Fixer e a mudança volta para a revisão.
    changes: bool = False
    # Notas presas a uma linha do diff (notas_diff.py): com o pedir mudança, cada uma vai ao Fixer, pelo canal quando ligado.
    notas: list[notas_diff.NotaDiff] = Field(default_factory=list, max_length=notas_diff.NOTAS_MAX)



@router.get("/api/state")
def state():
    workers = db.q("SELECT name, last_seen, info, (now() - last_seen < interval '30 seconds') AS online FROM workers ORDER BY last_seen DESC")
    agents: dict[str, dict] = {}
    for w in workers:
        if not w["online"]:
            continue
        for cap in w["info"].get("capabilities", []):
            current = agents.get(cap["id"])
            if current is None or (cap["installed"] and cap["configured"] and not (current["installed"] and current["configured"])):
                agents[cap["id"]] = cap
    # O agente "auto" (roteador.py) aparece como mais uma opção: pronto quando alguma CLI de verdade está.
    ready = any(a["installed"] and a["configured"] and a["id"] != "simulado" for a in agents.values())
    auto = {"id": roteador.AUTO, "label": "Automático (modelo pela tarefa)", "installed": True, "configured": ready, "version": "roteador",
            "note": "o roteador escolhe a CLI e o modelo de cada passo" if ready else "nenhuma CLI com chave nos workers"}
    return {
        "workers": [{"name": w["name"], "online": w["online"], "last_seen": w["last_seen"], "tenant": w["info"].get("tenant"),
                     "carga": w["info"].get("carga")} for w in workers],
        "agents": [*agents.values(), auto] if agents else [],
        "roteador": roteador.NIVEIS_PADRAO,
        "repos": [r["name"] for r in db.q("SELECT name FROM repos WHERE kind NOT IN ('bench', 'externo') ORDER BY name")],
        "clients": [r["name"] for r in db.q("SELECT name FROM clients ORDER BY name")],
        "tenant_console": os.environ.get("TENANT_CONSOLE_URL"),
        "settings": db.settings(),
        "replicas": replicas.status(),
    }


@router.post("/api/jobs", status_code=201)
def create_job(body: JobInput):
    if db.one("SELECT 1 FROM repos WHERE name = %s", body.repo) is None:
        raise HTTPException(400, f"Repositório {body.repo} não está cadastrado.")
    central.exigir_abrir(body.quem())
    area = central_brief.exigir(body.issue, body.quem())
    irmas, sobreposicoes = [], []
    if area is not None:
        irmas = central_brief.irmas(body.repo)
        body.issue, sobreposicoes = central_brief.anexar(body.issue, irmas, area)
    s = esteira.regras(body.repo)
    modo = body.modo or (s.get("modo") if s.get("modo") in ("codigo", "documentacao") else "codigo")
    agent = body.agent or esteira.agente_padrao(body.repo, s)
    max_fixes = s["max_fixes"] if body.max_fixes is None else body.max_fixes
    approval = s["require_approval"] if body.require_approval is None else body.require_approval
    origem = central.origem_de(body.quem())
    ticket = {**({"security_control": body.security_control} if body.security_control else {}),
              **({"investigacao": True} if body.investigacao else {}), **({"area": area} if area else {}),
              **({"modo": modo} if modo != "codigo" else {}),
              **({"origem": o} if (o := origem_repo.limpar(body.origem)) else {})}
    job = db.one("INSERT INTO jobs (title, issue, repo, agent, max_fixes, require_approval, ticket, origem) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
                 body.title, body.issue, body.repo, agent, max_fixes, approval, db.j(ticket) if ticket else None, origem)
    assert job is not None
    db.event(job["id"], "info", f"Job criado {'pela central do VVPost' if origem else 'no painel'}: {body.title} ({body.repo}, agente {agent})"
             + (", no modo de investigação" if body.investigacao else "")
             + (", só documentação (sem código nem testes)" if modo == "documentacao" else ""))
    conducao.start(job["id"], None)
    return {"id": job["id"], **({"irmas": [{"id": f["id"], "titulo": f.get("title"), "area": f.get("area")} for f in irmas],
                                "sobreposicoes": sobreposicoes} if area is not None else {})}


@router.get("/api/jobs")
def list_jobs():
    jobs = db.q("""SELECT j.id, j.title, j.repo, j.agent, j.status, j.current_step, j.score, j.ticket, j.result->'delivery'->>'pr_url' AS pr_url,
                   c.name AS client, j.created_at, j.updated_at FROM jobs j LEFT JOIN clients c ON c.id = j.client_id ORDER BY j.id DESC LIMIT 100""")
    usage = observability.jobs_usage([j["id"] for j in jobs])
    for j in jobs:
        u = usage.get(j["id"]) or {}
        j.update({k: u.get(k) for k in ("cost_usd", "tokens_in", "tokens_out", "duration_s")}, origem=origem_repo.do_ticket(j["ticket"]))
    return jobs


@router.get("/api/jobs/page")
def page_jobs(page: int = 0, size: int = 20, status: str = "", repo: str = "", q: str = ""):
    """A lista de execuções do painel em páginas, com filtro por status (lista separada por vírgula), repositório e busca
    no título ou no número; traz os repositórios que já rodaram e quantas execuções há em cada status."""
    page, size = max(0, page), max(1, min(size, 100))
    statuses = [x for x in status.split(",") if x] or None
    like = f"%{q.strip()}%" if q.strip() else None
    where = """WHERE (%s::text[] IS NULL OR j.status = ANY(%s::text[])) AND (%s::text IS NULL OR j.repo = %s)
               AND (%s::text IS NULL OR j.title ILIKE %s OR j.id::text = %s)"""
    args = (statuses, statuses, repo or None, repo or None, like, like, q.strip().lstrip("#"))
    total = db.one(f"SELECT count(*) AS n FROM jobs j {where}", *args)
    jobs = db.q(f"""SELECT j.id, j.title, j.repo, j.agent, j.status, j.current_step, j.score, j.ticket, j.result->'delivery'->>'pr_url' AS pr_url,
                    EXISTS (SELECT 1 FROM canal_mensagens m WHERE m.job_id=j.id AND m.para='pessoa'
                            AND m.tipo='pergunta' AND m.estado='aberta') AS pergunta_pessoa,
                    c.name AS client, j.created_at, j.updated_at FROM jobs j LEFT JOIN clients c ON c.id = j.client_id {where}
                    ORDER BY j.id DESC LIMIT %s OFFSET %s""", *args, size, page * size)
    usage = observability.jobs_usage([j["id"] for j in jobs])
    for j in jobs:
        u = usage.get(j["id"]) or {}
        j.update({k: u.get(k) for k in ("cost_usd", "tokens_in", "tokens_out", "duration_s")}, origem=origem_repo.do_ticket(j["ticket"]))
    counts = {r["status"]: r["n"] for r in db.q("SELECT status, count(*) AS n FROM jobs GROUP BY status")}
    repos = [r["repo"] for r in db.q("SELECT DISTINCT repo FROM jobs ORDER BY 1")]
    return {"total": total["n"] if total else 0, "page": page, "size": size, "rows": jobs, "counts": counts, "repos": repos}


@router.get("/api/jobs/{job_id}/usage")
def job_usage(job_id: int):
    """Tokens, custo e tempo dos agentes do job, por passo, e o link do trace no Langfuse (observability.py)."""
    if db.one("SELECT id FROM jobs WHERE id = %s", job_id) is None:
        raise HTTPException(404)
    return observability.job_usage(job_id)


@router.get("/api/usage")
def usage(days: int = 30):
    return observability.usage(max(1, min(days, 365)))


@router.get("/api/metricas/passagem")
def metricas_passagem(dias: int = 14, repo: str | None = None):
    """A passagem entre etapas (passagem.py): tempo até a primeira edição e leituras, com e sem ela no prompt."""
    return passagem.comparar(max(1, min(dias, 365)), repo)


@router.get("/api/jobs/{job_id}/diagnostico")
def job_diagnostico(job_id: int):
    """Por que o job está parado e o tempo de cada passo, com a fila separada da execução (diagnostico.py)."""
    if (d := diagnostico.job(job_id)) is None:
        raise HTTPException(404, "Job desconhecido.")
    return d


@router.get("/api/projetos/{projeto_id}/diagnostico")
def projeto_diagnostico(projeto_id: int):
    """Por que cada item que não terminou está parado (diagnostico.py)."""
    if (d := diagnostico.projeto(projeto_id)) is None:
        raise HTTPException(404, "Projeto desconhecido.")
    return d


@router.get("/api/metricas/passagem/job/{job_id}")
def metricas_passagem_job(job_id: int):
    """Cada execução do job com a medida e a classe de cada chamada (leitura, edição, outro), para conferir a regra."""
    return passagem.execucoes(job_id)


@router.get("/api/metrics")
def performance(days: int = 30):
    """Desempenho da esteira no período (metrics.py): entregas, sem intervenção, reprovações em gate, tempo por job e passo."""
    return metrics.performance(max(1, min(days, 365)))


@router.get("/api/metrics/intervencoes")
def metricas_intervencoes(days: int = 30):
    """Correções antes da primeira intervenção humana, por projeto, com e sem as travas do gerente (metricas_intervencao.py)."""
    from . import metricas_intervencao
    return metricas_intervencao.intervencoes(max(1, min(days, 365)))


@router.get("/api/metrics/resumo")
def metricas_resumo(days: int = 7):
    """Os quatro números do alto de Uso e custo, na janela e na anterior do mesmo tamanho (metrics.resumo)."""
    return metrics.resumo(max(1, min(days, 365)))


@router.get("/api/jobs/{job_id}/security-history")
def security_history(job_id: int, after: int = 0):
    job = db.one("SELECT id, title, repo, agent FROM jobs WHERE id = %s", job_id)
    if not job:
        raise HTTPException(404)
    rows = db.q("SELECT id, at, step, kind FROM job_events WHERE job_id = %s AND id > %s ORDER BY id LIMIT 101",
                job_id, max(after, 0))
    tasks = db.q("SELECT id, step, status, worker, claimed_at, finished_at FROM tasks WHERE job_id = %s ORDER BY id", job_id)
    return {"job": job, "events": rows[:100], "more": len(rows) > 100, "tasks": tasks}


@router.get("/api/jobs/{job_id}")
def get_job(job_id: int, after: int = 0):
    job = db.one("SELECT * FROM jobs WHERE id = %s", job_id)
    if job is None:
        raise HTTPException(404)
    events = db.q("SELECT id, at, step, kind, text FROM job_events WHERE job_id = %s AND id > %s ORDER BY id LIMIT 2000", job_id, after)
    tasks = db.q("SELECT id, key, step, status, worker, error, created_at, claimed_at, finished_at FROM tasks WHERE job_id = %s ORDER BY id", job_id)
    artifacts = db.q(f"SELECT id, name, kind, {TAMANHO} AS size FROM artifacts WHERE job_id = %s ORDER BY id", job_id)
    # O repositório de onde o job veio (origem_repo.py), no alto e no job; no job, no lugar do texto da coluna origem
    # ("central") só quando há o objeto.
    origem = origem_repo.do_ticket(job.get("ticket"))
    if origem is not None:
        job["origem"] = origem
    return {"job": job, "events": events, "tasks": tasks, "artifacts": artifacts, "origem": origem}


MIDIA_TIPOS = ("image/gif", "image/png", "video/mp4", "video/webm")
# O tamanho de um artefato: o do anexo, quando ele guarda a referência do canal (canal.py, fase 5).
TAMANHO = """CASE WHEN content LIKE 'canal:%%' THEN coalesce((SELECT bytes FROM canal_anexos WHERE sha256 = substr(content, 7)), 0)
                  ELSE length(content) END"""


@router.get("/api/jobs/{job_id}/artifacts/{artifact_id}")
def get_artifact(job_id: int, artifact_id: int):
    a = db.one("SELECT name, kind, content FROM artifacts WHERE job_id = %s AND id = %s", job_id, artifact_id)
    if a is None:
        raise HTTPException(404)
    if a["kind"] == "screenshot" and a["content"].startswith("data:image/png;base64,"):
        return Response(base64.b64decode(a["content"].split(",", 1)[1]), media_type="image/png")
    # GIF e vídeo das evidências (worker midia.py): só os tipos que o worker aceita, servidos com o tipo deles.
    if a["kind"] == "midia" and a["content"].startswith("canal:"):
        # A mídia nos anexos do canal (canal.py, fase 5): o artefato só guarda a referência.
        from . import canal
        if (achado := canal.resolver(a["content"])) is None:
            raise HTTPException(410, f"{a['name']}: a mídia expirou ou não está mais nos anexos do canal")
        dados, mime = achado
        if mime in MIDIA_TIPOS:
            return Response(dados, media_type=mime, headers={"Content-Disposition": f'inline; filename="{re.sub(r"[^A-Za-z0-9._-]", "_", a["name"])[:120]}"',
                                                            "X-Content-Type-Options": "nosniff"})
    if a["kind"] == "midia":
        cabeca, _, corpo = a["content"].partition(",")
        mime = cabeca.removeprefix("data:").removesuffix(";base64")
        if mime in MIDIA_TIPOS and cabeca.endswith(";base64"):
            return Response(base64.b64decode(corpo), media_type=mime, headers={"Content-Disposition": f'inline; filename="{re.sub(r"[^A-Za-z0-9._-]", "_", a["name"])[:120]}"',
                                                                             "X-Content-Type-Options": "nosniff"})
    return Response(a["content"], media_type="text/plain; charset=utf-8")


@router.get("/api/jobs/{job_id}/rounds")
def job_rounds(job_id: int):
    """As rodadas do VVBuilder: a mudança (code ou fix-N) e os gates que rodaram depois dela."""
    tasks = {t["key"]: t for t in db.q("SELECT id, key, step, status, result, error, worker, claimed_at, finished_at FROM tasks WHERE job_id = %s", job_id)}
    arts = db.q(f"SELECT id, task_id, name, kind, {TAMANHO} AS size FROM artifacts WHERE job_id = %s ORDER BY id", job_id)
    by_task: dict[int, list] = {}
    for a in arts:
        by_task.setdefault(a["task_id"], []).append({k: a[k] for k in ("id", "name", "kind", "size")})

    def view(t: dict | None) -> dict | None:
        if t is None:
            return None
        return {"key": t["key"], "status": t["status"], "error": t["error"], "worker": t["worker"], "started": t["claimed_at"], "finished": t["finished_at"],
                "result": t["result"], "artifacts": by_task.get(t["id"], [])}

    out = []
    n = 0
    while True:
        change = tasks.get("code" if n == 0 else f"fix-{n}")
        gates = tasks.get(f"gates-{n}")
        if change is None and gates is None:
            break
        out.append({"iteration": n, "change": view(change), "gates": view(gates)})
        n += 1
    return out


@router.get("/api/jobs/{job_id}/logs")
def job_logs(job_id: int, step: str, after: int = 0):
    return db.q("SELECT id, at, kind, text FROM job_events WHERE job_id = %s AND step = %s AND id > %s ORDER BY id LIMIT 5000", job_id, step, after)


@router.post("/api/jobs/{job_id}/decision")
def decide(job_id: int, body: Decision):
    """Aprovar, recusar ou pedir mudança no job que aguarda aprovação. O pedido de mudança leva o comentário ou notas
    presas a uma linha do diff (notas: arquivo, linha, lado, texto e o trecho lido); cada nota vai ao Fixer e, com o
    mecanismo canal, vira uma mensagem aberta para ele, como os achados do Revisor (notas_diff.py)."""
    job = db.one("SELECT status FROM jobs WHERE id = %s", job_id)
    if job is None:
        raise HTTPException(404)
    if job["status"] != "awaiting_approval":
        raise HTTPException(409, "O job não está aguardando aprovação.")
    assumir.exigir_livre(job_id)
    if body.changes and (body.approved or (len(body.note.strip()) < 3 and not body.notas)):
        raise HTTPException(400, "Pedir mudança precisa do comentário ou de uma nota no diff com o que mudar (e não aprova).")
    for regra in extensoes.pronto().decisao:  # ex.: a regra de aprovação por cliente (só o cliente aprova)
        regra(job_id, body.model_dump(), "operador")
    conducao.start(job_id, body.model_dump())
    return {"ok": True}


class Answer(BaseModel):
    answer: str = Field(min_length=1, max_length=4000)
    by: str = Field(default="painel", max_length=120)


@router.post("/api/jobs/{job_id}/answer")
def answer(job_id: int, body: Answer):
    """A resposta à pergunta do Planner (Decisão:): o job volta para o Planner com ela."""
    job = db.one("SELECT status FROM jobs WHERE id = %s", job_id)
    if job is None:
        raise HTTPException(404)
    if job["status"] != "awaiting_answer":
        raise HTTPException(409, "O job não está esperando resposta.")
    conducao.start(job_id, {"answer": body.answer.strip(), "by": body.by.strip() or "painel"})
    return {"ok": True}


class Quem(BaseModel):
    by: str = Field(default="painel", max_length=120)


@router.post("/api/jobs/{job_id}/descartar")
def descartar(job_id: int, body: Quem | None = None):
    """Análise observada que não deve virar issue: fecha como "não é defeito", com quem decidiu."""
    job = db.one("SELECT status FROM jobs WHERE id = %s", job_id)
    if job is None:
        raise HTTPException(404)
    if job["status"] != "observed":
        raise HTTPException(409, "Só uma análise observada é descartada por aqui.")
    db.set_job(job_id, status="dismissed", current_step=None)
    db.event(job_id, "info", f"Observação descartada por {body.by if body else 'painel'}: nenhuma issue.")
    return {"ok": True}


# O que espera uma pessoa, para o bloco "Espera você" no topo das Execuções. Cada linha tem a ação no próprio painel.
ESPERA = {"awaiting_approval": "aprovar, pedir mudança ou recusar", "awaiting_answer": "responder a pergunta do Planner",
          "failed": "falhou por erro da esteira: Retomar", "release_failed": "o deploy falhou: Retomar",
          "budget_exceeded": "parou no teto de gasto: Retomar", "paused": "agentes parados: Retomar",
          "observed": "a análise abriria uma issue: Abrir agora ou Descartar"}


@router.get("/api/limites")
def limites_dos_planos() -> dict:
    """Os limites de uso de cada plano que o provedor disse (limites.py): a janela, o uso, o reset e o saldo, com o motivo
    quando o roteador deixa o provedor para o fim (ALTO por cento ou recusando)."""
    return {"alto": limites.ALTO, "itens": limites.para_painel()}


@router.get("/api/espera")
def espera():
    """O que precisa de uma pessoa agora: jobs nas situações de ESPERA (as de falha e observação dos últimos 7 dias),
    projetos parados e comentários no ticket que não saem. O total é o tamanho da lista."""
    jobs = db.q("""SELECT id, title, repo, status, updated_at FROM jobs WHERE status = ANY(%s)
                   AND (status IN ('awaiting_approval', 'awaiting_answer', 'budget_exceeded', 'paused') OR updated_at > now() - interval '7 days')
                   ORDER BY updated_at DESC LIMIT 100""", list(ESPERA))
    itens = [{"tipo": "job", "job_id": j["id"], "titulo": j["title"], "repo": j["repo"], "status": j["status"],
              "precisa": ESPERA[j["status"]], "desde": j["updated_at"]} for j in jobs]
    for p in db.q("SELECT id, repo, objetivo, motivo, created_at FROM projetos WHERE status = 'parado' ORDER BY id DESC LIMIT 20"):
        itens.append({"tipo": "projeto", "projeto_id": p["id"], "titulo": p["objetivo"][:200], "repo": p["repo"],
                      "precisa": f"projeto parado ({p['motivo'] or 'sem motivo'}): Retomar", "desde": p["created_at"]})
    for p in db.q("""SELECT id, repo, objetivo, aviso_backlog, created_at FROM projetos
                     WHERE status IN ('planejando', 'executando') AND aviso_backlog IS NOT NULL ORDER BY id DESC LIMIT 20"""):
        itens.append({"tipo": "projeto", "projeto_id": p["id"], "titulo": p["objetivo"][:200], "repo": p["repo"],
                      "precisa": f"backlog: {p['aviso_backlog']}", "desde": p["created_at"]})
    for m in saidas.problemas():
        itens.append({"tipo": "saida", "saida_id": m["id"], "job_id": m["job_id"], "titulo": m["texto"][:200], "repo": None,
                      "precisa": f"o comentário no ticket não sai ({m['tentativas']} tentativas: {(m['erro'] or '')[:160]}): esperar ou Retirar",
                      "desde": m["created_at"]})
    for w in agent_keys.invalidas():
        itens.append({"tipo": "chave", "repo": None, "titulo": f"chave {w['var']} inválida em {w['worker']}",
                      "precisa": f"o provedor recusou a chave {w['var']} colada no painel ({w['erro']}): cole outra em Regras",
                      "desde": w["em"]})
    for j in db.q("""SELECT id, title, repo, result->'alerta_agente' AS a FROM jobs WHERE result ? 'alerta_agente'
                     AND status <> ALL(%s) AND (result->'alerta_agente'->>'em')::timestamptz > now() - interval '2 hours'
                     ORDER BY id DESC LIMIT 20""", list(FINISHED)):
        a = j["a"] or {}
        itens.append({"tipo": "alerta", "job_id": j["id"], "titulo": j["title"], "repo": j["repo"],
                      "precisa": f"{a.get('passo')}: o agente escreveu \"{a.get('sinal')}\" ({str(a.get('trecho') or '')[:200]}): "
                                 "mande uma nota se ele saiu do rumo", "desde": a.get("em")})
    for j in db.q("""SELECT id, title, repo, result->'divisao' AS d FROM jobs WHERE result->'divisao'->>'estado' = 'em_revisao'
                     AND status <> ALL(%s) ORDER BY id DESC LIMIT 20""", list(FINISHED)):
        d = j["d"] or {}
        itens.append({"tipo": "divisao", "job_id": j["id"], "titulo": j["title"], "repo": j["repo"],
                      "precisa": f"a divisão do item {d.get('de')} muda o critério: junte (ou feche) o PR #{d.get('pr')} do backlog",
                      "desde": None})
    for c in cotas.ativas():
        itens.append({"tipo": "cota", "job_id": c["job_id"], "provedor": c["provedor"], "repo": None,
                      "titulo": f"cota esgotada em {c['provedor']}" + (f" ({c['modelo']})" if c["modelo"] else ""),
                      "precisa": f"cota esgotada em {c['provedor']} às {c['em'].astimezone(timezone.utc):%H:%M} UTC"
                                 + (f" ({c['erro']})" if c["erro"] else "")
                                 + (f"; o provedor diz que volta às {c['volta'].astimezone(timezone.utc):%H:%M} UTC de "
                                    f"{c['volta'].astimezone(timezone.utc):%d/%m}" if c.get("volta") else "")
                                 + ": recarregar a cota ou trocar o modelo",
                      "desde": c["em"]})
    return {"total": len(itens), "itens": itens}


@router.post("/api/cotas/{provedor}/liberar")
def liberar_cota(provedor: str, body: Quem | None = None):
    """O saldo voltou: tira a marca de cota esgotada do provedor (cotas.liberar)."""
    if not cotas.liberar(provedor, (body.by if body else "painel").strip() or "painel"):
        raise HTTPException(404, "Nenhuma cota esgotada registrada para esse provedor.")
    return {"ok": True}


@router.post("/api/saidas/{saida_id}/retirar")
def retirar_saida(saida_id: int, body: Quem | None = None):
    if not saidas.retirar(saida_id, body.by if body else "painel"):
        raise HTTPException(409, "O comentário já saiu ou já foi retirado.")
    return {"ok": True}


class RetryInput(BaseModel):
    # Correções a mais para o job que parou nos gates sem correções (o max_fixes é gravado na criação do job): ele volta no
    # Fixer, com o código e a sessão dele, em vez de rodar os mesmos gates de novo (DW3, 05/11: mais 1 correção no 421).
    mais_fixes: int = Field(default=0, ge=0, le=10)
    # "central" quando quem põe de volta é a central do VVPost: conta o teto de tentativas e não reabre o disjuntor da cadeia.
    by: str = Field(default="painel", max_length=120)
    # A orientação para a rodada que volta (vira nota do gerente, notas_gerente.py). No job que parou nos gates, nota sem
    # mais_fixes vale uma correção: só os gates de novo não leriam a nota (teste de aceite da central, 14/12).
    nota: str = Field(default="", max_length=4000)


@router.post("/api/jobs/{job_id}/retry")
def retry(job_id: int, body: RetryInput | None = None):
    """O Retomar do painel: é a pessoa, então também reabre o disjuntor da cadeia do job (parada.py). A central do VVPost
    não é a pessoa: tem teto de tentativas (central.py) e não reabre disjuntor nenhum."""
    if body and central.e_central(body.by):
        central.exigir_retomar(job_id, body.by)
        if d := parada.aberto(job_id):
            raise HTTPException(409, f"O disjuntor da cadeia {d['cadeia']} está aberto ({d['falhas']} falhas de início em {d['key']}): "
                                     "só uma pessoa reabre.")
        return _retomar(job_id, body)
    return _retomar(job_id, body, pessoa=True)


def retomar_automatico(job_id: int) -> dict:
    """O Retomar sem pessoa (o job parado, alerta_parado.py): não reabre o disjuntor; com ele aberto, recusa."""
    if d := parada.aberto(job_id):
        raise HTTPException(409, f"O disjuntor da cadeia {d['cadeia']} está aberto ({d['falhas']} falhas de início em {d['key']}): "
                                 "só uma pessoa reabre.")
    return _retomar(job_id, None)


def _retomar(job_id: int, body: RetryInput | None = None, pessoa: bool = False):
    job = db.one("SELECT status, result, agent, ticket FROM jobs WHERE id = %s", job_id)
    if job is None or job["status"] not in ("failed", "release_failed", "gates_failed", *budget.STOPPED):
        raise HTTPException(409, "Só um job que falhou, parou nos gates ou parou pelo teto de gasto pode ser retomado.")
    assumir.exigir_livre(job_id)
    mais = body.mais_fixes if body else 0
    nota = (body.nota if body else "").strip()
    if nota and not mais and job["status"] == "gates_failed":
        mais = 1
    if mais and job["status"] != "gates_failed":
        raise HTTPException(409, "mais_fixes vale só para o job que parou nos gates (gates_failed).")
    # Nenhum passo do job é refeito enquanto um agente dele pode estar vivo (parada.py); a pessoa reabre o disjuntor.
    parada.exigir_parados(job_id)
    if pessoa:
        parada.reabrir(job_id, "o Retomar do job no painel")
    if nota:
        notas_gerente.adicionar(job_id, nota, (body.by if body else "painel"))
    # Intervenção manual, para as métricas (metrics.py); a marca de falha do worker (graph.evidence) sai com o Retomar.
    db.q("UPDATE jobs SET retries = retries + 1, result = result - 'falha_infra' WHERE id = %s", job_id)
    # Os jobs da extensão de entrega (deploy, análise de erro do ar, release que falhou) voltam pelo caminho dela.
    if any(fn(job_id, job) for fn in extensoes.pronto().refazer):
        return {"ok": True}
    if (job["ticket"] or {}).get("kind") == "externo":
        raise HTTPException(409, "Rodada externa não se retoma: os arquivos de entrada não ficam guardados. Crie outra.")
    if (job["ticket"] or {}).get("kind") == "autoajuste":
        raise HTTPException(409, "O Proponente do autoajuste não se retoma: peça outra proposta (POST /api/autoajuste/propor).")
    if job["status"] == "gates_failed":
        retomar_nos_gates(job_id, mais)
        return {"ok": True}
    # Retoma do último checkpoint; o passo que falhou (ou que o botão de parar tirou da fila) volta para a fila.
    db.q("DELETE FROM tasks WHERE job_id = %s AND status IN ('failed', 'cancelled')", job_id)
    # Job de uma tentativa anterior de um item de projeto: o item passa a seguir este (projetos.adotar).
    if adotado := projetos.adotar(job_id):
        db.event(job_id, "info", adotado[0].upper() + adotado[1:] + ".")
    if not (job["result"] or {}).get("delivery"):
        # A entrega caiu depois do push (ao abrir o PR): o worker entrega de novo, com o código que está rodando agora.
        db.q("DELETE FROM tasks WHERE job_id = %s AND key = 'deliver'", job_id)
    conducao.start(job_id, None)
    return {"ok": True}


@router.post("/api/jobs/{job_id}/revisar")
def revisar_de_novo(job_id: int, body: Quem | None = None):
    """O job que chegou à aprovação sem a revisão independente (o Revisor caiu ou esgotou o tempo) revisa de novo, com o
    código de agora, sem passar pelo Fixer nem pelos gates: o grafo volta à revisão como se a evidência tivesse acabado.
    Vídeo, job 530 (10/11): três Revisores parados por tempo, e o único caminho era pedir mudança, que gastava uma rodada
    do Fixer e os gates. A revisão anterior que esgotou o tempo faz esta começar enxuta (grafo_revisao.enxuta_de_cara)."""
    job = db.one("SELECT status FROM jobs WHERE id = %s", job_id)
    if job is None:
        raise HTTPException(404)
    config = {"configurable": {"thread_id": f"job-{job_id}"}}
    estado = conducao.compiled.get_state(config).values or {}
    if job["status"] != "awaiting_approval" or not (estado.get("critique") or {}).get("error"):
        raise HTTPException(409, "Só um job aguardando aprovação sem a revisão independente (o Revisor não rodou) revisa de novo.")
    assumir.exigir_livre(job_id)
    conducao.compiled.update_state(config, {}, as_node="evidence")
    if tuple(conducao.compiled.get_state(config).next or ()) != ("critique",):
        raise HTTPException(409, "O job não voltou à revisão; veja os eventos do job.")
    db.set_job(job_id, status="running", current_step="critique")
    db.event(job_id, "info", f"Revisão refeita a pedido de {(body.by if body else 'painel').strip() or 'painel'}: o Revisor "
             "lê o código de agora; depois, score e aprovação de novo.")
    conducao.start(job_id, None)
    return {"ok": True}


def retomar_nos_gates(job_id: int, mais_fixes: int = 0) -> None:
    """O job que parou nos gates volta nos gates, com o código dele e a principal de agora (o worker traz a principal
    antes dos gates, steps.atualizar_da_principal), sem plano nem código de novo. No DW3, o job 353 (2 h de agente) caiu
    num teste com limite apertado que a main corrigiu depois. Com mais_fixes, o max_fixes do job sobe e ele volta no
    Fixer, com as falhas da última rodada dos gates. Num item de projeto, o item adota o job (sem gastar tentativa), e a
    execução nova que o projeto já tinha aberto para o item é cancelada."""
    parada.exigir_parados(job_id)
    config = {"configurable": {"thread_id": f"job-{job_id}"}}
    n = int((conducao.compiled.get_state(config).values or {}).get("fixes", 0))
    if mais_fixes:
        # A partir das correções já feitas, não do max_fixes: as da crítica também contam no "fixes" e passam do
        # max_fixes (DW3, 05/11: o 421 tinha 3 correções com max_fixes 2; somar 1 deu 3 e o after_gates foi para o
        # gates_failed de novo, sem fix-4).
        db.q("UPDATE jobs SET max_fixes = GREATEST(max_fixes, %s) + %s WHERE id = %s", n, mais_fixes, job_id)
        db.q("DELETE FROM tasks WHERE job_id = %s AND status IN ('failed', 'cancelled')", job_id)
        # Como se os gates tivessem acabado agora: com correções sobrando, o after_gates leva ao fix.
        conducao.compiled.update_state(config, {}, as_node="gates")
        if tuple(conducao.compiled.get_state(config).next or ()) != ("fix",):
            db.event(job_id, "error", f"Não voltou no Fixer (o grafo foi para {conducao.compiled.get_state(config).next}): o job fica como está.")
            raise HTTPException(409, "O job não voltou no Fixer; veja os eventos do job.")
        db.event(job_id, "info", f"Retomado no Fixer com mais {mais_fixes} correção(ões): a rodada {n + 1} parte das falhas "
                                 "dos últimos gates, com o código e a sessão do job.")
    else:
        db.q("DELETE FROM tasks WHERE job_id = %s AND (key = %s OR status IN ('failed', 'cancelled'))", job_id, f"gates-{n}")
        # O próximo nó depois do "fix" é o "gates": eles rodam de novo com a mesma rodada.
        conducao.compiled.update_state(config, {}, as_node="fix")
        db.event(job_id, "info", "Retomado nos gates: o código do job sobre a principal de agora, sem plano nem código de novo.")
    p_antes = projetos.item_do_job(job_id)
    if adotado := projetos.adotar(job_id):
        db.event(job_id, "info", adotado[0].upper() + adotado[1:] + ".")
        if p_antes and p_antes != job_id and db.one("SELECT 1 FROM jobs WHERE id = %s AND status <> ALL(%s)", p_antes, list(FINISHED)):
            tickets.cancel_job(p_antes, f"retomar nos gates do job #{job_id}")
            db.event(p_antes, "info", f"Cancelado: o job #{job_id} do mesmo item foi retomado nos gates com o código pronto.")
    conducao.start(job_id, None)


FINISHED = tickets.FINISHED


class CancelInput(BaseModel):
    by: str = Field(default="painel", max_length=80)


@router.post("/api/jobs/{job_id}/cancel")
def cancel(job_id: int, body: CancelInput | None = None):
    """Encerra o job: os passos na fila saem dela e o worker que roda um passo dele para o processo do agente
    (ele vê o cancelamento ao mandar o log). Um pedido de produção já aberto no VVCloud fica lá: recuse pelo VVCloud."""
    job = db.one("SELECT status FROM jobs WHERE id = %s", job_id)
    if job is None:
        raise HTTPException(404)
    if job["status"] in FINISHED:
        raise HTTPException(409, "O job já terminou.")
    by = (body.by if body else "painel").strip() or "painel"
    return {"ok": True, "stopped": tickets.cancel_job(job_id, by)}


@router.get("/api/queue")
def queue():
    """A fila do execution plane: o que roda em cada worker, desde quando, e o que vem depois (na ordem em que sai)."""
    return db.q(f"""SELECT t.id, t.job_id, t.key, t.step, t.status, t.worker, t.created_at, t.claimed_at, j.title, j.repo
                    FROM tasks t JOIN jobs j ON j.id = t.job_id WHERE t.status IN ('queued', 'running')
                    ORDER BY t.status = 'running' DESC, {ORDEM} LIMIT 100""")
