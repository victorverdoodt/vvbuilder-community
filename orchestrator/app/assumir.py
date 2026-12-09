"""Assumir um job no terminal e devolver à esteira (item 1 dos aprendizados do Orca).

Num job parado (nos gates, que falhou ou que espera aprovação), a pessoa leva o trabalho para a própria máquina: o
checkpoint do job (o commit de base e o patch do que os agentes fizeram, leases.py) vira uma pasta de trabalho dela, e a
CLI dela (com o login dela, sem chave) abre ali com o contexto do job: o pedido, o plano, o que os gates e o Revisor
acusaram, os pedidos de mudança e as últimas ações do agente como foram (passagem_literal.py). Quando ela termina, o
que mudou volta como o checkpoint do job, e o job segue nos gates como na volta a uma rodada (rodadas.py): a pasta é
refeita dele na máquina que pegar o passo, e daí evidências, Revisor, score e aprovação.

    POST   /api/jobs/{id}/assumir      marca o job como "com a pessoa" e devolve o pacote (checkpoint e contexto)
    GET    /api/jobs/{id}/assumir      o mesmo pacote de novo, para quem já assumiu
    DELETE /api/jobs/{id}/assumir      solta sem mudança: o job fica como estava
    POST   /api/jobs/{id}/devolver     o patch novo sobre a mesma base: vira o checkpoint e o job volta nos gates
    GET    /api/assumir.py             o script do terminal (terminal/assumir.py), só biblioteca padrão

Enquanto o job está com a pessoa (jobs.result.assumido), o painel não aprova, não retoma nem volta rodada, e o alerta de
job parado não mexe nele: o que valer é o que ela devolver. A devolução leva a versão do checkpoint que ela pegou; se o
checkpoint mudou depois (outro caminho mexeu no job), ela é recusada com 409, sem sobrescrever.

A sessão da CLI do worker mora no sandbox dele e não sai de lá: a sessão local é nova, na CLI e na conta da pessoa,
com a passagem literal das execuções do job no contexto (o "portable handoff", o mesmo de quando o Fixer começa uma
sessão nova). O id da sessão do worker vai no pacote só como referência.
"""

from __future__ import annotations

import os
import shlex
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from . import db, leases, parada

router = APIRouter()

# Os estados em que nenhum passo do job roda e o job espera alguém: os mesmos da volta a uma rodada (rodadas.VOLTA).
PODE = ("gates_failed", "failed", "awaiting_approval")
CONTEXTO_MAX = 120_000
PEDIDO_MAX = 20_000
FALHAS_MAX = 20_000
CLI = {"claude-code": "claude", "claude": "claude", "codex": "codex", "gemini": "gemini", "opencode": "opencode"}
ROTULO = {"gates_failed": "parou nos gates", "failed": "falhou", "awaiting_approval": "espera aprovação"}


class Pessoa(BaseModel):
    por: str = Field(default="terminal", max_length=120)


class Devolucao(BaseModel):
    por: str = Field(default="terminal", max_length=120)
    versao: str = Field(min_length=1, max_length=64)
    base: str = Field(min_length=7, max_length=64)
    patch: str = ""


def assumido(job_id: int) -> dict | None:
    row = db.one("SELECT result->'assumido' AS a FROM jobs WHERE id = %s", job_id)
    return (row or {}).get("a") or None


def exigir_livre(job_id: int) -> None:
    """Os caminhos do painel que mexem num job parado (aprovar, retomar, voltar rodada, revisar de novo) param aqui
    enquanto ele está com uma pessoa no terminal."""
    a = assumido(job_id)
    if a:
        raise HTTPException(409, f"O job está com {a.get('por') or 'alguém'} no terminal desde {a.get('desde') or '?'}: "
                                 f"devolva (POST /api/jobs/{job_id}/devolver) ou solte (DELETE /api/jobs/{job_id}/assumir) antes.")


def _versao(cp: dict) -> str:
    em = cp.get("updated_at")
    return em.isoformat() if isinstance(em, datetime) else str(em or "")


def _checkpoint(job_id: int) -> dict:
    cp = db.one("SELECT base, ref, patch, merge_head, task_key, updated_at FROM job_checkpoints WHERE job_id = %s", job_id)
    if cp is None:
        raise HTTPException(409, "O job não tem checkpoint ainda (nenhum passo mudou a pasta): não há o que levar ao terminal.")
    if cp.get("ref"):
        raise HTTPException(409, "O checkpoint do job é o da entrega (uma branch entregue): traga a branch em vez de assumir.")
    return cp


def _corte(s: str, n: int) -> str:
    s = (s or "").strip()
    return s if len(s) <= n else s[:n] + f"\n\n… (+{len(s) - n} caracteres cortados)"


