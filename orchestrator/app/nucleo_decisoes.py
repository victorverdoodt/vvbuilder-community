"""O núcleo sobre os pontos de decisão que estavam em sombra: a sombra passa a agir quando o replay dos casos reais e o
benchmark sintético concordam que ela erra menos que a regra. É a lacuna 1 da auditoria do DW3: a triagem da falha dos
gates gravava o que faria (triagem.py), ganhava no replay (4 certas contra 2 da regra nos casos do DW3) e não fazia nada.

    alvo                 o que a sombra faz quando age
    decisao:triagem      a falha dos gates lida como infra refaz os gates uma vez sem gastar rodada do Fixer; a lida como
                         limite de tempo ou de progresso vai ao Fixer com o pedido de medir antes de mudar código; a mesma
                         falha três rodadas seguidas, sem nota nova, vai ao Planner (replanejar) antes do Fixer

A evidência (evidencia) precisa das duas fontes: no replay, a sombra soma mais valor que a regra e não erra mais casos;
no sintético (política sombra contra a regra, na mistura do DW3), o acerto do ponto é maior. Em guarda, a sombra age em
todos os jobs, e a guarda compara o resultado deles com os de antes (julgar_guarda); caiu, volta sozinha. Os outros
pontos (recursos, próximo item) entram aqui quando a ação deles tiver onde agir; hoje só a triagem tem.

Os pontos da fase 2 (recursos, falhar_cedo, fila, vagas) saem da sombra por projeto (tick_projetos), pelo critério da
seção 8 do plano medido em saida_sombra.py, com o alvo "decisao:<ponto>@<projeto>":

    sombra     o critério cumprido vira proposta no cartão; a primeira subida de cada ponto espera o pedido "aprovar"
               do Victor (em "decisao:<ponto>" vale para todos os projetos, em "decisao:<ponto>@<projeto>" só para ele).
               Aprovado e com o núcleo em auto, sobe para guarda
    guarda     o critério continua medido: o erro mediano acima de saida_sombra.REBAIXA (45 %) volta para a sombra;
               GUARDA_DIAS dias em guarda com o critério ainda cumprido sobem para aplicado
    aplicado   o mesmo rebaixamento vale

O que cada ponto faz quando age (os núcleos que o worker dá ao sandbox, cortar a rodada de gates, a ordem do claim, as
vagas do grupo) lê age_no_projeto; enquanto um ponto não tem onde agir, a subida fica só registrada.
"""

from __future__ import annotations

import time
from typing import Any, Callable

from . import db

PONTOS = ("triagem",)
GUARDA_DIAS = 14
MISTURA = "dw3"
SINTETICO_S = 6 * 3600

_cache: dict[str, tuple[float, Any]] = {}


def evidencia(ponto: str, replay: dict, sintetico: dict) -> tuple[bool, str, dict, dict]:
    """(pode agir, o motivo, a evidência, a estimativa) para o ponto, pelo replay e pelo sintético."""
    p = next((x for x in replay.get("pontos") or [] if x["ponto"] == ponto), None)
    ev: dict[str, Any] = {"tipo": "replay_e_sintetico", "ponto": ponto}
    if not p or not p.get("tem_sombra"):
        return False, "sem casos com sombra no replay", ev, {}
    r, s = p["regra"], p["sombra"]
    ev["replay"] = {"casos": p["casos"], "regra": r, "sombra": s}
    pr = ((sintetico.get("politicas") or {}).get("regra") or {}).get("pontos", {}).get(ponto) or {}
    ps = ((sintetico.get("politicas") or {}).get("sombra") or {}).get("pontos", {}).get(ponto) or {}
    ev["sintetico"] = {"mistura": sintetico.get("mistura"), "acerto_regra": pr.get("acerto"), "acerto_sombra": ps.get("acerto")}
    est = {"fonte": "replay", "valor": {"base": r["valor"], "com": s["valor"], "diferenca": round(s["valor"] - r["valor"], 4)},
           "acerto_sintetico": {"base": pr.get("acerto"), "com": ps.get("acerto"),
                                "diferenca": round((ps.get("acerto") or 0) - (pr.get("acerto") or 0), 4)}}
    if s["valor"] <= r["valor"] or s["errada"] > r["errada"]:
        return False, f"no replay a sombra não ganha da regra ({s['valor']} contra {r['valor']}, {s['errada']} erradas contra {r['errada']})", ev, est
    if pr.get("acerto") is None or ps.get("acerto") is None or ps["acerto"] <= pr["acerto"]:
        return False, f"no sintético a sombra não acerta mais ({ps.get('acerto')} contra {pr.get('acerto')})", ev, est
    return True, (f"no replay {s['certa']} certas e {s['errada']} erradas contra {r['certa']} e {r['errada']} da regra; no "
                  f"sintético acerta {ps['acerto']:.0%} contra {pr['acerto']:.0%}"), ev, est


