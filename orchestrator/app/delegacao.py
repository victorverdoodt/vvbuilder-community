"""A política de delegação do projeto (esteira nova delegacao; seções 3.8 e 3.15 do artigo do DW3: 24 "pode aplicar" e 17
"vou dormir", com a autorização ampla renovada 5 vezes com o mesmo texto). O dono diz uma vez, por classe de ação, o que
a esteira e o gerente fazem sem perguntar, com prazo e escopo; cada uso fica no log do projeto.

    retomar             o item parado por tempo ou pela máquina volta sozinho, como na auto_cura (projetos.curavel)
    aprovar_com_revisor o job segurado pelo gerente (não pelo "revisao_humana" do item) entra quando o Revisor aprovou
                        sem bloqueante e a conferência visual não ficou inconclusiva (graph.aprovado_por_delegacao)
    corrigir_infra      o gerente corrige configuração ou teste quebrado pela infraestrutura (o gerente registra o uso)
    atualizar_em_folga  o operador atualiza com scripts/atualizar.sh --se-mudou --em-folga (o gerente registra o uso)

Fica sempre com o dono, e a política recusa: o teto de custo e o saldo, o critério de aceite, mudar teste por motivo que não
seja infraestrutura e o Docker do PC (RESERVADAS).

PUT /api/projetos/{id}/delegacao grava as regras ({"regras": [{"acao": "retomar", "ate": "2026-11-06T00:00:00Z",
"itens": ["62"]}]}; sem "ate", até alguém tirar; sem "itens", o projeto inteiro). GET diz o que vale agora, e
POST /api/projetos/{id}/delegacao/{acao} é o gerente registrando um uso: 403 quando a ação não está delegada.
"""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import db, esteira_nova

router = APIRouter()

ACOES = {
    "retomar": "o item parado por tempo ou pela máquina volta sozinho",
    "aprovar_com_revisor": "o job segurado entra quando o Revisor aprovou sem bloqueante e a visão não ficou inconclusiva",
    "corrigir_infra": "o gerente corrige configuração ou teste quebrado pela infraestrutura",
    "atualizar_em_folga": "o operador atualiza em folga, drenando o worker",
}
RESERVADAS = {
    "teto": "o teto de custo", "saldo": "recarregar o saldo", "criterio": "o critério de aceite",
    "testes": "mudar teste por motivo que não seja infraestrutura", "docker_pc": "o Docker do PC",
}


def _quando(v: str | None) -> datetime | None:
    if not v:
        return None
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError as e:
        raise ValueError(f"ate: {v} não é uma data ISO 8601") from e
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def normalizar(regras: list[dict]) -> list[dict]:
    """As regras que o PUT grava: ação conhecida, nunca uma reservada, prazo ISO e itens como texto."""
    out = []
    for r in regras:
        acao = str((r or {}).get("acao") or "").strip()
        if acao in RESERVADAS:
            raise ValueError(f"{acao}: {RESERVADAS[acao]} fica com o dono, não se delega")
        if acao not in ACOES:
            raise ValueError(f"ação desconhecida: {acao or '(vazia)'} (conhecidas: {', '.join(ACOES)})")
        ate = _quando(r.get("ate"))
        itens = [str(i) for i in r.get("itens") or []]
        out.append({"acao": acao, **({"ate": ate.isoformat()} if ate else {}), **({"itens": itens} if itens else {})})
    return out


def vale(p: dict | None, acao: str, item: str | None = None, agora: datetime | None = None) -> bool:
    """A ação está delegada agora no projeto (com a esteira nova delegacao ligada), para este item?"""
    if not p or "delegacao" not in esteira_nova.ligadas(p.get("id")):
        return False
    agora = agora or datetime.now(timezone.utc)
    for r in p.get("delegacao") or []:
        if r.get("acao") != acao:
            continue
        ate = _quando(r.get("ate"))
        if ate and ate <= agora:
            continue
        if r.get("itens") and (item is None or str(item) not in r["itens"]):
            continue
        return True
    return False


def do_ticket(ticket: dict, acao: str) -> bool:
    """A ação vale para o job deste ticket (item de projeto)?"""
    if (ticket or {}).get("kind") != "projeto" or not ticket.get("projeto"):
        return False
    p = db.one("SELECT id, delegacao FROM projetos WHERE id = %s", int(ticket["projeto"]))
    return vale(p, acao, ticket.get("item"))


def registrar(projeto: int, acao: str, item: str | None, detalhe: str, quem: str) -> None:
    db.log("delegacao", f"projeto #{projeto}: {acao}" + (f" no item {item}" if item else "") + f" por {quem}, sem perguntar "
           f"(delegado): {detalhe[:300]}")


class Regras(BaseModel):
    regras: list[dict] = Field(default_factory=list, max_length=20)


class Uso(BaseModel):
    item: str | None = Field(default=None, max_length=40)
    detalhe: str = Field(default="", max_length=1000)
    by: str = Field(default="gerente", max_length=120)


def _projeto(projeto_id: int) -> dict:
    p = db.one("SELECT id, delegacao FROM projetos WHERE id = %s", projeto_id)
    if p is None:
        raise HTTPException(404)
    return p


@router.get("/api/projetos/{projeto_id}/delegacao")
def get_delegacao(projeto_id: int):
    p = _projeto(projeto_id)
    return {"ligada": "delegacao" in esteira_nova.ligadas(projeto_id), "regras": p.get("delegacao") or [],
            "valem": [a for a in ACOES if vale(p, a)], "acoes": ACOES, "reservadas": RESERVADAS}


@router.put("/api/projetos/{projeto_id}/delegacao")
def put_delegacao(projeto_id: int, body: Regras):
    _projeto(projeto_id)
    try:
        regras = normalizar(body.regras)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    db.q("UPDATE projetos SET delegacao = %s WHERE id = %s", db.j(regras), projeto_id)
    db.log("delegacao", f"projeto #{projeto_id}: política de delegação gravada: "
           + (", ".join(r["acao"] + (f" até {r['ate']}" if r.get("ate") else "") for r in regras) or "nenhuma"))
    return {"regras": regras}


@router.post("/api/projetos/{projeto_id}/delegacao/{acao}")
def usar(projeto_id: int, acao: str, body: Uso | None = None):
    body = body or Uso()
    if acao in RESERVADAS:
        raise HTTPException(403, f"{RESERVADAS[acao]} fica com o dono")
    if not vale(_projeto(projeto_id), acao, body.item):
        raise HTTPException(403, f"{acao} não está delegada agora neste projeto" + (f" para o item {body.item}" if body.item else ""))
    registrar(projeto_id, acao, body.item, body.detalhe, body.by)
    return {"ok": True}
