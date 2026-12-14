"""Aprovar cada ferramenta na conversa do painel: com "aprovar_ferramentas", o agente pede antes de mudar um arquivo ou
rodar um comando, e a pessoa aprova ou nega no balão; o turno espera.

O worker liga a pergunta na CLI (passo_conversa.py): no Claude Code, a ferramenta de permissão do MCP "permissao"
(--permission-prompt-tool), que a CLI chama para o que não é só leitura; nas CLIs ACP, o session/request_permission do
protocolo (acp_cliente.py). As outras CLIs não perguntam ferramenta por ferramenta, e o turno com elas falha com o
motivo, em vez de rodar sem a pessoa ver.

O pedido passa pelo portão do worker (a rota /canal do job, com o token dele), que repassa a estas rotas:

    POST /api/worker/canal/{job}/permissoes        o pedido (ferramenta e entrada); "aprovada" na hora quando a pessoa
                                                   já disse "sempre" para a ferramenta nesta conversa
    GET  /api/worker/canal/{job}/permissoes/{id}   espera a decisão até 25 s (o MCP repete até PRAZO_S)

e a pessoa decide pelo painel:

    POST /api/conversas/{id}/permissoes/{pid}      {"aprovar": true|false, "sempre": false, "motivo": "", "por": "painel"}
    POST /api/conversas/{id}/liberar               {"por": "painel"}: Liberar tudo, a aprovação sai da conversa; o que
                                                   estava aberto é aprovado e o turno segue sem perguntar

O que ficou aberto quando o turno termina (ou passa de PRAZO_S) vira "expirada": a CLI recebe a recusa.
"""

from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from . import central, db
from .api_worker import worker_auth

router = APIRouter()

