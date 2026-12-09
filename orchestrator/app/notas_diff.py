"""Notas na linha do diff (item 2 dos aprendizados do Orca): na revisão humana, a pessoa anota uma linha do diff da
entrega (no painel Git do VVPost, pelo plugin vvpost-vvbuilder) e cada nota vai ao Fixer presa ao arquivo e à linha.

O caminho é o mesmo dos achados do Revisor (fase 2b do canal): com o mecanismo `canal`, cada nota vira uma mensagem
aberta da pessoa para o Fixer, que responde (resolvida ou contestada, com o motivo) e a revisão seguinte lê a resposta.
Sem o canal, as notas vão só no texto do pedido de mudança. Nos dois casos o pedido entra em `pedidos_humanos`, que o
Revisor confere ponto a ponto (regua.pedidos_text).

    POST /api/jobs/{id}/decision  {"approved": false, "changes": true, "note": "...", "notas": [
        {"arquivo": "src/a.py", "linha": 12, "lado": "proposta", "texto": "trate o 404", "trecho": "return None"}]}
"""

from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

from . import db

NOTAS_MAX = 50
TEXTO_MAX = 2000
TRECHO_MAX = 400
LADOS = ("proposta", "base")


class NotaDiff(BaseModel):
    """Uma nota presa a uma linha do diff: `proposta` é o lado novo (a linha no arquivo do job), `base` o de antes."""
    arquivo: str = Field(min_length=1, max_length=500)
    linha: int = Field(ge=1, le=10_000_000)
    lado: str = "proposta"
    texto: str = Field(min_length=1, max_length=TEXTO_MAX)
    # A linha como a pessoa a viu: o número muda quando o Fixer mexe no arquivo, o trecho ajuda a achar de novo.
    trecho: str = Field(default="", max_length=TRECHO_MAX)

    @field_validator("lado")
    @classmethod
    def _lado(cls, v: str) -> str:
        if v not in LADOS:
            raise ValueError(f"lado: use {', '.join(LADOS)}")
        return v

    @field_validator("texto")
    @classmethod
    def _texto(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("texto vazio")
        return v


def normalizar(notas) -> list[dict]:
    """As notas que chegaram na decisão (o dict do model_dump, ou o que um teste passa), conferidas e sem repetidas."""
    out, vistas = [], set()
    for n in (notas or [])[:NOTAS_MAX]:
        try:
            nota = (n if isinstance(n, NotaDiff) else NotaDiff(**n)).model_dump()
        except (TypeError, ValueError):
            continue
        nota["texto"], nota["trecho"] = nota["texto"].strip(), nota["trecho"].strip()
        chave = (nota["arquivo"], nota["linha"], nota["lado"], nota["texto"])
        if chave not in vistas:
            vistas.add(chave)
            out.append(nota)
    return out


def onde(nota: dict) -> str:
    return f"{nota['arquivo']}:{nota['linha']}" + (" (lado de antes)" if nota["lado"] == "base" else "")


def montar(nota_geral: str, notas: list[dict], ids: list[int | None] | None = None) -> str:
    """O pedido de mudança como texto: o comentário geral e uma linha por nota, com o trecho e o id no canal."""
    partes = [nota_geral.strip()] if nota_geral.strip() else []
    if notas:
        linhas = []
        for i, n in enumerate(notas):
            mid = (ids or [None] * len(notas))[i]
            linha = f"- `{onde(n)}`" + (f" (canal #{mid})" if mid else "") + f": {n['texto']}"
            if n["trecho"]:
                linha += f"\n  > {n['trecho']}"
            linhas.append(linha)
        partes.append("Notas na linha do diff (o número é o da linha que a pessoa leu; se o arquivo mudou, ache pelo trecho):\n"
                      + "\n".join(linhas))
        if any(ids or []):
            from . import canal
            partes.append(canal.PEDIDO_AO_FIXER)
    return "\n\n".join(partes)


def ao_canal(job: dict, ticket: dict | None, notas: list[dict], by: str | None) -> list[int | None]:
    """Com o mecanismo canal, cada nota vira uma mensagem aberta da pessoa para o Fixer (tipo achado, como os do
    Revisor). Sem o canal, ou se o canal falhar, as notas seguem só no texto do pedido."""
    if not notas:
        return []
    try:
        from . import canal, mecanismos
        if not mecanismos.do_job(job, ticket).get("canal"):
            return [None] * len(notas)
        de = "pessoa" if (by or "painel") in ("painel", "pessoa") else f"pessoa:{by}"[:60]
        return [canal.postar(job["id"], "review", de, "achado", f"[nota da revisão] {onde(n)}: {n['texto']}"
                             + (f"\n> {n['trecho']}" if n["trecho"] else ""), para="fixer", estado="aberta") for n in notas]
    except Exception as e:  # noqa: BLE001 - o canal é um braço: sem ele, o pedido segue pelo texto
        db.log("canal", f"job #{job['id']}: notas do diff não postadas no canal: {e}", "warn")
        return [None] * len(notas)


def pedido_de_mudanca(job: dict, ticket: dict | None, decision: dict, state: dict) -> dict:
    """O "Pedir mudança" da revisão humana, com as notas na linha do diff: o que o grafo grava para o Fixer e o Revisor."""
    from . import regua
    by = decision.get("by") or "painel"
    notas = normalizar(decision.get("notas"))
    texto = montar(str(decision.get("note") or ""), notas, ao_canal(job, ticket, notas, by))
    geral = str(decision.get("note") or "").strip()
    partes = [geral] if geral else []
    if notas:
        partes.append(f"{len(notas)} nota(s) na linha do diff")
    db.event(job["id"], "info", f"Mudança pedida por {by}: {'; '.join(partes)}. Vai para o Fixer (conta como uma rodada de correção).")
    return {"approval": decision, "human_changes": texto, "human_review": True,
            "pedidos_humanos": [*(state.get("pedidos_humanos") or []), {"by": by, "nota": texto}][-regua.PEDIDOS_MAX:]}
