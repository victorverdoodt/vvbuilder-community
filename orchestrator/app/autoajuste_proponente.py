"""O Proponente do autoajuste: o modelo lê as fraquezas da esteira e escreve as propostas (a etapa 2 do Self-Harness,
arXiv 2606.09498). O autoajuste.py valida; aqui só se propõe.

POST /api/autoajuste/propor cria um job (kind "autoajuste") com um passo só, o "plan" do worker, que é de leitura e não
muda nada. O prompt (autoajuste_prompt.md, fora de prompts/ para não mudar a versão dos prompts que o benchmark mede)
leva:

    superfícies  o que dá para mudar e o valor de hoje
    fraquezas    os grupos de falha da janela (autoajuste.fraquezas), com os títulos como dado externo
    histórico    as propostas dos últimos ciclos e a decisão de cada uma, para não repetir a recusada

A resposta termina num bloco json com as propostas. Cada uma passa pela mesma validação do POST de ciclo (superfície,
valor, muda alguma coisa, não repete outra) e as descartadas ficam no resultado do job com o motivo. Com "validar", as
que sobram viram um ciclo na hora, com o teto pedido; sem ele, ficam no job para alguém mandar ao ciclo.

O paper usa o mesmo modelo como agente e como proponente: o agente do POST é o dos dois. O repositório do job é o do
primeiro caso do benchmark (o worker o cria sozinho, sem GitHub); o Proponente não precisa ler código.
"""

from __future__ import annotations

import json
import re
import secrets
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, ValidationError

from . import autoajuste, benchmark, db, replicas, roteador

router = APIRouter()

PROMPT = Path(__file__).parent / "autoajuste_prompt.md"
TIMEOUT_S = 1800
GRUPOS_MAX = 12
HISTORICO_CICLOS = 5

SUPERFICIES = """- "mecanismos": {nome: true|false}, o que o agente recebe. ferramentas (cada passo carrega só as ferramentas do
  papel dele), mapa (o mapa do repositório no prompt do Planner e do Coder sem plano), fatos (os fatos do ambiente
  confirmados em 3 jobs), guarda (para e retoma o agente que anda em círculo), similares (os jobs parecidos já
  encerrados no prompt), investigacao (MCPs externos nas execuções com DeepSeek; caro, para tarefa difícil).
- "plano": "sempre" (o Planner roda antes do Coder) ou "nunca" (direto ao Coder).
- "max_fixes": inteiro de 0 a 5, quantas rodadas de correção depois de os gates falharem.
- "roteador": {nivel: ["cli:modelo", ...]}, a ordem dos candidatos de um nível do agente auto (simples, media,
  complexa, maxima); o primeiro pronto é o escolhido. Só vale quando o agente do ciclo é o auto.
- "regras": [{"nome": "...", "quando": {"etapa": [...], "nivel": [...], "rodada": N}, "usar": ["cli:modelo", ...],
  "como": "ordem|folga|peso|rodizio|barato"}], regras do roteador que entram antes das de hoje (com o mesmo nome, trocam a
  de hoje). Servem para mudar um passo só (o Fixer da rodada 2, o Planner das complexas) sem mexer no nível inteiro.
  Toda regra tem nome. Só vale quando o agente do ciclo é o auto."""


class ProporInput(BaseModel):
    agente: benchmark.AgenteInput
    k: int = Field(default=autoajuste.K_MAX, ge=1, le=autoajuste.K_MAX)
    dias: int = Field(default=autoajuste.JANELA_DIAS, ge=1, le=180)
    # Valida na hora: as propostas viram um ciclo com este teto (obrigatório com validar).
    validar: bool = False
    teto_usd: float | None = Field(default=None, gt=0, le=1000)
    repeticoes: int = Field(default=autoajuste.REPETICOES, ge=1, le=5)


# ------------------------------------------------------------------ prompt

def _externo(texto: str, nonce: str) -> str:
    from .graph import externo
    return externo(texto, nonce, bloco=False)


