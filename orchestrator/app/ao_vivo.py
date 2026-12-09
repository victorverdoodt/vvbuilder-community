"""A esteira ao vivo: o StateGraph do job (graph.py) desenhado no painel e no terminal, com o passo que roda, as
rodadas de correção e o log, atualizado na hora pelos avisos do Postgres.

    GET /api/ao-vivo?job=N            o retrato: os jobs em andamento, a esteira de um job e a frota
    GET /api/ao-vivo/stream?job=N     o mesmo retrato em Server-Sent Events (evento "estado") e o log (evento "log")

Sem job, segue o mais recente em andamento (o painel da TV): quando ele termina, passa para o próximo.

O retrato vem das tabelas que o grafo já grava (tasks, jobs, job_events); nada novo é gravado para desenhar. Os
avisos são os de replicas.py: vvb_task quando um passo muda de status (gatilho tasks_notify) e vvb_job quando o job
muda de status, de passo ou de score (gatilho jobs_notify, abaixo). Sem aviso, o stream confere o banco a cada
TICK_S segundos para trazer as linhas novas do log.
"""

from __future__ import annotations

import asyncio
import json
import re
import threading
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse

from . import db, replicas
from . import grafo as grafo_mod

router = APIRouter()

TICK_S = 2.0
PING_S = 15.0
LOG_MAX = 60

# Os nós que todo retrato traz (o terminal, scripts/ao-vivo.py, desenha estes). O desenho do painel vem do grafo do job
# (grafo.py): os outros nós dele (replan, os fins, os subpassos) entram no retrato quando o grafo os tem.
NOS = ["plan", "code", "gates", "fix", "evidence", "critique", "score", "review", "deliver", "release", "production"]
NOMES = grafo_mod.NOMES
# A rodada externa (externo.py) tem um passo só.
NOS_EXTERNO = ["external"]
GRAFO_EXTERNO = {"nos": [{"id": "external", "nome": "Externo", "tipo": "passo"}], "arestas": [], "linha": ["external"],
                 "dentro": {}, "esteira_nova": []}
# Os passos que viram nó com a mesma chave (o discover do plano, o replanejamento do fix_exige_diff, a auditoria da prova
# auditoria-N). Só contam quando o grafo do job tem o nó.
CHAVES_EXTRAS = ("fluxo", "discover", "spec", "replan", "auditoria")
# O fim do job que cai num nó de fim do grafo.
FINS = {"gates_failed": ("gates_failed", "falhou", "sem correções"), "rejected": ("rejected", "falhou", "recusado"),
        "nothing_to_do": ("nothing", "ok", "nada a fazer")}
EM_ANDAMENTO = ("queued", "running", "awaiting_approval", "awaiting_answer", "awaiting_production", "paused")
FIM_COM_FALHA = ("failed", "cancelled", "budget_exceeded", "gates_failed", "rejected", "release_failed", "release_rejected")
TASK = {"queued": "fila", "running": "rodando", "done": "ok", "failed": "falhou", "cancelled": "falhou"}

SCHEMA = """
-- O job mudou de situação, de passo ou de score: o painel ao vivo redesenha na hora (replicas.py escuta vvb_job).
CREATE OR REPLACE FUNCTION jobs_notify() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' OR NEW.status IS DISTINCT FROM OLD.status OR NEW.current_step IS DISTINCT FROM OLD.current_step
     OR NEW.score IS DISTINCT FROM OLD.score THEN
    PERFORM pg_notify('vvb_job', NEW.id::text);
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS jobs_notify ON jobs;
CREATE TRIGGER jobs_notify AFTER INSERT OR UPDATE ON jobs FOR EACH ROW EXECUTE FUNCTION jobs_notify();
"""

