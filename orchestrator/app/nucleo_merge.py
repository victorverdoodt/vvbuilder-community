"""O núcleo sobre o merge: o trem de cada projeto (trem.py) liga sozinho quando o conectoma real mostra que o merge pesa,
e volta sozinho quando o merge não fica mais leve ou o acerto cai. É a lacuna 2 da auditoria do DW3: organizar o merge foi
dos maiores ganhos do projeto (a vez por arquivo, o ensaio na espera, o adiantar conflitos, que já valem por padrão), e o
trem, que junta os PRs em lote com a suíte pesada uma vez, só ligava pela mão do dono.

O sinal vem do conectoma do projeto (nucleo_conectoma.py), nos últimos DIAS dias:

    peso do merge   as passagens pelos nós do merge (o job de conflito, o ensaio na espera da vez, a atualização com a
                    principal e os gates sobre a principal juntada) por item entregue
    sobe            o projeto roda itens em paralelo (paralelo ≥ 2), entregou ao menos MIN_ENTREGUES itens e o peso do merge
                    passa de PESO_MIN
    guarda          o trem vale no projeto; o núcleo compara o peso do merge e o acerto desde a guarda com os de antes: o
                    acerto caiu mais que QUEDA, ou o merge não ficou mais leve depois de MIN_GUARDA itens, volta para sombra

O que o dono pôs no projeto (a coluna trem) vale por cima, e o núcleo não mexe.
"""

from __future__ import annotations

import time
from typing import Any, Callable

from . import db

NOS_MERGE = ("conflito", "ensaio_merge", "atualizar_principal", "gates_juntado")
DIAS = 30
PESO_MIN = 0.5
MIN_ENTREGUES = 6
MIN_GUARDA = 6

_cache: dict[str, tuple[float, Any]] = {}


def peso(g: dict) -> dict:
    """O peso do merge num conectoma: passagens pelos nós do merge por item entregue, e os minutos deles por job."""
    nos = {n["id"]: n for n in g.get("nos") or []}
    entregues = (nos.get("entregue") or {}).get("visitas", 0)
    passagens = sum((nos.get(k) or {}).get("visitas", 0) for k in NOS_MERGE)
    minutos = sum((nos.get(k) or {}).get("minutos_por_job", 0.0) for k in NOS_MERGE)
    return {"entregues": entregues, "passagens": passagens, "por_entrega": round(passagens / entregues, 3) if entregues else None,
            "minutos_por_job": round(minutos, 2), "jobs": g.get("jobs", 0)}


def evidencia(p: dict, g: dict) -> tuple[bool, str, dict]:
    w = peso(g)
    ev = {"tipo": "conectoma", "merge": w, "paralelo": p.get("paralelo")}
    if int(p.get("paralelo") or 1) < 2:
        return False, "o projeto roda um item por vez: não há fila de merge para o trem", ev
    if w["entregues"] < MIN_ENTREGUES:
        return False, f"{w['entregues']} itens entregues em {DIAS} dias: pouco para medir o merge", ev
    if (w["por_entrega"] or 0) < PESO_MIN:
        return False, f"o merge pesa {w['por_entrega']} passagens por item, abaixo de {PESO_MIN}", ev
    return True, f"o merge pesa {w['por_entrega']} passagens por item entregue ({w['minutos_por_job']} min por job)", ev


def ligado(projeto: Any) -> bool:
    """O núcleo ligou o trem no projeto (guarda ou aplicado)? Guardado 60 s; sem banco ou tabela, não."""
    if projeto in (None, ""):
        return False
    agora = time.time()
    if "d" not in _cache or agora - _cache["d"][0] >= 60:
        try:
            rows = db.q("SELECT alvo FROM nucleo_degraus WHERE degrau IN ('guarda', 'aplicado') AND alvo LIKE 'merge:trem@%%'")
            _cache["d"] = (agora, {r["alvo"].rsplit("@", 1)[1] for r in rows})
        except Exception:
            _cache["d"] = (agora, set())
    return str(projeto) in _cache["d"][1]


def limpar() -> None:
    _cache.pop("d", None)


def projetos() -> list[dict]:
    return db.q("""SELECT id, repo, paralelo, coalesce(trem, false) AS trem FROM projetos
                   WHERE finished_at IS NULL OR finished_at > now() - interval '30 days' ORDER BY id""")