def texto_fraquezas(grupos: list[dict], nonce: str) -> str:
    if not grupos:
        return "(nenhuma falha na janela)"
    linhas = []
    for g in grupos[:GRUPOS_MAX]:
        ex = "; ".join(f"#{e['id']} {_externo(str(e.get('titulo') or ''), nonce)}" for e in g["exemplos"])
        linhas.append(f"- {g['jobs']} job(s): {g['causa']} · {g['estado']} · {g['passo']} (repositórios: {', '.join(g['repos']) or '-'}). Exemplos: {ex}")
    if len(grupos) > GRUPOS_MAX:
        linhas.append(f"- (mais {len(grupos) - GRUPOS_MAX} grupo(s) menores)")
    return "\n".join(linhas)


def texto_historico(ciclos: list[dict]) -> str:
    linhas = []
    for c in ciclos:
        for p in c.get("propostas") or []:
            res = p.get("resultado") or {}
            linhas.append(f"- ciclo #{c['id']}: {p['superficie']} {json.dumps(p['delta'], ensure_ascii=False)} → {p['status']}"
                          + (f" ({res['motivo']})" if res.get("motivo") else "") + f"; alvo: {(p.get('auditoria') or {}).get('alvo', '-')}")
    return "\n".join(linhas) or "(nenhum ciclo ainda)"


def texto_sugestoes(sugestoes: list[dict]) -> str:
    if not sugestoes:
        return "(o regulador contínuo não diverge da ordem de hoje)"
    return "\n".join(f"- {x.get('superficie', 'roteador')} {json.dumps(x['delta'], ensure_ascii=False)}: {x['efeito']}" for x in sugestoes)


def montar_prompt(grupos: list[dict], config: dict, ciclos: list[dict], k: int, dias: int, sugestoes: list[dict] | None = None) -> str:
    nonce = secrets.token_hex(4)
    valores = {"sugestoes": texto_sugestoes(sugestoes or []), "superficies": SUPERFICIES, "config": json.dumps(config, ensure_ascii=False, indent=2), "dias": str(dias),
               "fraquezas": texto_fraquezas(grupos, nonce), "historico": texto_historico(ciclos), "k": str(k)}
    texto = PROMPT.read_text(encoding="utf-8")
    for chave, valor in valores.items():
        texto = texto.replace("{{" + chave + "}}", valor)
    return texto


# ------------------------------------------------------------------ resposta

_BLOCO = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S)


def extrair(texto: str) -> list:
    """A lista "propostas" do último bloco json da resposta; sem bloco, o último objeto que abre em {"propostas"."""
    candidatos = _BLOCO.findall(texto or "")
    if not candidatos and (i := (texto or "").rfind('{"propostas"')) >= 0:
        candidatos = [texto[i:]]
    for bruto in reversed(candidatos):
        try:
            dado = json.JSONDecoder().raw_decode(bruto.strip())[0]
        except ValueError:
            continue
        if isinstance(dado, dict) and isinstance(dado.get("propostas"), list):
            return dado["propostas"]
    return []


def ler_propostas(texto: str, k: int, atual: dict, autor: str, agente: str | None = None) -> tuple[list[dict], list[dict]]:
    """(as propostas válidas, até k; as descartadas com o motivo)."""
    validas: list[dict] = []
    descartadas: list[dict] = []
    vistos: set = set()
    for bruta in extrair(texto):
        if not isinstance(bruta, dict):
            descartadas.append({"proposta": bruta, "motivo": "não é um objeto"})
            continue
        try:
            p = autoajuste.PropostaInput(**{**{k_: bruta.get(k_) for k_ in ("superficie", "delta", "alvo", "efeito")},
                                           "risco": str(bruta.get("risco") or "")[:500], "autor": autor})
        except (ValidationError, TypeError) as e:
            descartadas.append({"proposta": bruta, "motivo": f"formato: {str(e).splitlines()[0][:200]}"})
            continue
        motivo = autoajuste.validar_proposta(p, atual, agente)
        chave = (p.superficie, json.dumps(p.delta, sort_keys=True))
        if motivo is None and chave in vistos:
            motivo = "igual a outra proposta"
        if motivo is None and len(validas) >= k:
            motivo = f"passou de {k} propostas"
        if motivo:
            descartadas.append({"proposta": bruta, "motivo": motivo})
            continue
        vistos.add(chave)
        validas.append(p.model_dump())
    return validas, descartadas


# ------------------------------------------------------------------ job