def fontes(replay: Callable | None = None, sintetico: Callable | None = None) -> tuple[dict, dict]:
    """O replay de todos os casos e o sintético da mistura do DW3, guardados SINTETICO_S."""
    agora = time.time()
    if "f" in _cache and agora - _cache["f"][0] < SINTETICO_S:
        return _cache["f"][1]
    if replay is None:
        from . import decisoes_replay
        replay = decisoes_replay.rodar
    if sintetico is None:
        from . import sintetico as sn
        sintetico = lambda: sn.rodar(MISTURA, 200, 3)  # noqa: E731
    out = (replay(), sintetico())
    _cache["f"] = (agora, out)
    return out


def age(ponto: str) -> bool:
    """A sombra do ponto age (o núcleo a pôs em guarda ou aplicada)? Guardado 60 s; sem banco ou tabela, não."""
    agora = time.time()
    if "d" not in _cache or agora - _cache["d"][0] >= 60:
        try:
            rows = db.q("SELECT alvo FROM nucleo_degraus WHERE degrau IN ('guarda', 'aplicado') AND alvo LIKE 'decisao:%%'")
            _cache["d"] = (agora, {r["alvo"].split(":", 1)[1] for r in rows})
        except Exception:
            _cache["d"] = (agora, set())
    return ponto in _cache["d"][1]


def age_no_projeto(ponto: str, projeto: int | None) -> bool:
    """O ponto da fase 2 age neste projeto (o núcleo o pôs em guarda ou aplicado)? Guardado 60 s."""
    if projeto is None:
        return False
    agora = time.time()
    if "p" not in _cache or agora - _cache["p"][0] >= 60:
        try:
            rows = db.q("SELECT alvo FROM nucleo_degraus WHERE degrau IN ('guarda', 'aplicado') AND alvo LIKE 'decisao:%%@%%'")
            _cache["p"] = (agora, {r["alvo"].split(":", 1)[1] for r in rows})
        except Exception:
            _cache["p"] = (agora, set())
    return f"{ponto}@{projeto}" in _cache["p"][1]


def alvo_projeto(ponto: str, projeto: int) -> str:
    return f"decisao:{ponto}@{projeto}"


def aprovado(ponto: str, projeto: int) -> bool:
    """O Victor aprovou a primeira subida do ponto (para todos os projetos ou para este)?"""
    r = db.one("""SELECT 1 AS ok FROM nucleo_pedidos WHERE acao = 'aprovar' AND alvo IN (%s, %s) LIMIT 1""",
               f"decisao:{ponto}", alvo_projeto(ponto, projeto))
    return bool(r)


def limpar() -> None:
    _cache.pop("d", None)
    _cache.pop("p", None)


def acertos(desde: Any) -> tuple[list[float], list[float]]:
    """O resultado dos jobs depois que a sombra passou a agir e o dos de antes (a mesma quantidade, no mínimo 10)."""
    from . import condutancia as cd
    rows = db.q("""
        SELECT j.status, j.retries, j.result ? 'delivery' AS delivered, j.result ? 'errada' AS errada, j.created_at >= %s AS depois,
               greatest(jsonb_array_length(coalesce(j.result->'gate_history', '[]')) - 1, 0) AS fixes
        FROM jobs j WHERE (j.result ? 'delivery' OR j.status IN ('rejected', 'gates_failed'))
          AND coalesce(j.ticket->>'kind', '') <> ALL(%s) ORDER BY j.id DESC LIMIT 400""", desde, list(cd.FORA))
    com, sem = [], []
    for r in rows:
        e = cd.resultado(bool(r["delivered"]), r["status"], int(r["fixes"] or 0), int(r["retries"] or 0), bool(r.get("errada")))
        if e is not None:
            (com if r["depois"] else sem).append(e)
    return com, sem[:max(len(com), 10)]


