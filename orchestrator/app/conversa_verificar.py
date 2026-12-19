"""Verificar a conversa: os gates do repositório e, se a pessoa pedir, o Revisor sobre o que a conversa mudou, sem virar job.

Na conversa em modo edição (conversa_painel.py), o agente muda a pasta de turno em turno, mas até aqui a única prova era
a do job: só o Virar job rodava os gates e o Revisor. Agora a pessoa pede "Verificar" quando quiser, e a conversa roda
um turno que não é do agente:

1. o passo "gates" (o mesmo do job, com o vvbuilder.json do repositório) na pasta da conversa, pelo despacho de sempre,
   na máquina que tem a pasta. O worker marca o pedido como da conversa (task["conversa"]) e não manda a prévia ao
   painel Git do VVPost, que é da aprovação de um job;
2. com "revisor", o passo "critique" do Revisor de sempre (reviewer_for: outra CLI, o roteador, "off" desliga), com o
   pedido montado da conversa (pedido_da_conversa) no lugar da issue. O Revisor não muda nada na pasta.

O resultado vira uma mensagem "verificacao" na conversa: cada gate, com o começo da saída do que falhou e o log inteiro
em .vvbuilder/gates/ da pasta, e o veredito e os achados do Revisor. A mensagem entra no histórico do agente (o turno
seguinte pode corrigir o que falhou) e no pedido do Virar job. Nada vai ao Fixer sozinho: a conversa continua da
pessoa.

    POST /api/conversas/{id}/verificar   {"revisor": false, "por": "painel"}   201 {"turno": N}; 409 com um turno rodando

O pedido é a mensagem da pessoa com info.verificar, então o turno pendente volta depois de um reinício do orquestrador
(conversa_painel.retomar) como um turno do agente.
"""

from __future__ import annotations

from typing import Literal
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import conversa_painel as cp
from . import db

router = APIRouter()

AUTOR = "verificacao"
# O começo da saída de um gate que falhou, na mensagem (o log inteiro fica na pasta da conversa).
TRECHO_MAX = 1500
# Os achados do Revisor que entram no texto da mensagem (todos ficam em info).
ACHADOS_MAX = 12


class VerificarInput(BaseModel):
    action: Literal["start", "status", "logs", "follow", "restart", "stop", "destroy"] | None = None
    port: int = Field(default=8080, ge=1, le=65535)
    minutes: int = Field(default=60, ge=5, le=1440)
    security: bool = False
    environment: bool = False
    revisor: bool = False
    por: str = Field(default="painel", max_length=120)


def pedir(job_id: int, body: VerificarInput) -> dict:
    if body.action and (body.revisor or body.security or body.environment):
        raise HTTPException(400, "Execute a operação de ambiente separadamente.")
    job = cp._conversa(job_id)
    if job["status"] != "conversa":
        raise HTTPException(409, "O agente ainda está respondendo." if job["status"] == "running" else "A conversa está fechada.")
    if ((job["ticket"] or {}).get("modo") or "edicao") != "edicao":
        raise HTTPException(400, "Só a conversa em modo edição muda a pasta: no modo leitura não há o que verificar.")
    n = (db.one("SELECT coalesce(max(turno), 0) AS n FROM conversa_mensagens WHERE job_id = %s", job_id) or {"n": 0})["n"] + 1
    if not db.q("UPDATE jobs SET status = 'running', current_step = %s, updated_at = now() WHERE id = %s AND status = 'conversa' "
                "RETURNING id", f"verificar-{n}", job_id):
        raise HTTPException(409, "O agente ainda está respondendo.")
    checks = {k: True for k in ("security", "environment") if getattr(body, k)}
    texto = "Verificar o que a conversa mudou: os gates"
    texto += ", segurança" if body.security else ""
    texto += ", Dockerfile" if body.environment else ""
    texto += " e o Revisor." if body.revisor else "."
    if body.action:
        checks["preview"] = {"action": body.action, "port": body.port, "minutes": body.minutes}
        texto = "Ambiente do projeto · " + body.action
    db.q("INSERT INTO conversa_mensagens (job_id, turno, autor, texto, por, info) VALUES (%s, %s, 'pessoa', %s, %s, %s)",
         job_id, n, texto, body.por, db.j({"verificar": {"revisor": body.revisor, **checks}}))
    db.event(job_id, "info", f"Verificação pedida por {body.por}: os gates{' e o Revisor' if body.revisor else ''}.", f"verificar-{n}")
    cp.retomar(job_id)
    return {"ok": True, "turno": n}