def propor(body: ProporInput) -> dict:
    if autoajuste.modo() == "0":
        raise HTTPException(409, "O autoajuste está desligado (VVBUILDER_AUTOAJUSTE=0).")
    if body.validar and body.teto_usd is None:
        raise HTTPException(400, "Com validar, diga o teto_usd do ciclo.")
    casos = sorted(autoajuste._casos())
    if not casos:
        raise HTTPException(409, "O benchmark não tem casos.")
    benchmark.ensure_repos(casos[:1])
    ticket = {"kind": "autoajuste", "agente": body.agente.model_dump(), "model": body.agente.model or None, "k": body.k,
              "dias": body.dias, "validar": body.validar, "teto_usd": body.teto_usd, "repeticoes": body.repeticoes}
    job = db.one("""INSERT INTO jobs (title, issue, repo, agent, max_fixes, require_approval, status, ticket)
                    VALUES (%s, %s, %s, %s, 0, false, 'running', %s) RETURNING id""",
                 "Autoajuste: propor mudanças na esteira", "O Proponente lê as falhas da esteira e propõe mudanças na configuração.",
                 benchmark.repo_name(casos[0]), body.agente.agent, db.j(ticket))
    assert job is not None
    db.event(job["id"], "info", f"Proponente do autoajuste: até {body.k} proposta(s) a partir das falhas dos últimos {body.dias} dias.")
    resume(job["id"])
    return {"job": job["id"]}


def resume(job_id: int) -> None:
    if not replicas.spawn(job_id, run, job_id, name=f"autoajuste-{job_id}"):
        db.log("autoajuste", f"proponente #{job_id}: outra réplica já conduz")


def _ciclos_recentes() -> list[dict]:
    ciclos = db.q("SELECT id FROM autoajuste_ciclos ORDER BY id DESC LIMIT %s", HISTORICO_CICLOS)
    for c in ciclos:
        c["propostas"] = db.q("SELECT superficie, delta, auditoria, status, resultado FROM autoajuste_propostas WHERE ciclo_id = %s ORDER BY id", c["id"])
    return ciclos


def agente_auto(ticket: dict) -> bool:
    return (ticket.get("agente") or {}).get("agent") == roteador.AUTO


def run(job_id: int) -> None:
    from .graph import Cancelled, StepFailed, dispatch

    job = db.one("SELECT id, title, issue, repo, agent, ticket, client_id FROM jobs WHERE id = %s", job_id)
    assert job is not None
    t = job["ticket"]
    atual = autoajuste.config_atual()
    try:
        sugestoes = autoajuste.get_sugestoes()["propostas"] if agente_auto(t) else []
    except Exception as e:  # a condutância é contexto; sem ela, o Proponente segue
        db.log("autoajuste", f"proponente #{job_id}: sem as sugestões da condutância ({e})", "warn")
        sugestoes = []
    texto = montar_prompt(autoajuste.fraquezas(t["dias"]), atual, _ciclos_recentes(), t["k"], t["dias"], sugestoes)
    try:
        out = dispatch(job, "plan", "plan", {"prompt": texto}, timeout_s=TIMEOUT_S)
    except Cancelled:
        return
    except StepFailed as e:
        db.set_job(job_id, status="failed", current_step=None)
        db.log("autoajuste", f"proponente #{job_id} falhou: {e}", "error")
        return
    agente = t["agente"]
    autor = f"proponente #{job_id} ({agente['agent']}{':' + agente['model'] if agente.get('model') else ''})"
    validas, descartadas = ler_propostas(out.get("plan") or "", t["k"], atual, autor, agente["agent"])
    db.merge_result(job_id, {"propostas": validas, "descartadas": descartadas})
    db.event(job_id, "info", f"{len(validas)} proposta(s) válida(s), {len(descartadas)} descartada(s).")
    if t.get("validar") and validas:
        try:
            ciclo = autoajuste.criar(autoajuste.CicloInput(agente=agente, propostas=validas, repeticoes=t["repeticoes"],
                                                           teto_usd=t["teto_usd"], note=f"proponente #{job_id}"))
            db.merge_result(job_id, {"ciclo": ciclo["id"]})
            db.event(job_id, "info", f"Ciclo #{ciclo['id']} criado para validar as propostas no benchmark.")
        except HTTPException as e:
            db.event(job_id, "error", f"O ciclo não foi criado: {e.detail}")
    db.set_job(job_id, status="analyzed", current_step=None)


@router.post("/api/autoajuste/propor", status_code=201)
def post_propor(body: ProporInput):
    return propor(body)