def tick(atual: dict[str, dict], mudar: Callable, modo: str, julgar_guarda: Callable,
         replay: dict | None = None, sintetico: dict | None = None) -> int:
    from . import nucleo_fluxo
    if replay is None or sintetico is None:
        try:
            replay, sintetico = fontes()
        except Exception as e:
            db.log("nucleo", f"replay e sintético das decisões: {e}", "warn")
            return 0
    mudou = 0
    for ponto in PONTOS:
        alvo = f"decisao:{ponto}"
        r = atual.get(alvo) or {}
        d = r.get("degrau", "sombra")
        if d == "sombra":
            if (r.get("evidencia") or {}).get("voltou"):
                continue
            pode, motivo, ev, est = evidencia(ponto, replay, sintetico)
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
            com, sem = acertos(r["desde"])
            acao, motivo = julgar_guarda(com, sem, alvo=alvo)
            if acao == "voltar":
                mudar(alvo, "sombra", f"voltou sozinha: {motivo}", {**(r.get("evidencia") or {}), "voltou": True},
                      estimativa=nucleo_fluxo.medida(com, sem))
                mudou += 1
            elif acao == "aplicar" and d == "guarda":
                mudar(alvo, "aplicado", f"sem regressão: {motivo}", r.get("evidencia"), estimativa=nucleo_fluxo.medida(com, sem))
                mudou += 1
    return mudou


def _dias_desde(desde: Any) -> float:
    try:
        return (time.time() - desde.timestamp()) / 86400
    except AttributeError:
        return 0.0


def tick_projetos(atual: dict[str, dict], mudar: Callable, modo: str, criterio: Callable | None = None,
                  projetos: list[int] | None = None) -> int:
    """A saída da sombra por projeto dos pontos da fase 2. Devolve quantos alvos mudaram de degrau."""
    from . import saida_sombra
    criterio = criterio or saida_sombra.criterio
    mudou = 0
    for projeto in (projetos if projetos is not None else saida_sombra.projetos()):
        for ponto in saida_sombra.PONTOS:
            alvo = alvo_projeto(ponto, projeto)
            r = atual.get(alvo) or {}
            d = r.get("degrau", "sombra")
            if d == "recusado":
                continue
            c = criterio(ponto, projeto)
            ev = {"tipo": "saida_sombra", "ponto": ponto, "projeto": projeto, "criterio": c}
            antes = r.get("evidencia") or {}
            if d == "sombra":
                if not c["sai"]:
                    if not r or (antes.get("criterio") or {}).get("sai") is not False or antes.get("proposto"):
                        mudar(alvo, "sombra", c["motivo"], ev)
                    continue
                if modo == "auto" and aprovado(ponto, projeto):
                    mudar(alvo, "guarda", f"saiu da sombra: {c['motivo']}", ev)
                    mudou += 1
                elif antes.get("proposto") != c["motivo"]:
                    mudar(alvo, "sombra", f"pronto para sair da sombra: {c['motivo']}. A primeira subida do ponto espera o "
                                          f"pedido \"aprovar\" do Victor", {**ev, "proposto": c["motivo"], "aguarda": "aprovar"})
            elif d in ("guarda", "aplicado"):
                if c.get("rebaixa"):
                    mudar(alvo, "sombra", f"voltou sozinho: {c['motivo']}", {**ev, "voltou": True})
                    mudou += 1
                elif d == "guarda" and c["sai"] and _dias_desde(r.get("desde")) >= GUARDA_DIAS:
                    mudar(alvo, "aplicado", f"{GUARDA_DIAS} dias em guarda com o critério cumprido: {c['motivo']}", ev)
                    mudou += 1
    return mudou