def _estado(job_id: int) -> dict:
    try:
        from . import conducao
        if conducao.compiled is None:
            return {}
        return conducao.compiled.get_state({"configurable": {"thread_id": f"job-{job_id}"}}).values or {}
    except Exception:  # o contexto é ajuda: sem o grafo, vai o que está no banco
        return {}


def contexto(job: dict, estado: dict) -> str:
    """O markdown que a CLI da pessoa lê primeiro: o mesmo que os agentes do job tinham, na ordem em que ajuda."""
    from . import falhas, passagem_literal
    from .grafo_revisao import blocking_findings

    partes = [f"# Job #{job['id']} do VVBuilder: {job['title']}",
              f"Repositório `{job['repo']}`; o job {ROTULO.get(job['status'], job['status'])}. Você está continuando o "
              "trabalho dos agentes na máquina da pessoa. Não faça commit, push nem PR: quando ela terminar, ela devolve o "
              "job à esteira, que roda os gates, a revisão e a entrega com o que estiver na pasta.",
              "## Pedido\n\n" + _corte(job.get("issue") or "", PEDIDO_MAX)]
    if estado.get("plan"):
        partes.append("## Plano do Planner\n\n" + _corte(estado["plan"], PEDIDO_MAX))
    gates = estado.get("gates") or {}
    if gates and not gates.get("ok", True):
        partes.append("## O que os últimos gates acusaram\n\n" + _corte(falhas.failures_text(gates), FALHAS_MAX))
    if bloq := blocking_findings(estado):
        linhas = [f"- {f.get('arquivo') or f.get('file') or ''} {f.get('titulo') or f.get('title') or ''}: "
                  f"{f.get('detalhe') or f.get('detail') or f.get('texto') or ''}".strip() for f in bloq[:20]]
        partes.append("## Bloqueantes do Revisor\n\n" + "\n".join(linhas))
    if pedidos := [p for p in estado.get("pedidos_humanos") or [] if p]:
        partes.append("## Pedidos de mudança de quem revisou\n\n"
                      + "\n".join(f"- {p if isinstance(p, str) else p.get('nota') or p.get('note') or p}" for p in pedidos[-10:]))
    if literal := passagem_literal.montar(job["id"]):
        partes.append("## As últimas ações do agente, como foram\n\n" + literal)
    return _corte("\n\n".join(partes), CONTEXTO_MAX)


def comando(url: str, job_id: int, por: str | None) -> str | None:
    """A linha que a pessoa cola no terminal, na pasta do repositório: o script vem do próprio orquestrador."""
    if not url:
        return None
    return f"curl -fsS {url}/api/assumir.py | python3 - {job_id} --url {url}" + (f" --por {shlex.quote(por)}" if por else "")


def pacote(job_id: int, request: Request | None = None) -> dict:
    job = db.one("SELECT id, title, issue, repo, agent, status, result FROM jobs WHERE id = %s", job_id)
    if job is None:
        raise HTTPException(404)
    cp = _checkpoint(job_id)
    estado = _estado(job_id)
    repo = db.one("SELECT name, kind, default_branch FROM repos WHERE name = %s", job["repo"]) or {}
    agente = estado.get("session_agent") or job["agent"]
    url = str(request.base_url).rstrip("/") if request is not None else ""
    return {
        "job": {k: job[k] for k in ("id", "title", "repo", "status")},
        "assumido": (job["result"] or {}).get("assumido"),
        "repo": {"name": repo.get("name") or job["repo"], "kind": repo.get("kind"), "default_branch": repo.get("default_branch")},
        "checkpoint": {"base": cp["base"], "patch": cp["patch"] or "", "task_key": cp["task_key"], "merge": bool(cp["merge_head"]),
                       "versao": _versao(cp)},
        "agente": agente, "cli": CLI.get(agente), "sessao_worker": estado.get("session") or None,
        "contexto": contexto(job, estado),
        "comando": comando(url, job_id, ((job["result"] or {}).get("assumido") or {}).get("por")),
    }


