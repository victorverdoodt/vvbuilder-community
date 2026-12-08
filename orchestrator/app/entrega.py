"""A entrega na moeda única: a entrega vale tudo (decisão do Victor, 07/11).

O que a esteira persegue é a entrega. Custo e tempo nunca compram a desistência: a tarefa que demora pede diagnóstico
(quebrar mais a tarefa, a ferramenta que falta, a infra com defeito), não parada. Só quando entregar é impossível de
verdade o custo inteiro conta como perda. Antes, a entrega valia 1 (depois, as horas humanas que poupa · LAMBDA_H), e
no sintético o aprendiz da triagem aprendeu a desistir para economizar: com o peso de hoje, ele deixava de entregar de
36 % a 47 % das tarefas que dariam certo (sintetico_peso.py).

A moeda passa a ser lexicográfica:

    chave(entregou, errada, custo)   a ordem para comparar duas políticas ou dois resultados: a entrega errada é a pior,
                                     depois a não entregue, depois a entregue; o custo só desempata entre iguais
    valor                            o escalar para quem precisa de um número (a Beta do aprendiz, a condutância):
                                     V = entrega · PESO − US$ · LAMBDA_USD − horas · LAMBDA_H − ERRADA_FATOR · PESO · errada,
                                     com PESO acima de qualquer custo plausível de um job, para a ordem do escalar ser a
                                     da chave: entregar sempre vale mais que qualquer economia
    normalizado                      V / PESO, em entregas: o custo entra como fração da entrega, só para desempatar

A entrega errada continua pior que não entregar (ERRADA_FATOR entregas), e a política que a aumenta não sobe.

    GET  /api/esteira/entrega            o peso, o fator da errada, o custo a partir do qual o escalar deixa de ser
                                         lexicográfico, e o peso vivo com os jobs fora do regime

O peso vivo: PESO é o piso, e a cada volta do núcleo (atualizar, no líder) o peso passa a max(o peso de antes, PESO,
PESO_MULT × o p99 do custo dos jobs dos últimos PESO_DIAS dias, com PESO_MIN_JOBS ou mais). É uma catraca: só sobe,
porque é um majorante e o V registrado não muda de escala para baixo; baixar é decisão da pessoa. Fica em settings
(CHAVE), e cada réplica o lê com cache de PESO_CACHE_S: o mesmo job tem o mesmo V em qualquer réplica e depois do restart. Assim o escalar segue a ordem da chave mesmo quando os
jobs ficam mais caros. Os jobs cujo custo passa do peso de então são os "fora do regime": neles, o escalar podia
preferir desistir a entregar, e a volta acusa no log do painel quando aparece um novo. Sem a volta (o sintético, os
testes), o peso é PESO. Quando a chave() entrar no juiz e na forja, a escala do V deixa de pesar nas comparações: o
escalar fica para a condutância e para mostrar.
"""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter

from . import decisoes_replay as dr

router = APIRouter()

PESO = 10.0  # a entrega em V: acima do custo de qualquer job plausível (US$ 25 ou 40 h da esteira); o sintético vai a 9
ERRADA_FATOR = 3.0  # a entrega errada custa três entregas certas
PESO_MULT = 3.0  # o peso vivo fica a esta distância do p99 do custo
PESO_DIAS = 30
PESO_MIN_JOBS = 20

PESO_CACHE_S = 600  # quanto cada réplica guarda o peso lido do banco (o tempo de uma volta do núcleo)
CHAVE = "entrega_peso_vivo"  # a linha de settings com o peso vivo, para todas as réplicas e depois do restart

_vivo: dict[str, Any] = {}


def custo(usd: float | None, horas_esteira: float | None) -> float:
    return (usd or 0) * dr.LAMBDA_USD + (horas_esteira or 0) * dr.LAMBDA_H


def chave(entregou: bool, errada: bool, custo_v: float) -> tuple[int, float]:
    """A ordem lexicográfica (maior é melhor): errada < não entregue < entregue, e o custo menor desempata."""
    return (-1 if errada else 1 if entregou else 0), -custo_v


def peso(repo: str | None = None, nivel: str | None = None, configuradas: dict[str, Any] | None = None) -> float:
    """O mesmo em todo repositório e nível: a entrega vale tudo em todos. Os argumentos ficam para quem já chama assim.
    É o peso vivo quando a volta do núcleo já o mediu; senão, PESO."""
    agora = time.time()
    if agora - float(_vivo.get("lido_em") or 0) > PESO_CACHE_S:
        _vivo["lido_em"] = agora
        try:
            from . import db
            gravado = (db.one("SELECT value FROM settings WHERE key = %s", CHAVE) or {}).get("value") or {}
            _vivo.update({k: gravado[k] for k in ("peso", "fora", "regime") if k in gravado})
        except Exception:  # noqa: BLE001 - sem banco (o sintético, os testes puros): o piso
            pass
    return max(PESO, float(_vivo.get("peso") or PESO))