def rodar(job: dict, n: int, pedido: dict) -> None:
    """O turno de verificação pendente (chamado por conversa_painel.rodar): gates, o Revisor se pedido, e a mensagem."""
    from .graph import Cancelled, StepFailed, dispatch

    job_id, key = job["id"], f"verificar-{n}"
    if pedido.get("preview"):
        try:
            out = dispatch(job, key, "gates", {"iteration": 0, "conversa": True, "preview": pedido["preview"]})
            cp.responder(job_id, n, AUTOR, out.get("preview") or "Atualize o worker para usar ambientes.",
                         {"ok": bool(out.get("ok") and out.get("preview")), "preview": True})
        except (StepFailed, Cancelled):
            cp.responder(job_id, n, "erro", "Operação de ambiente interrompida.")
        if (db.one("SELECT status FROM jobs WHERE id = %s", job_id) or {}).get("status") != "cancelled":
            db.set_job(job_id, status="conversa", current_step=None)
        return
    try:
        r = dispatch(job, key, "gates", {"iteration": 0, "conversa": True, **{k: True for k in ("security", "environment") if pedido.get(k)}})
    except Cancelled:
        if (db.one("SELECT status FROM jobs WHERE id = %s", job_id) or {}).get("status") == "cancelled":
            cp.responder(job_id, n, "erro", "A verificação foi cancelada.")
            return
        cp.responder(job_id, n, "erro", "A verificação não saiu (o teto de gasto ou o botão de parar seguraram o passo).")
        db.set_job(job_id, status="conversa", current_step=None)
        return
    except StepFailed as e:
        cp.responder(job_id, n, "erro", f"Os gates não rodaram: {e}")
        db.set_job(job_id, status="conversa", current_step=None)
        return
    gates = r.get("gates") if isinstance(r.get("gates"), dict) else {}
    revisao = revisor(job, n) if pedido.get("revisor") else None
    texto, info = mensagem(bool(r.get("ok")), gates, revisao)
    cp.responder(job_id, n, AUTOR, texto, info)
    db.merge_result(job_id, {"verificacao": {"turno": n, "ok": info["ok"], "gates": info["gates"],
                                             **({"revisor": (revisao or {}).get("veredito")} if revisao else {})}})
    db.event(job_id, "info", f"Verificação: gates {'passaram' if info['ok'] else 'falharam'}"
             + (f", Revisor {revisao.get('veredito') or revisao.get('erro') or revisao.get('pulado')}" if revisao else "") + ".", key)
    db.set_job(job_id, status="conversa", current_step=None)


def revisor(job: dict, n: int) -> dict:
    """O Revisor de sempre sobre o diff da conversa, com o pedido montado dela no lugar da issue."""
    from . import graph

    diff_stat = ((db.one("SELECT result FROM jobs WHERE id = %s", job["id"]) or {}).get("result") or {}).get("diff_stat") or ""
    if not diff_stat.strip():
        return {"pulado": "a conversa ainda não mudou nenhum arquivo"}
    who = graph.reviewer_for(job)
    if who is None:
        return {"pulado": "o Revisor está desligado nas regras (reviewer_agent = off)"}
    alvo = {**job, "issue": cp.pedido_da_conversa(job["id"], diff_stat)}
    try:
        r, who = graph.rodar_revisor(alvo, f"verificar-{n}-revisor", who, job["ticket"] or {}, {}, 0)
    except graph.Cancelled:
        return {"erro": "o teto de gasto ou o botão de parar seguraram o Revisor"}
    except graph.StepFailed as e:
        return {"erro": str(e)[-500:], "agent": who.get("agent")}
    return {"agent": who.get("agent"), "model": r.get("modelo") or who.get("model"), "veredito": r.get("veredito"),
            "resumo": r.get("resumo"), "achados": graph.normalizar_achados(r.get("achados") or [])}


def _trecho(g: dict) -> str:
    saida = str(g.get("output") or "").strip()
    if len(saida) > TRECHO_MAX:
        saida = saida[:TRECHO_MAX] + "\n[...]"
    return saida


def mensagem(ok: bool, gates: dict, revisao: dict | None) -> tuple[str, dict]:
    """(o texto da mensagem, o info): cada gate, o trecho do que falhou e o Revisor."""
    linhas = [f"Gates {'passaram' if ok else 'falharam'}:"]
    for nome, g in gates.items():
        g = g if isinstance(g, dict) else {}
        estado = "pulado" if g.get("pulado") else ("passou" if g.get("ok") else "falhou")
        linhas.append(f"- {nome}: {estado}" + (f" (saída inteira em {g['log']})" if g.get("log") and not g.get("ok") else ""))
        if not g.get("ok") and (t := _trecho(g)):
            linhas.append("```\n" + t + "\n```")
    if not gates:
        linhas.append("- (o worker não devolveu nenhum gate)")
    info: dict = {"ok": ok, "gates": {k: bool((v or {}).get("ok")) for k, v in gates.items() if isinstance(v, dict)}}
    if revisao is not None:
        if revisao.get("pulado") or revisao.get("erro"):
            linhas.append(f"\nRevisor: não rodou, {revisao.get('pulado') or revisao.get('erro')}.")
        else:
            quem = " ".join(x for x in (revisao.get("agent"), f"({revisao['model']})" if revisao.get("model") else "") if x)
            achados = revisao.get("achados") or []
            linhas.append(f"\nRevisor{' ' + quem if quem else ''}: {revisao.get('veredito') or '?'}"
                          + (f". {revisao['resumo']}" if revisao.get("resumo") else ""))
            for f in achados[:ACHADOS_MAX]:
                onde = f"{f.get('arquivo')}:{f.get('linha')}" if f.get("arquivo") else "geral"
                linhas.append(f"- {f.get('gravidade') or '?'} em {onde}: {str(f.get('texto') or '').strip()[:400]}")
            if len(achados) > ACHADOS_MAX:
                linhas.append(f"- (e mais {len(achados) - ACHADOS_MAX} achado(s))")
        info["revisor"] = revisao
    return "\n".join(linhas), info


@router.post("/api/conversas/{job_id}/verificar", status_code=201)
def post_verificar(job_id: int, body: VerificarInput | None = None):
    """Roda os gates do repositório e, com revisor, o Revisor na pasta da conversa em modo edição, sem virar job; o
    resultado volta como mensagem da conversa."""
    return pedir(job_id, body or VerificarInput())