@router.post("/api/jobs/{job_id}/assumir")
def assumir_job(job_id: int, request: Request, body: Pessoa | None = None):
    por = ((body.por if body else "") or "terminal").strip()[:120] or "terminal"
    job = db.one("SELECT status, result FROM jobs WHERE id = %s", job_id)
    if job is None:
        raise HTTPException(404)
    if job["status"] not in PODE:
        raise HTTPException(409, "Só um job parado nos gates, que falhou ou que espera aprovação vai para o terminal.")
    ja = (job["result"] or {}).get("assumido")
    if ja and ja.get("por") != por:
        raise HTTPException(409, f"O job já está com {ja.get('por')} no terminal desde {ja.get('desde')}.")
    # Um agente do job talvez ainda vivo (passo em estado desconhecido, parada.py) mexeria no mesmo trabalho.
    parada.exigir_parados(job_id)
    cp = _checkpoint(job_id)
    if not ja:
        marca = {"por": por, "desde": datetime.now().astimezone().isoformat(timespec="seconds"), "versao": _versao(cp)}
        # Só um leva: o UPDATE confere que ninguém marcou entre a leitura e aqui.
        if db.one("""UPDATE jobs SET result = result || jsonb_build_object('assumido', %s::jsonb), updated_at = now()
                     WHERE id = %s AND status = ANY(%s) AND NOT (result ? 'assumido') RETURNING id""",
                  db.j(marca), job_id, list(PODE)) is None:
            raise HTTPException(409, "O job mudou enquanto era assumido; tente de novo.")
        db.event(job_id, "info", f"Assumido por {por} no terminal: o checkpoint ({cp['task_key'] or 'sem passo'}) vai para a "
                                 "máquina dela; o job espera a devolução e volta nos gates com o que ela mudar.")
    return pacote(job_id, request)


@router.get("/api/jobs/{job_id}/assumir")
def ver_assumido(job_id: int, request: Request):
    if not assumido(job_id):
        raise HTTPException(409, "O job não está com ninguém no terminal.")
    return pacote(job_id, request)


@router.delete("/api/jobs/{job_id}/assumir")
def soltar_job(job_id: int, body: Pessoa | None = None):
    a = assumido(job_id)
    if not a:
        raise HTTPException(409, "O job não está com ninguém no terminal.")
    db.q("UPDATE jobs SET result = result - 'assumido', updated_at = now() WHERE id = %s", job_id)
    db.event(job_id, "info", f"Solto por {(body.por if body else '') or a.get('por') or 'terminal'} sem devolver mudança: "
                             "o job fica como estava.")
    return {"ok": True}


@router.post("/api/jobs/{job_id}/devolver")
def devolver_job(job_id: int, body: Devolucao):
    a = assumido(job_id)
    if not a:
        raise HTTPException(409, "O job não está com ninguém no terminal: assuma antes (POST /api/jobs/{id}/assumir).")
    job = db.one("SELECT status FROM jobs WHERE id = %s", job_id)
    if job["status"] not in PODE:
        raise HTTPException(409, f"O job mudou para {job['status']} enquanto estava no terminal; a devolução não vale mais.")
    parada.exigir_parados(job_id)  # antes de gravar: a volta nos gates recusaria depois
    cp = _checkpoint(job_id)
    if body.versao != _versao(cp) or body.base != cp["base"]:
        raise HTTPException(409, "O checkpoint do job mudou depois que você assumiu: a devolução sobrescreveria esse trabalho. "
                                 "Assuma de novo para levar o estado de agora.")
    if len(body.patch) > leases.CHECKPOINT_MAX:
        raise HTTPException(413, f"patch de {len(body.patch)} bytes passa de leases.CHECKPOINT_MAX")
    por = (body.por or a.get("por") or "terminal").strip()[:120]
    if body.patch == (cp["patch"] or ""):
        soltar_job(job_id, Pessoa(por=por))
        return {"ok": True, "mudou": False}
    # O estado novo é o checkpoint do job, com "forcar": a próxima máquina refaz a pasta dele mesmo tendo a antiga. A
    # merge em andamento (merge_head) fica como estava: a base é a mesma.
    db.q("""UPDATE job_checkpoints SET patch = %s, task_key = 'terminal', worker = NULL, forcar = true, updated_at = now()
            WHERE job_id = %s""", body.patch, job_id)
    db.q("UPDATE jobs SET result = result - 'assumido', updated_at = now() WHERE id = %s", job_id)
    arquivos = sum(1 for linha in body.patch.splitlines() if linha.startswith("diff --git "))
    db.event(job_id, "info", f"Devolvido por {por} do terminal ({arquivos} arquivo(s) no patch): a pasta do job é refeita do "
                             "que ela mudou e o job volta nos gates.")
    from . import api_jobs
    api_jobs.retomar_nos_gates(job_id)
    return {"ok": True, "mudou": True, "arquivos": arquivos}


@router.get("/api/assumir.py", response_class=PlainTextResponse)
def script_assumir():
    """O script do terminal, para quem não tem o vvbuilder-community clonado: curl … | python3 - <job>."""
    with open(os.path.join(os.path.dirname(__file__), "terminal", "assumir.py"), encoding="utf-8") as f:
        return PlainTextResponse(f.read(), media_type="text/x-python; charset=utf-8")