def valor(entrega: float, usd: float | None, horas_esteira: float | None, errada: bool = False,
          repo: str | None = None, nivel: str | None = None, configuradas: dict[str, Any] | None = None) -> float:
    """V com a entrega acima de qualquer custo. `entrega` em [0, 1] (a fração entregue)."""
    p = peso()
    return entrega * p - custo(usd, horas_esteira) - (ERRADA_FATOR * p if errada else 0.0)


def normalizado(entrega: float, usd: float | None, horas_esteira: float | None, errada: bool = False,
                repo: str | None = None, nivel: str | None = None, configuradas: dict[str, Any] | None = None) -> float:
    """V em entregas (V / PESO): a entrega certa perto de 1, a não entregue perto de 0, a errada perto de −3."""
    return valor(entrega, usd, horas_esteira, errada) / peso()


def custos(dias: int = PESO_DIAS) -> list[dict]:
    """O custo em V de cada job decidido dos últimos dias (US$ dos agentes e horas dos passos), fora os da própria esteira."""
    from . import condutancia as cd
    from . import db
    rows = db.q("""
        SELECT j.id, j.repo, (SELECT sum(r.cost_usd) FROM agent_runs r WHERE r.job_id = j.id)::float AS usd,
               (SELECT sum(extract(epoch FROM t.finished_at - t.claimed_at)) FROM tasks t WHERE t.job_id = j.id
                  AND t.finished_at IS NOT NULL AND t.claimed_at IS NOT NULL)::float / 3600 AS horas
        FROM jobs j WHERE j.created_at > now() - make_interval(days => %s) AND j.agent <> 'deploy'
          AND coalesce(j.ticket->>'kind', '') <> ALL(%s)
          AND (j.result ? 'delivery' OR j.status NOT IN ('queued', 'running', 'awaiting_approval', 'awaiting_answer', 'paused'))""",
                dias, list(cd.FORA))
    return [{"job": r["id"], "repo": r["repo"], "usd": r["usd"] or 0.0, "horas": r["horas"] or 0.0,
             "custo": custo(r["usd"], r["horas"])} for r in rows]


def regime(cs: list[dict], peso_atual: float | None = None) -> dict[str, Any]:
    """O peso vivo e os jobs fora do regime (custo acima do peso de agora)."""
    valores = sorted(c["custo"] for c in cs)
    p99 = valores[min(len(valores) - 1, int(0.99 * len(valores)))] if valores else 0.0
    atual = peso() if peso_atual is None else peso_atual
    # A catraca: o peso é um majorante e só sobe (quando os jobs encarecem); baixar é decisão da pessoa, não da volta.
    vivo = max(atual, PESO, PESO_MULT * p99 if len(valores) >= PESO_MIN_JOBS else PESO)
    fora = sorted((c for c in cs if c["custo"] > atual), key=lambda c: -c["custo"])
    return {"jobs": len(valores), "p99": round(p99, 3), "peso": round(vivo, 3), "peso_atual": round(atual, 3),
            "fora_do_regime": len(fora), "exemplos": [{**c, "custo": round(c["custo"], 3)} for c in fora[:5]]}


def atualizar(cs: list[dict] | None = None) -> dict[str, Any]:
    """Uma volta: mede o regime com o peso de agora, acusa os jobs novos fora dele e passa ao peso vivo. Nunca derruba."""
    from . import db
    try:
        r = regime(custos() if cs is None else cs)
    except Exception as e:  # noqa: BLE001
        db.log("entrega", f"peso vivo: {e}", "warn")
        return {}
    vistos = set(_vivo.get("fora") or [])
    novos = [c for c in r["exemplos"] if c["job"] not in vistos]
    if novos:
        db.log("entrega", f"{r['fora_do_regime']} job(s) com custo acima do peso da entrega ({r['peso_atual']}): ali o escalar "
               f"preferia desistir a entregar. O maior: job #{novos[0]['job']} ({novos[0]['repo']}), custo {novos[0]['custo']} "
               f"(US$ {novos[0]['usd']:.2f}, {novos[0]['horas']:.1f} h). O peso vivo passa a {r['peso']}.", "warn")
    gravar = {"peso": r["peso"], "fora": sorted(vistos | {c["job"] for c in r["exemplos"]})[-500:], "regime": r}
    try:
        db.q("""INSERT INTO settings (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value""",
             CHAVE, db.j(gravar))
    except Exception as e:  # noqa: BLE001
        db.log("entrega", f"peso vivo não gravado: {e}", "warn")
    _vivo.update({**gravar, "lido_em": time.time()})
    return r


@router.get("/api/esteira/entrega")
def api_entrega() -> dict[str, Any]:
    p = peso()
    return {"principio": "a entrega vale tudo: custo e tempo só desempatam entre resultados com a mesma entrega",
            "peso": p, "peso_piso": PESO, "errada_fator": ERRADA_FATOR,
            "lexicografico_ate": {"usd": p / dr.LAMBDA_USD, "horas": p / dr.LAMBDA_H}, "vivo": _vivo.get("regime")}
