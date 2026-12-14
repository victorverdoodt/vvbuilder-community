"""As travas da central do VVPost no orquestrador (pesquisa do Claude Code, 14/12, C1 e C5): a central é autônoma (abre
frentes, aprova e junta entregas), então o freio não pode depender do modelo. O que chega com origem "central" (o plugin
do VVPost marca as chamadas da central) passa por tetos fixos aqui, que nenhuma chamada muda:

    FRENTES_SIMULTANEAS  execuções e conversas da central ainda abertas ao mesmo tempo
    FRENTES_POR_HORA     frentes que a central abre numa hora
    TENTATIVAS           quantas vezes a central põe a mesma execução de volta na fila
    DISJUNTOR            frentes seguidas da central que terminaram em falha: a central para de abrir frentes até
                         uma pessoa rearmar (POST /api/central/rearmar, do painel ou da CLI, nunca pela central)

E o que fica com a pessoa mesmo com a central autônoma (RESERVADAS): liberar tudo numa conversa e decidir a ferramenta que
o agente da conversa pediu. A central recebe 403 com o motivo, para dizer à pessoa. A cota de uma conta (o teto de gasto)
também fica com a pessoa: o VVPost recusa o comando à central antes de chegar aqui.

Os tetos são de sintonia (constantes, como o resto do motor): a regra que a pessoa disser no chat ("no máximo 2 frentes")
é gravada e aplicada do lado do VVPost, que só aperta, nunca solta, estes.
"""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import db

router = APIRouter()

ORIGEM = "central"
FRENTES_SIMULTANEAS = 4
FRENTES_POR_HORA = 12
TENTATIVAS = 3
DISJUNTOR = 3

# Uma frente aberta: fila, rodando, esperando alguém ou conversa viva. O resto já terminou.
TERMINADAS = ("delivered", "done", "released", "failed", "gates_failed", "error", "cancelled", "rejected",
              "budget_exceeded", "release_failed", "release_rejected", "encerrada")
FALHAS = ("failed", "gates_failed", "error", "budget_exceeded", "release_failed")
RESERVADAS = {
    "liberar": "liberar tudo numa conversa fica com a pessoa",
    "permissao": "a ferramenta que o agente da conversa pediu é a pessoa quem decide",
}
_REARME = "central_rearmada_em"


def e_central(quem: str | None) -> bool:
    """A chamada veio da central (o plugin manda "central" ou "central:<detalhe>" em by/por/origem)."""
    q = str(quem or "").strip().lower()
    return q == ORIGEM or q.startswith(ORIGEM + ":")


def reservada(acao: str, quem: str | None) -> None:
    """403 quando a central tenta o que fica com a pessoa."""
    if e_central(quem) and acao in RESERVADAS:
        db.log("central", f"recusado à central: {RESERVADAS[acao]}")
        raise HTTPException(403, f"A central não faz isso: {RESERVADAS[acao]}. Peça à pessoa no chat.")


def _rearmada_em() -> datetime | None:
    v = db.settings().get(_REARME)
    if not v:
        return None
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def falhas_seguidas() -> int:
    """Quantas das últimas frentes terminadas da central falharam em sequência (desde o último rearme)."""
    desde = _rearmada_em()
    rows = db.q("""SELECT status FROM jobs WHERE origem = %s AND status = ANY(%s) AND (%s::timestamptz IS NULL OR updated_at > %s)
                   ORDER BY updated_at DESC LIMIT %s""", ORIGEM, list(TERMINADAS), desde, desde, DISJUNTOR)
    n = 0
    for r in rows:
        if r["status"] not in FALHAS:
            break
        n += 1
    return n


def estado() -> dict:
    abertas = db.one("SELECT count(*) AS n FROM jobs WHERE origem = %s AND NOT (status = ANY(%s))", ORIGEM, list(TERMINADAS))
    hora = db.one("SELECT count(*) AS n FROM jobs WHERE origem = %s AND created_at > now() - interval '1 hour'", ORIGEM)
    falhas = falhas_seguidas()
    return {
        "abertas": (abertas or {}).get("n", 0), "na_hora": (hora or {}).get("n", 0), "falhas_seguidas": falhas,
        "disjuntor_aberto": falhas >= DISJUNTOR,
        "tetos": {"simultaneas": FRENTES_SIMULTANEAS, "por_hora": FRENTES_POR_HORA, "tentativas": TENTATIVAS, "disjuntor": DISJUNTOR},
        "reservadas": RESERVADAS,
    }


def exigir_abrir(quem: str | None) -> None:
    """Antes de a central abrir uma frente (execução ou conversa): disjuntor, teto ao mesmo tempo e teto por hora."""
    if not e_central(quem):
        return
    s = estado()
    if s["disjuntor_aberto"]:
        db.log("central", f"disjuntor aberto: {s['falhas_seguidas']} frentes seguidas da central falharam")
        raise HTTPException(423, f"Disjuntor da central aberto: as últimas {s['falhas_seguidas']} frentes dela falharam. "
                                 "Ela não abre frente nova até a pessoa rearmar (painel ou vvpost vvbuilder rearmar). "
                                 "Conte à pessoa o que falhou.")
    if s["abertas"] >= FRENTES_SIMULTANEAS:
        raise HTTPException(429, f"Teto da central: {s['abertas']} frentes dela ainda abertas (máximo {FRENTES_SIMULTANEAS} ao "
                                 "mesmo tempo). Espere uma terminar ou cancele uma.")
    if s["na_hora"] >= FRENTES_POR_HORA:
        raise HTTPException(429, f"Teto da central: {s['na_hora']} frentes abertas na última hora (máximo {FRENTES_POR_HORA}). "
                                 "Espere ou peça à pessoa.")


def exigir_retomar(job_id: int, quem: str | None) -> None:
    """A central põe a mesma execução de volta na fila no máximo TENTATIVAS vezes; depois, só a pessoa."""
    if not e_central(quem):
        return
    job = db.one("SELECT retries, origem FROM jobs WHERE id = %s", job_id)
    if job is None:
        return
    if (job["retries"] or 0) >= TENTATIVAS:
        raise HTTPException(429, f"Teto da central: a execução #{job_id} já voltou à fila {job['retries']} vezes (máximo "
                                 f"{TENTATIVAS}). Abra uma frente com outro pedido ou peça à pessoa.")
    # Pôr de volta na fila reabre uma frente: o disjuntor e os tetos valem como para uma nova.
    exigir_abrir(quem)


def origem_de(quem: str | None) -> str | None:
    return ORIGEM if e_central(quem) else None


class Rearme(BaseModel):
    by: str = Field(default="painel", max_length=120)


@router.get("/api/central/travas")
def get_travas():
    """O que vale para a central agora: frentes abertas e na hora, falhas seguidas, os tetos e o que fica com a pessoa."""
    return estado()


@router.post("/api/central/rearmar")
def rearmar(body: Rearme | None = None):
    """A pessoa rearma o disjuntor: as falhas de antes deixam de contar. A central não rearma o próprio disjuntor."""
    body = body or Rearme()
    if e_central(body.by):
        raise HTTPException(403, "Só a pessoa rearma o disjuntor da central.")
    agora = datetime.now(timezone.utc).isoformat()
    db.q("INSERT INTO settings (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", _REARME, db.j(agora))
    db.log("central", f"disjuntor da central rearmado por {body.by}")
    return {"ok": True, "rearmada_em": agora}