_ouvintes: set[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = set()
_lock = threading.Lock()


def init() -> None:
    db.script(SCHEMA)
    replicas.on("vvb_task", _acordar)
    replicas.on("vvb_job", _acordar)


def _acordar(_payload: str) -> None:
    with _lock:
        ouvintes = list(_ouvintes)
    for loop, ev in ouvintes:
        try:
            loop.call_soon_threadsafe(ev.set)
        except RuntimeError:
            pass  # o loop do stream já fechou


# ------------------------------------------------------------------ o retrato

def no_da_chave(key: str | None) -> str | None:
    """A chave do passo (gates-2, fix-1, critique-1-r2, evidence-1, docs-production) vira o nó do grafo."""
    if not key:
        return None
    if key == "docs-production":
        return "production"
    base = key.split("-", 1)[0]
    return base if base in NOS or base in NOS_EXTERNO or base in CHAVES_EXTRAS else None


def subpassos_declarados(linhas: list[dict]) -> dict[str, dict[str, str]]:
    """O que o worker declarou de cada subpasso no log do passo ("[subpasso] smoke ok"): {chave do passo: {id: estado}}."""
    out: dict[str, dict[str, str]] = {}
    for x in linhas:
        partes = str(x.get("text") or "").removeprefix("[subpasso] ").split(":", 1)[0].split()
        if len(partes) == 2 and x.get("step"):
            out.setdefault(x["step"], {})[partes[0]] = partes[1]
    return out


def esteira(job: dict, tasks: list[dict], grafo: dict | None = None, sub: dict | None = None, ficha: bool = False) -> dict:
    """A situação de cada nó, o nó ativo e o caminho que o job fez (a ordem em que os passos entraram na fila). Com o
    grafo do job (grafo.py), também os nós que só ele tem: o replanejamento, os fins e os subpassos, com o que o worker
    declarou deles (sub, de subpassos_declarados) e a ficha do item (ficha)."""
    r = job.get("result") or {}
    status = job["status"]
    sub = sub or {}
    ordem = NOS_EXTERNO if (job.get("ticket") or {}).get("kind") == "externo" else NOS
    extras = [n["id"] for n in (grafo or {}).get("nos") or [] if n["id"] not in ordem] if ordem is NOS else []
    nos: dict[str, dict] = {n: {"id": n, "nome": NOMES.get(n, n), "status": "pendente", "rodadas": 0, "duracao_s": None}
                            for n in [*ordem, *extras]}
    trilha: list[str] = []
    ultimo_gates = None
    for t in tasks:  # em ordem de id: a ordem em que o grafo despachou
        n = no_da_chave(t["key"])
        if n not in nos:
            continue
        if n == "gates":
            ultimo_gates = t
            if "smoke" in nos and _parou_no_smoke(nos, t, sub.get(t["key"]) or {}, trilha):
                continue
        no = nos[n]
        no.update(status=TASK.get(t["status"], t["status"]), chave=t["key"], worker=t.get("worker"),
                  inicio=t.get("claimed_at") or t.get("created_at"), fim=t.get("finished_at"))
        # O tempo da etapa soma as rodadas que terminaram (do worker pegar ao fim); a que roda conta pelo inicio.
        if t.get("finished_at") is not None:
            no["duracao_s"] = (no["duracao_s"] or 0) + _segundos(t.get("claimed_at") or t.get("created_at"), t["finished_at"])
        if not _repeticao(t["key"]):
            no["rodadas"] += 1
        if n == "gates" and t["status"] == "done" and not ((t.get("result") or {}).get("ok", True)):
            no["status"] = "falhou"  # os gates rodaram e reprovaram: o caminho segue para o Fixer
        if not trilha or trilha[-1] != n:
            trilha.append(n)

    if ordem is NOS_EXTERNO:
        return _externo(job, nos, trilha)
    if nos["plan"]["status"] == "pendente" and r.get("plan") == "" and nos["code"]["status"] != "pendente":
        nos["plan"]["status"] = "pulado"
    crit = r.get("critique") or {}
    if crit.get("skipped"):
        nos["critique"].update(status="pulado", detalhe="desligado nas regras")
    elif crit.get("error"):
        nos["critique"].update(status="falhou", detalhe="não rodou")
    elif crit.get("findings") is not None and nos["critique"]["status"] == "ok":
        bloq = sum(1 for f in crit["findings"] if f.get("gravidade") == "bloqueante")
        nos["critique"]["detalhe"] = f"{bloq} bloqueante(s)" if bloq else str(crit.get("verdict") or "aprovou")
    if nos["gates"]["rodadas"]:
        nos["gates"]["detalhe"] = f"rodada {nos['gates']['rodadas'] - 1}"
    if nos["fix"]["rodadas"]:
        # O replanejamento (fix_exige_diff) refaz a correção que não mexeu no bloqueio: o Fixer roda de novo além do
        # max_fixes (DW3, 05/11: o 421 com max_fixes 11 e o replan-1 mostrava "12 de 11").
        replans = sum(1 for t in tasks if t["key"].startswith("replan") and not _repeticao(t["key"]))
        nos["fix"]["detalhe"] = f"{nos['fix']['rodadas']} de {(job.get('max_fixes') or 0) + replans}"

    # As esperas por gente (revisão e produção) contam desde o fim do passo de antes.
    fins = {no_da_chave(t["key"]): t.get("finished_at") for t in tasks if t.get("finished_at") is not None}
    if status == "awaiting_approval":
        nos["review"]["inicio"] = max((v for k, v in fins.items() if k in ("critique", "evidence", "gates")), default=None)
    if status == "awaiting_production":
        nos["production"]["inicio"] = fins.get("release")
    depois_da_revisao = ("delivered", "awaiting_production", "released", "release_rejected", "release_failed")
    if job.get("score") is not None:
        nos["score"].update(status="ok", detalhe=str(job["score"]))
        trilha.insert(_depois(trilha, "critique", "evidence"), "score")
    if status == "awaiting_approval":
        nos["review"].update(status="aguardando", detalhe="aprovar")
    elif status in depois_da_revisao or nos["deliver"]["status"] != "pendente":
        nos["review"].update(status="ok", detalhe="aprovada")
    elif status == "rejected":
        nos["review"].update(status="falhou", detalhe="recusada")
    if nos["review"]["status"] != "pendente":
        trilha.insert(_depois(trilha, "score", "critique", "evidence"), "review")
    if (r.get("delivery") or {}).get("pr_number"):
        nos["deliver"]["detalhe"] = f"PR #{r['delivery']['pr_number']}"
    prod = ((r.get("release") or {}).get("production") or {})
    if status == "awaiting_production":
        nos["production"].update(status="aguardando", detalhe="no VVCloud")
    elif status == "released" and prod:
        nos["production"].update(status="ok", detalhe="no ar")
    elif status in ("release_rejected", "release_failed") and prod.get("request"):
        nos["production"].update(status="falhou", detalhe="recusada" if status == "release_rejected" else "falhou")
    elif status == "release_failed" and nos["release"]["status"] == "ok":
        nos["release"]["status"] = "falhou"
    if nos["production"]["status"] != "pendente" and "production" not in trilha:
        trilha.append("production")

    ativo = None
    if status in EM_ANDAMENTO:
        ativo = no_da_chave(job.get("current_step"))
        if ativo not in nos:  # passo cujo nó o grafo deste job não tem (auditoria, replan): o último em curso da trilha
            ativo = None
        if ativo is None:
            ativo = next((n for n in reversed(trilha) if nos[n]["status"] in ("rodando", "fila", "aguardando")), None)
        if ativo == "gates" and nos.get("smoke", {}).get("status") in ("rodando", "fila"):
            ativo = "smoke"  # o passo dos gates ainda está no smoke (o worker declara quando passa aos testes)
        if ativo and nos[ativo]["status"] in ("pendente", "ok", "falhou"):
            nos[ativo]["status"] = "rodando"  # o grafo já está no nó (o score, por exemplo, roda no orquestrador)
        if ativo and ativo not in trilha:
            trilha.append(ativo)
    elif status in FIM_COM_FALHA:
        n = no_da_chave(job.get("current_step"))
        if n in nos and nos[n]["status"] in ("rodando", "fila", "pendente"):
            nos[n]["status"] = "falhou"
    _fins_e_subpassos(job, nos, trilha, grafo or {}, sub, ultimo_gates, ficha)
    if status == "awaiting_answer" and "question" in nos:
        ativo = "question"
    return {"nos": [nos[n] for n in [*NOS, *extras] if n in nos], "ativo": ativo, "trilha": trilha}


def _repeticao(key: str) -> bool:
    """A mesma rodada de novo: o retry do passo (-r2, -r3) e a continuação depois da cota (-c2, -c3, grafo_despacho)."""
    return re.search(r"-[rc]\d+$", key) is not None


def _parou_no_smoke(nos: dict, t: dict, declarado: dict, trilha: list[str]) -> bool:
    """O smoke do passo dos gates (esteira nova smoke_antes): True quando o passo parou nele (reprovou, ou ainda roda
    nele), e então o nó dos gates não conta esta rodada."""
    sm = nos["smoke"]
    sm["detalhe"] = None
    res = ((t.get("result") or {}).get("gates") or {}).get("smoke")
    sm.update(chave=t["key"], worker=t.get("worker"), inicio=t.get("claimed_at") or t.get("created_at"), fim=t.get("finished_at"))
    if not _repeticao(t["key"]):
        sm["rodadas"] += 1
    if trilha[-1:] != ["smoke"]:
        trilha.append("smoke")
    if t["status"] in ("done", "failed", "cancelled"):
        if isinstance(res, dict):
            sm["status"] = "ok" if res.get("ok") else "falhou"
            sm["detalhe"] = "nao_alcancado" if res.get("nao_alcancado") else None
        else:
            sm["status"] = {"ok": "ok", "falhou": "falhou"}.get(declarado.get("smoke"), "pulado")
        if sm["status"] == "falhou":
            nos["gates"].update(status="pulado", detalhe="smoke não passou")
            return True
        return False
    if declarado.get("smoke") in ("ok", "pulado"):
        sm["status"] = declarado["smoke"]
        return False
    sm["status"] = TASK.get(t["status"], t["status"])
    return True


def _fins_e_subpassos(job: dict, nos: dict, trilha: list[str], grafo: dict, sub: dict, gates_t: dict | None, ficha: bool) -> None:
    """Os nós de fim do grafo, o nó Documentar e os selos de dentro dos passos (uma passada, Revisor junto, visual)."""
    r = job.get("result") or {}
    if (fim := FINS.get(job["status"])) and fim[0] in nos:
        nos[fim[0]].update(status=fim[1], detalhe=fim[2])
        trilha.append(fim[0])
    if job["status"] == "awaiting_answer" and "question" in nos:
        nos["question"].update(status="aguardando", detalhe="responder")
        if trilha[-1:] != ["question"]:
            trilha.append("question")
    if "documentar" in nos and ficha:
        nos["documentar"].update(status="ok", detalhe="ficha do item")
        trilha.insert(trilha.index("deliver") + 1 if "deliver" in trilha else len(trilha), "documentar")
    crit = r.get("critique") or {}
    for passo, selos in (grafo.get("dentro") or {}).items():
        if passo not in nos:
            continue
        out = []
        for s in selos:
            st = "pendente"
            if s["id"] == "uma_passada":
                st = "ok" if nos["gates"]["rodadas"] else "pendente"
            elif s["id"] == "revisor" and gates_t is not None:
                rv = (gates_t.get("result") or {}).get("revisao")
                dec = (sub.get(gates_t["key"]) or {}).get("revisor")
                st = ("ok" if rv.get("veredito") in ("aprovar", "mudar") else "falhou") if isinstance(rv, dict) else \
                    {"ok": "ok", "falhou": "falhou", "rodando": "rodando"}.get(dec, TASK.get(gates_t["status"], "pendente"))
            elif s["id"] == "visual" and crit:
                from . import graph
                if graph.visual_inconclusiva(crit):
                    st = "inconclusivo"
                    if nos["critique"]["status"] == "ok":
                        nos["critique"].update(status="inconclusivo", detalhe="visual inconclusiva")
                elif not crit.get("visual_exigido"):
                    st = "pulado"
                else:
                    st = "ok" if (crit.get("visual") or {}).get("bate") else "falhou"
            out.append({"id": s["id"], "nome": s["nome"], "status": st})
        nos[passo]["dentro"] = out


def _externo(job: dict, nos: dict[str, dict], trilha: list[str]) -> dict:
    """A rodada externa: o nó do comando, com a saída do contêiner e o custo quando termina."""
    no = nos["external"]
    out = (job.get("result") or {}).get("externo") or {}
    if job["status"] in EM_ANDAMENTO:
        if no["status"] == "pendente":
            no["status"] = "fila"
        if "external" not in trilha:
            trilha.append("external")
        return {"nos": [no], "ativo": "external", "trilha": trilha}
    if out:
        no["detalhe"] = f"saiu com {out.get('exit_code')}" + (f", US$ {out['custo_usd']:.2f}" if out.get("custo_usd") is not None else "")
    if job["status"] in FIM_COM_FALHA and no["status"] in ("rodando", "fila", "pendente", "ok"):
        no["status"] = "falhou"
    return {"nos": [no], "ativo": None, "trilha": trilha}


def _segundos(a: Any, b: Any) -> int:
    try:
        return max(0, round((b - a).total_seconds()))
    except TypeError:
        return 0


def _depois(trilha: list[str], *antes: str) -> int:
    for n in antes:
        if n in trilha:
            return len(trilha) - trilha[::-1].index(n)
    return len(trilha)


# ------------------------------------------------------------------ auto-organização

def organizacao(perfil: dict | None, decisao: dict | None, conds: list[dict], ciclo: dict | None, propostas: list[dict],
                runs: dict[int, dict], braco: str | None) -> dict:
    """O que a esteira decidiu sobre ela mesma, para o painel: o gargalo do repositório (condutor_perfis), a última
    escolha do condutor com a condutância dos reguladores naquele passo, e o ciclo mais recente do autoajuste, com a
    regra de cada proposta (treino e prova) e o andamento das rodadas. braco: o papel do job seguido no ciclo (base ou
    a proposta), quando ele é um job do benchmark do autoajuste."""
    g = (perfil or {}).get("gargalo") or {}
    out: dict[str, Any] = {"gargalo": {k: g.get(k) for k in ("tipo", "passo", "horas", "porque")} if g else None, "condutor": None, "autoajuste": None,
                           "braco": braco}
    if decisao:
        passo = decisao.get("passo")
        out["condutor"] = {"regulador": decisao["regulador"], "status": decisao["status"], "efeito": decisao.get("efeito"),
                           "motivo": (decisao.get("acao") or {}).get("motivo"), "recomendacao": (decisao.get("acao") or {}).get("recomendacao"),
                           "passo": passo, "criada": decisao.get("criada"),
                           "condutancia": [{"regulador": c["regulador"], "media": c["media"], "n": c["n"]} for c in conds if c.get("passo") == passo]}
    if ciclo:
        def andamento(run_id):
            r = runs.get(run_id) or {}
            return {"run": run_id, "status": r.get("status"), "feitas": r.get("feitas") or 0, "total": r.get("total") or 0}
        out["autoajuste"] = {"id": ciclo["id"], "status": ciclo["status"], "modo": ciclo["modo"], "base": andamento(ciclo.get("base_run")),
                             "mudanca": (ciclo.get("decisao") or {}).get("mudanca"), "aplicada": (ciclo.get("decisao") or {}).get("aplicada"),
                             "propostas": [{"id": p["id"], "superficie": p["superficie"], "delta": p["delta"], "status": p["status"],
                                            "alvo": (p.get("auditoria") or {}).get("alvo"), "motivo": (p.get("resultado") or {}).get("motivo"),
                                            "delta_acertos": (p.get("resultado") or {}).get("delta"),
                                            "delta_erradas": (p.get("resultado") or {}).get("delta_entregas_erradas"),
                                            "rodada": andamento(p.get("run_id")) if p.get("run_id") else None} for p in propostas]}
    return out


def _organizacao(job: dict | None) -> dict | None:
    """As consultas da auto-organização; sem nada gravado (condutor e autoajuste desligados), None."""
    try:
        repo = (job or {}).get("repo")
        perfil = db.one("SELECT perfil FROM condutor_perfis WHERE repo = %s", repo) if repo else None
        decisao = db.one("""SELECT passo, regulador, status, efeito, acao, criada FROM condutor_decisoes WHERE repo = %s
                            ORDER BY id DESC LIMIT 1""", repo) if repo else None
        conds = []
        if decisao:
            from . import condutor
            import time as _t
            cond = condutor.condutancia(db.q("""SELECT repo, passo, regulador, efeito, extract(epoch FROM avaliada)::float AS em
                                                FROM condutor_decisoes WHERE repo = %s AND efeito IS NOT NULL""", repo), _t.time())
            conds = [{"passo": k[1], "regulador": k[2], **v} for k, v in cond.items()]
        ciclo = db.one("SELECT id, status, modo, base_run, decisao FROM autoajuste_ciclos ORDER BY id DESC LIMIT 1")
        propostas = db.q("SELECT id, superficie, delta, status, auditoria, resultado, run_id FROM autoajuste_propostas WHERE ciclo_id = %s ORDER BY id",
                         ciclo["id"]) if ciclo else []
        ids = [x for x in [ciclo and ciclo.get("base_run"), *[p.get("run_id") for p in propostas]] if x]
        runs = {r["id"]: r for r in db.q("""SELECT b.id, b.status, count(r.*) AS total, count(r.*) FILTER (WHERE r.status = 'done') AS feitas
                                            FROM bench_runs b LEFT JOIN bench_results r ON r.run_id = b.id WHERE b.id = ANY(%s) GROUP BY b.id""", ids)} if ids else {}
    except Exception:  # tabela que ainda não existe, banco ocupado: o painel segue sem o bloco
        return None
    braco = None
    t = (job or {}).get("ticket") or {}
    if ciclo and t.get("kind") == "benchmark" and t.get("run"):
        if t["run"] == ciclo.get("base_run"):
            braco = "base"
        elif p := next((p for p in propostas if p.get("run_id") == t["run"]), None):
            braco = f"proposta {p['superficie']} {json.dumps(p['delta'], ensure_ascii=False)}"
    if not (perfil or decisao or ciclo):
        return None
    return organizacao((perfil or {}).get("perfil"), decisao, conds, ciclo, propostas, runs, braco)


def _grafo(job: dict) -> dict | None:
    """O grafo do job (grafo.py) para o painel desenhar; None se não sai (o painel fica com o desenho de antes)."""
    if (job.get("ticket") or {}).get("kind") == "externo":
        return GRAFO_EXTERNO
    try:
        return grafo_mod.do_job(job)
    except Exception as e:  # noqa: BLE001 - o retrato não cai por causa do desenho
        db.log("ao-vivo", f"job #{job['id']}: o grafo não saiu: {e}", "warn")
        return None


def _tem_ficha(job_id: int) -> bool:
    try:
        return db.one("SELECT 1 AS x FROM fichas WHERE job_id = %s LIMIT 1", job_id) is not None
    except Exception:  # noqa: BLE001 - sem a tabela (ficha.init não rodou), sem ficha
        return False


def seguir() -> int | None:
    """O job que o painel da TV segue: o que roda e mudou por último, senão o que espera alguém, senão o último."""
    row = (db.one("SELECT id FROM jobs WHERE status IN ('queued', 'running') ORDER BY updated_at DESC LIMIT 1")
           or db.one("SELECT id FROM jobs WHERE status IN ('awaiting_approval', 'awaiting_production', 'paused') ORDER BY updated_at DESC LIMIT 1")
           or db.one("SELECT id FROM jobs ORDER BY updated_at DESC LIMIT 1"))
    return row["id"] if row else None


def retrato(job_id: int | None = None) -> dict:
    seguindo = job_id is None
    if seguindo:
        job_id = seguir()
    fluxo = None
    if job_id is not None:
        job = db.one("""SELECT id, title, repo, agent, status, current_step, score, max_fixes, result, ticket, updated_at, created_at
                        FROM jobs WHERE id = %s""", job_id)
        if job is None:
            if not seguindo:
                raise HTTPException(404)
        else:
            tasks = db.q("SELECT key, status, result, worker, created_at, claimed_at, finished_at FROM tasks WHERE job_id = %s ORDER BY id", job_id)
            ultima = db.one("SELECT at, text FROM job_events WHERE job_id = %s AND kind = 'log' ORDER BY id DESC LIMIT 1", job_id)
            declarados = db.q("SELECT step, text FROM job_events WHERE job_id = %s AND kind = 'log' AND text LIKE '[subpasso] %%' "
                              "ORDER BY id", job_id)
            r = job.get("result") or {}
            fluxo = {"job": {"id": job["id"], "title": job["title"], "repo": job["repo"], "agent": job["agent"], "status": job["status"],
                             "score": job["score"], "max_fixes": job["max_fixes"], "created_at": job["created_at"], "updated_at": job["updated_at"],
                             "pr_url": (r.get("delivery") or {}).get("pr_url"), "tipo": (job.get("ticket") or {}).get("kind")},
                     **esteira(job, tasks, g := _grafo(job), subpassos_declarados(declarados), _tem_ficha(job_id)),
                     "grafo": g, "ultima_linha": ultima}
    jobs = db.q(f"""SELECT id, title, repo, status, current_step, score, updated_at FROM jobs
                    WHERE status IN {EM_ANDAMENTO} OR updated_at > now() - interval '30 minutes'
                    ORDER BY (status IN {EM_ANDAMENTO}) DESC, updated_at DESC LIMIT 14""")
    for j in jobs:
        j["no"] = no_da_chave(j.pop("current_step"))
    fila = db.one("""SELECT count(*) FILTER (WHERE status = 'queued') AS fila, count(*) FILTER (WHERE status = 'running') AS rodando
                     FROM tasks WHERE status IN ('queued', 'running')""") or {}
    workers = db.q("SELECT name FROM workers WHERE last_seen > now() - interval '30 seconds' ORDER BY name")
    return {"seguindo": seguindo, "fluxo": fluxo, "jobs": jobs,
            "organizacao": _organizacao({"repo": fluxo["job"]["repo"], "ticket": job.get("ticket")} if fluxo else None),
            "frota": {"workers": [w["name"] for w in workers], "fila": fila.get("fila") or 0, "rodando": fila.get("rodando") or 0,
                      "replicas": sum(1 for x in replicas.status() if x["online"])}}


def eventos(depois: int, job_id: int | None) -> list[dict]:
    """O log da sessão: os avisos de todos os jobs (passo, info, erro) e, do job seguido, também a saída do agente."""
    return db.q("""SELECT e.id, e.at, e.job_id, e.step, e.kind, left(e.text, 400) AS text FROM job_events e
                   WHERE e.id > %s AND (e.kind <> 'log' OR e.job_id = %s) ORDER BY e.id LIMIT 200""", depois, job_id)


def ultimo_evento() -> int:
    row = db.one("SELECT max(id) AS id FROM job_events")
    return (row or {}).get("id") or 0


def _sse(evento: str, dados: Any) -> str:
    return f"event: {evento}\ndata: {json.dumps(dados, default=str, ensure_ascii=False)}\n\n"


@router.get("/api/ao-vivo")
def ao_vivo(job: int | None = None):
    return retrato(job)


@router.get("/api/ao-vivo/stream")
async def stream(request: Request, job: int | None = None, depois: int | None = None):
    await run_in_threadpool(retrato, job)  # 404 antes de abrir o stream

    async def gerar():
        loop, acordou = asyncio.get_running_loop(), asyncio.Event()
        with _lock:
            _ouvintes.add((loop, acordou))
        try:
            yield "retry: 3000\n\n"
            cursor = depois if depois is not None else max(0, await run_in_threadpool(ultimo_evento) - LOG_MAX)
            anterior, ping = None, loop.time()
            while not await request.is_disconnected():
                acordou.clear()
                estado = await run_in_threadpool(retrato, job)
                seguido = (estado["fluxo"] or {}).get("job", {}).get("id")
                texto = json.dumps(estado, default=str, ensure_ascii=False)
                if texto != anterior:
                    anterior, ping = texto, loop.time()
                    yield f"event: estado\ndata: {texto}\n\n"
                linhas = await run_in_threadpool(eventos, cursor, seguido)
                if linhas:
                    cursor, ping = linhas[-1]["id"], loop.time()
                    yield _sse("log", linhas)
                if loop.time() - ping > PING_S:
                    ping = loop.time()
                    yield ": ping\n\n"
                try:
                    await asyncio.wait_for(acordou.wait(), TICK_S)
                    await asyncio.sleep(0.15)  # junta os avisos que chegam juntos (o passo e o job mudam no mesmo instante)
                except asyncio.TimeoutError:
                    pass
        finally:
            with _lock:
                _ouvintes.discard((loop, acordou))

    return StreamingResponse(gerar(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