# Quanto um pedido espera a pessoa antes de a CLI receber a recusa; o turno tem 1 h (conversa_painel.TURNO_TIMEOUT_S).
PRAZO_S = 1800
# Cada GET do worker espera a decisão até isto (o portão e o MCP repetem).
ESPERA_S = 25
ENTRADA_MAX = 4000

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversa_permissoes (
  id bigserial PRIMARY KEY,
  job_id int NOT NULL REFERENCES jobs(id),
  passo text,
  ferramenta text NOT NULL,
  entrada text NOT NULL DEFAULT '',
  estado text NOT NULL DEFAULT 'aberta',
  motivo text,
  por text,
  criada timestamptz NOT NULL DEFAULT now(),
  decidida timestamptz
);
CREATE INDEX IF NOT EXISTS conversa_permissoes_job ON conversa_permissoes (job_id, id);
"""


def init() -> None:
    db.script(SCHEMA)


class PermissaoInput(BaseModel):
    ferramenta: str = Field(min_length=1, max_length=200)
    entrada: str = Field(default="", max_length=200_000)
    passo: str | None = Field(default=None, max_length=60)


class LiberarInput(BaseModel):
    por: str = Field(default="painel", max_length=120)


class DecisaoInput(BaseModel):
    aprovar: bool
    sempre: bool = False
    motivo: str = Field(default="", max_length=1000)
    por: str = Field(default="painel", max_length=120)


def _job(job_id: int) -> dict:
    job = db.one("SELECT id, status, ticket, result FROM jobs WHERE id = %s AND ticket->>'kind' = 'conversa'", job_id)
    if job is None:
        raise HTTPException(404, "Conversa não encontrada.")
    return job


def pedir(job_id: int, body: PermissaoInput) -> dict:
    job = _job(job_id)
    if not (job["ticket"] or {}).get("aprovar_ferramentas"):
        # A conversa sem aprovação não pergunta: a CLI que pediu segue (o passo já roda num sandbox).
        return {"id": None, "estado": "aprovada"}
    sempre = (job["result"] or {}).get("ferramentas_sempre") or []
    auto = body.ferramenta in sempre
    row = db.one("""INSERT INTO conversa_permissoes (job_id, passo, ferramenta, entrada, estado, motivo, decidida)
                    VALUES (%s, %s, %s, %s, %s, %s, CASE WHEN %s THEN now() END) RETURNING id, estado""",
                 job_id, body.passo, body.ferramenta, body.entrada[:ENTRADA_MAX], "aprovada" if auto else "aberta",
                 "sempre aprovada nesta conversa" if auto else None, auto)
    if not auto:
        db.event(job_id, "info", f"O agente pede para usar {body.ferramenta}: espera a pessoa aprovar.", body.passo)
        _avisar(job_id, int(row["id"]))
    return {"id": int(row["id"]), "estado": row["estado"]}


def _avisar(job_id: int, pid: int) -> None:
    """O webhook de "espera você" (webhook_espera.py), quando configurado: uma vez por pedido, sem a entrada."""
    try:
        from . import webhook_espera
        webhook_espera.disparar(f"ferramenta:{pid}", "ferramenta", job_id, f"Conversa #{job_id} espera você",
                                "O agente pede para usar uma ferramenta: aprove ou negue no balão da conversa.")
    except Exception as e:  # noqa: BLE001 - o aviso ajuda, mas não segura o pedido
        db.log("conversa", f"conversa #{job_id}: aviso da ferramenta não saiu: {e}", "warn")


def esperar(job_id: int, pid: int, espera_s: float = ESPERA_S) -> dict:
    fim = time.monotonic() + max(0.0, min(espera_s, ESPERA_S))
    while True:
        row = db.one("SELECT id, estado, motivo, criada FROM conversa_permissoes WHERE id = %s AND job_id = %s", pid, job_id)
        if row is None:
            raise HTTPException(404, "Pedido de permissão não encontrado.")
        if row["estado"] == "aberta" and db.one("SELECT 1 FROM conversa_permissoes WHERE id = %s AND criada < now() - make_interval(secs => %s)",
                                                 pid, PRAZO_S):
            expirar(job_id, f"sem resposta em {PRAZO_S // 60} minutos", pid)
            continue
        if row["estado"] != "aberta" or time.monotonic() >= fim:
            return {"id": pid, "estado": row["estado"], "motivo": row["motivo"] or ""}
        time.sleep(0.5)


def decidir(job_id: int, pid: int, body: DecisaoInput) -> dict:
    central.reservada("permissao", body.por)
    job = _job(job_id)
    row = db.one("SELECT ferramenta, estado FROM conversa_permissoes WHERE id = %s AND job_id = %s", pid, job_id)
    if row is None:
        raise HTTPException(404, "Pedido de permissão não encontrado.")
    if row["estado"] != "aberta":
        raise HTTPException(409, f"O pedido já está {row['estado']}.")
    estado = "aprovada" if body.aprovar else "negada"
    db.q("UPDATE conversa_permissoes SET estado = %s, motivo = %s, por = %s, decidida = now() WHERE id = %s AND estado = 'aberta'",
         estado, body.motivo.strip() or None, body.por, pid)
    if body.aprovar and body.sempre:
        sempre = list(dict.fromkeys([*((job["result"] or {}).get("ferramentas_sempre") or []), row["ferramenta"]]))
        db.merge_result(job_id, {"ferramentas_sempre": sempre})
    db.event(job_id, "info", f"{body.por} {'aprovou' if body.aprovar else 'negou'} {row['ferramenta']}"
             + (" (sempre, nesta conversa)" if body.aprovar and body.sempre else "") + ".")
    return {"id": pid, "estado": estado}


def liberar(job_id: int, body: LiberarInput) -> dict:
    """Liberar tudo: a conversa deixa de pedir aprovação até o fim (como uma aberta sem ela). O que espera a pessoa é
    aprovado agora; o turno em curso segue com o gancho, mas cada pedido novo volta aprovado na hora (pedir), e os turnos
    seguintes nem ligam a pergunta."""
    central.reservada("liberar", body.por)
    job = _job(job_id)
    if not (job["ticket"] or {}).get("aprovar_ferramentas"):
        return {"liberada": True, "aprovadas": 0}
    db.q("UPDATE jobs SET ticket = ticket - 'aprovar_ferramentas', updated_at = now() WHERE id = %s", job_id)
    feitas = db.q("""UPDATE conversa_permissoes SET estado = 'aprovada', motivo = 'liberado tudo', por = %s, decidida = now()
                     WHERE job_id = %s AND estado = 'aberta' RETURNING id""", body.por, job_id)
    db.event(job_id, "info", f"{body.por} liberou tudo: a conversa não pede mais aprovação"
             + (f" ({len(feitas)} pedido(s) aberto(s) aprovado(s))." if feitas else "."))
    return {"liberada": True, "aprovadas": len(feitas)}


def expirar(job_id: int, motivo: str, pid: int | None = None) -> None:
    """O que ficou aberto no fim do turno (ou passou do prazo): a CLI recebe a recusa."""
    db.q("UPDATE conversa_permissoes SET estado = 'expirada', motivo = %s, decidida = now() WHERE job_id = %s AND estado = 'aberta'"
         + (" AND id = %s" if pid is not None else ""), motivo, job_id, *([pid] if pid is not None else []))


def abertas(job_id: int) -> list[dict]:
    return db.q("SELECT id, passo, ferramenta, entrada, criada FROM conversa_permissoes WHERE job_id = %s AND estado = 'aberta' ORDER BY id",
                job_id)


@router.post("/api/worker/canal/{job_id}/permissoes", dependencies=[Depends(worker_auth)])
def worker_pedir(job_id: int, body: PermissaoInput):
    return pedir(job_id, body)


@router.get("/api/worker/canal/{job_id}/permissoes/{pid}", dependencies=[Depends(worker_auth)])
def worker_esperar(job_id: int, pid: int, espera: float = ESPERA_S):
    return esperar(job_id, pid, espera)


@router.post("/api/conversas/{job_id}/permissoes/{pid}")
def post_decisao(job_id: int, pid: int, body: DecisaoInput):
    """Aprova ou nega a ferramenta que o agente da conversa pediu para usar; "sempre" vale para a ferramenta até o fim da conversa."""
    return decidir(job_id, pid, body)


@router.post("/api/conversas/{job_id}/liberar")
def post_liberar(job_id: int, body: LiberarInput):
    """Liberar tudo: a conversa deixa de pedir aprovação de cada ferramenta até o fim, e o que estava aberto é aprovado."""
    return liberar(job_id, body)
