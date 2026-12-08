"""Não repetir uma tentativa com o estado idêntico ao da que acabou de falhar (o invariante do ponto "repetir").

O item que para por tempo ou pela máquina volta para a fila sem gastar tentativa, até projetos.TEMPO_MAX vezes seguidas
(e depois a auto-cura o devolve). No DW3, a mesma falha se repetia sem nada novo: o mesmo item, as mesmas notas, a
mesma máquina, o mesmo erro. Aqui, cada tentativa que para por tempo leva o hash do que importa:

    o item         os campos que mudam o trabalho (critério, smoke, modelo, turnos, memória...), não o status
    as notas       a nota do gerente mais nova do item (e do item de que ele saiu)
    a principal    quantos itens já entraram (cada um muda a branch de onde a tentativa parte)
    a esteira      as esteiras novas ligadas no projeto, o agente e o modelo
    a máquina      o último boot de um worker (o worker atualizado ou reiniciado conta como mudança)
    o erro         a assinatura do erro, sem números

Duas seguidas com o mesmo hash, o item para já (sem esperar a terceira), com o hash guardado em mesmo_estado. A
auto-cura só o devolve quando o hash de agora é outro; o Retomar do projeto sempre devolve.
"""

from __future__ import annotations

from typing import Any

from . import db, decisoes, esteira_nova

CAMPOS = ("titulo", "descricao", "criterio", "modelo", "modelo_revisor", "modelo_forte", "modelo_visao", "smoke", "auditoria",
          "escopo", "revisao_humana", "memoria", "arquitetura", "descobrir", "turnos", "memoria_mb", "depende_de", "marco",
          "recursos_necessarios", "produz")


def partes(p: dict, it: dict, erro: str | None) -> dict[str, Any]:
    nota = db.one("""SELECT max(n.id) AS id FROM notas_gerente n JOIN jobs j ON j.id = n.job_id
                     WHERE j.ticket->>'projeto' = %s AND j.ticket->>'item' IN (%s, %s)""",
                  str(p["id"]), it["id"], str(it.get("dividido_de") or it["id"]))
    boot = db.one("SELECT max(boot_em) AS em FROM workers")
    return {"item": {k: it.get(k) for k in CAMPOS if it.get(k) is not None},
            "nota": (nota or {}).get("id"),
            "feitos": sum(1 for i in p.get("itens") or [] if i.get("status") == "feito"),
            "esteira": sorted(esteira_nova.ligadas(p["id"])), "agente": p.get("agent"), "modelo": p.get("model"),
            "boot": (boot or {}).get("em"),
            "erro": decisoes.assinatura(erro)}


def do_item(p: dict, it: dict, erro: str | None) -> str | None:
    """O hash do estado do item agora, ou None se não deu para medir (aí o invariante não age)."""
    try:
        return decisoes.estado(partes(p, it, erro))
    except Exception as e:
        db.log("decisoes", f"projeto #{p.get('id')}: estado do item {it.get('id')} não medido: {e}", "warn")
        return None


def repete(tentativas: list[dict]) -> bool:
    """As duas últimas tentativas pararam por tempo com o mesmo estado medido."""
    if len(tentativas) < 2:
        return False
    a, b = tentativas[-2], tentativas[-1]
    return (a.get("status") in ("tempo", "tempo_retomado") and b.get("status") == "tempo"
            and bool(a.get("estado")) and a.get("estado") == b.get("estado"))