def _lados(pid: Any, desde: Any) -> tuple[dict, dict, list[float], list[float]]:
    """O conectoma e o acerto do projeto antes e depois da guarda."""
    from . import condutancia as cd
    from . import nucleo_conectoma as nc
    w, a = nc._escopo(str(pid), None)
    antes = nc._jobs(f"{w} AND j.created_at < %s AND j.created_at >= %s - make_interval(days => %s)", *a, desde, desde, DIAS)
    depois = nc._jobs(f"{w} AND j.created_at >= %s", *a, desde)
    tasks = nc._tasks([j["id"] for j in antes + depois])
    res = db.q("""SELECT id, status, retries, result ? 'delivery' AS delivered, result ? 'errada' AS errada,
                         greatest(jsonb_array_length(coalesce(result->'gate_history', '[]')) - 1, 0) AS fixes
                  FROM jobs WHERE id = ANY(%s)""", [j["id"] for j in antes + depois])
    r = {x["id"]: cd.resultado(bool(x["delivered"]), x["status"], int(x["fixes"] or 0), int(x["retries"] or 0), bool(x.get("errada"))) for x in res}
    sem = [r[j["id"]] for j in antes if r.get(j["id"]) is not None]
    com = [r[j["id"]] for j in depois if r.get(j["id"]) is not None]
    return nc.montar(antes, tasks), nc.montar(depois, tasks), com, sem


def julgar(g_antes: dict, g_depois: dict, com: list[float], sem: list[float], julgar_guarda: Callable,
           alvo: str | None = None) -> tuple[str | None, str]:
    """A guarda do trem: o acerto (julgar_guarda) e o merge, que tem de ficar mais leve."""
    acao, motivo = julgar_guarda(com, sem, alvo=alvo) if alvo else julgar_guarda(com, sem)
    if acao == "voltar":
        return acao, motivo
    pa, pd = peso(g_antes)["por_entrega"], peso(g_depois)["por_entrega"]
    if peso(g_depois)["entregues"] >= MIN_GUARDA and pa is not None and pd is not None and pd >= pa:
        return "voltar", f"o merge não ficou mais leve: {pd} passagens por item contra {pa} antes"
    if acao == "aplicar":
        return acao, f"{motivo}; merge {pa} → {pd} passagens por item"
    return None, motivo


def tick(atual: dict[str, dict], mudar: Callable, modo: str, julgar_guarda: Callable, lista: list[dict] | None = None,
         conectoma: Callable | None = None) -> int:
    from . import nucleo_conectoma, nucleo_fluxo
    conectoma = conectoma or (lambda pid: nucleo_conectoma.conectoma(str(pid), None, DIAS))
    if lista is None:
        try:
            lista = projetos()
        except Exception as e:
            db.log("nucleo", f"projetos do merge: {e}", "warn")
            return 0
    mudou = 0
    for p in lista:
        if p.get("trem"):
            continue  # o dono ligou: vale por cima
        alvo = f"merge:trem@{p['id']}"
        r = atual.get(alvo) or {}
        d = r.get("degrau", "sombra")
        if d == "sombra":
            if (r.get("evidencia") or {}).get("voltou"):
                continue
            pode, motivo, ev = evidencia(p, conectoma(p["id"]))
            est = {"fonte": "conectoma", "merge_por_entrega": {"base": ev["merge"]["por_entrega"], "com": None, "diferenca": None}}
            if not pode:
                if r.get("motivo") != motivo:
                    mudar(alvo, "sombra", motivo, ev, estimativa=est)
                continue
            if modo == "auto":
                mudar(alvo, "guarda", motivo, ev, estimativa=est)
                mudou += 1
            elif (r.get("evidencia") or {}).get("proposto") != motivo:
                mudar(alvo, "sombra", f"subiria para guarda: {motivo}", {**ev, "proposto": motivo}, estimativa=est)
        elif d in ("guarda", "aplicado"):
            ga, gd, com, sem = _lados(p["id"], r["desde"])
            acao, motivo = julgar(ga, gd, com, sem, julgar_guarda, alvo)
            est = {**nucleo_fluxo.medida(com, sem), "merge_por_entrega": {"base": peso(ga)["por_entrega"], "com": peso(gd)["por_entrega"],
                                                                         "diferenca": None}}
            if acao == "voltar":
                mudar(alvo, "sombra", f"voltou sozinho: {motivo}", {**(r.get("evidencia") or {}), "voltou": True}, estimativa=est)
                mudou += 1
            elif acao == "aplicar" and d == "guarda":
                mudar(alvo, "aplicado", f"sem regressão: {motivo}", r.get("evidencia"), estimativa=est)
                mudou += 1
    return mudou
