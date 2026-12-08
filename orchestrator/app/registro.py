"""O registro do núcleo: as estatísticas suficientes de cada alvo, com decaimento exponencial, mantidas por evento
(revisão de arquitetura do núcleo, seção 3.2).

Por (alvo, chave de contexto, opção) a linha guarda o peso, a soma, a soma dos quadrados e um histograma de BINS faixas
em escala log (o peso de cada faixa e, depois, a soma dos valores dela: 2 × BINS números), com o decaimento para a frente: cada evento entra com o peso 2^((quando − MARCO) / meia-vida) e a
leitura divide por 2^((agora − MARCO) / meia-vida). Somar é comutativo, então o evento fora de ordem conta igual e a
soma é um UPDATE atômico (duas réplicas não perdem uma a outra). É O(1) por evento e por leitura, para qualquer
janela, em vez de reler o histórico a cada volta.

O log de eventos continua onde está (agent_runs, decisoes, tasks): o registro é uma projeção dele, reconstruível a
qualquer hora (reconstruir), e a projeção incremental tem de bater com a conta do zero (test_registro).

    quantil(alvo, chaves, q)   o p_q da célula mais específica com peso efetivo ≥ N_MIN; sem nenhuma, None (quem
                               chama fica com a constante de hoje)

Os alvos de hoje (alimentados em observar_execucao, a cada execução de agente registrada):

    turnos      turnos da execução, por agente|modelo|passo|plano (a estimativa do Planner em potência de 2),
                agente|modelo|passo, agente|passo e passo
    tokens      tokens de entrada não cacheados, pelas mesmas chaves
"""

from __future__ import annotations

import math
import time
from typing import Any, Iterable

from . import db

MEIA_VIDA_DIAS = 30.0
N_MIN = 8.0
BINS = 64
LOG_MIN, LOG_MAX = -1.0, 7.0   # 0,1 a 10 milhões: turnos, segundos, tokens, MB
MARCO = 1_767_225_600.0        # 01/01/2026: o marco do decaimento para a frente (2^(1 ano / 30 d) ≈ 4,6·10³; cabe por séculos)

SCHEMA = """
CREATE TABLE IF NOT EXISTS nucleo_estatisticas (
  alvo text NOT NULL,
  chave text NOT NULL,
  opcao text NOT NULL DEFAULT '',
  peso double precision NOT NULL DEFAULT 0,
  soma double precision NOT NULL DEFAULT 0,
  soma2 double precision NOT NULL DEFAULT 0,
  hist jsonb NOT NULL DEFAULT '[]',
  atualizado double precision NOT NULL,
  PRIMARY KEY (alvo, chave, opcao)
);
"""


def init() -> None:
    db.script(SCHEMA)
    # O histograma antigo só tinha o peso de cada faixa (BINS números): sem a soma da faixa, o jsonb_set do observar
    # acrescentaria no fim em vez de na posição. As linhas antigas saem; turnos, tokens e duração se refazem do log, e o
    # resto (orçamento, entrada do passo, MCPs) recomeça do zero: na primeira semana o comparar() tem pouco peso ali.
    if db.one("SELECT 1 AS x FROM nucleo_estatisticas WHERE jsonb_array_length(hist) < %s LIMIT 1", 2 * BINS):
        db.q("DELETE FROM nucleo_estatisticas WHERE jsonb_array_length(hist) < %s", 2 * BINS)
        recalcular()


# ------------------------------------------------------------------ puro

def vazia(agora: float) -> dict:
    return {"peso": 0.0, "soma": 0.0, "soma2": 0.0, "hist": [0.0] * (2 * BINS), "atualizado": agora}


def _g(quando: float, meia_vida_dias: float = MEIA_VIDA_DIAS) -> float:
    """O peso do evento no decaimento para a frente (Cormode et al., 2009): 2^((quando − MARCO) / meia-vida). Somar
    eventos assim é comutativo: a ordem de chegada não importa, e a soma cabe num UPDATE atômico."""
    return 2.0 ** ((quando - MARCO) / (meia_vida_dias * 86400))


def decair(e: dict, agora: float, meia_vida_dias: float = MEIA_VIDA_DIAS) -> dict:
    """As somas como valem em `agora`: cada evento pesa 0,5^(idade / meia-vida)."""
    f = 1.0 / _g(agora, meia_vida_dias)
    hist = list(e.get("hist") or []) or [0.0] * (2 * BINS)
    return {"peso": e["peso"] * f, "soma": e["soma"] * f, "soma2": e["soma2"] * f, "hist": [h * f for h in hist],
            "atualizado": e["atualizado"]}


def faixa(valor: float) -> int:
    lg = math.log10(max(valor, 10 ** LOG_MIN))
    return min(BINS - 1, max(0, int((lg - LOG_MIN) / (LOG_MAX - LOG_MIN) * BINS)))


def somar(e: dict, valor: float, quando: float, peso: float = 1.0) -> dict:
    """Soma o evento nas somas guardadas (sem decair: o decaimento só se aplica ao ler)."""
    w = peso * _g(quando)
    e = {**e, "hist": list(e["hist"])}
    e["peso"] += w
    e["soma"] += w * valor
    e["soma2"] += w * valor * valor
    i = faixa(valor)
    e["hist"][i] += w
    e["hist"][BINS + i] += w * valor
    e["atualizado"] = max(float(e["atualizado"]), quando)
    return e


def quantil_de(e: dict, q: float) -> float | None:
    """O p_q do histograma: a média dos valores da faixa em que ele cai (a soma da faixa / o peso dela), exata quando
    os valores da faixa são iguais. Sem a soma da faixa (o histograma antigo), o ponto interpolado na escala log."""
    total = e["peso"]
    if total <= 0:
        return None
    hist = e["hist"]
    alvo, acum = q * total, 0.0
    largura = (LOG_MAX - LOG_MIN) / BINS
    for i, h in enumerate(hist[:BINS]):
        if h > 0 and acum + h >= alvo:
            if len(hist) >= 2 * BINS and hist[BINS + i] > 0:
                return hist[BINS + i] / h
            frac = (alvo - acum) / h
            return 10 ** (LOG_MIN + (i + frac) * largura)
        acum += h
    return 10 ** LOG_MAX


def media(e: dict) -> float | None:
    return e["soma"] / e["peso"] if e["peso"] > 0 else None


def reconstruir(eventos: Iterable[tuple[str, float, float]], agora: float) -> dict[str, dict]:
    """Do zero: (chave, valor, instante) → a estatística de cada chave em `agora`."""
    out: dict[str, dict] = {}
    for chave, valor, quando in eventos:
        out[chave] = somar(out.get(chave) or vazia(quando), valor, quando)
    return {k: decair(v, agora) for k, v in out.items()}


def chaves(*partes: Any) -> list[str]:
    """Da mais específica à mais geral: ("claude", "opus", "code") → ["claude|opus|code", "claude|code", "code"]."""
    p = [str(x or "") for x in partes]
    if len(p) == 3:
        return [f"{p[0]}|{p[1]}|{p[2]}", f"{p[0]}|{p[2]}", p[2]]
    return ["|".join(p[i:]) for i in range(len(p))]


# ------------------------------------------------------------------ banco

def _linha(alvo: str, chave: str, opcao: str) -> dict | None:
    r = db.one("SELECT peso, soma, soma2, hist, atualizado FROM nucleo_estatisticas WHERE alvo = %s AND chave = %s AND opcao = %s",
               alvo, chave, opcao)
    return r and {**r, "hist": list(r["hist"] or [])}


def observar(alvo: str, chs: list[str], valor: float, opcao: str = "", quando: float | None = None) -> None:
    """Soma o evento em cada chave (da específica à geral). Nunca derruba quem chama."""
    quando = time.time() if quando is None else quando
    try:
        v = float(valor)
        e = somar(vazia(quando), v, quando)
        i = faixa(v)
        w = e["peso"]
        for ch in chs:
            # Uma soma atômica: duas réplicas (ou dois passos) gravando juntas não perdem uma a outra.
            db.q("""INSERT INTO nucleo_estatisticas AS t (alvo, chave, opcao, peso, soma, soma2, hist, atualizado)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (alvo, chave, opcao) DO UPDATE SET peso = t.peso + EXCLUDED.peso,
                      soma = t.soma + EXCLUDED.soma, soma2 = t.soma2 + EXCLUDED.soma2,
                      hist = jsonb_set(jsonb_set(t.hist, ARRAY[%s::text], to_jsonb(coalesce((t.hist->>%s)::float8, 0) + %s)),
                                       ARRAY[%s::text], to_jsonb(coalesce((t.hist->>%s)::float8, 0) + %s)),
                      atualizado = greatest(t.atualizado, EXCLUDED.atualizado)""",
                 alvo, ch, opcao, w, e["soma"], e["soma2"], db.j(e["hist"]), quando, i, i, w, BINS + i, BINS + i, w * v)
    except Exception as e:  # noqa: BLE001 - o registro ajuda, nunca segura o passo
        db.log("registro", f"{alvo}: não gravado ({e})", "warn")


def quantil(alvo: str, chs: list[str], q: float, opcao: str = "") -> tuple[float, str, float] | None:
    """(valor, chave usada, peso efetivo) da célula mais específica com peso ≥ N_MIN, ou None. Com pouco peso, o quantil
    pedido vira min(q, 1 − 1/peso): com 8 observações, um "p99" é o máximo da amostra; p87,5 é o que ela sustenta, e o
    fator de quem chama cobre o resto."""
    agora = time.time()
    try:
        for ch in chs:
            r = _linha(alvo, ch, opcao)
            if not r:
                continue
            e = decair(r, agora)
            if e["peso"] >= N_MIN and (v := quantil_de(e, min(q, 1 - 1 / e["peso"]))) is not None:
                return v, ch, round(e["peso"], 1)
    except Exception as e:  # noqa: BLE001
        db.log("registro", f"{alvo}: quantil não lido ({e})", "warn")
    return None


def faixa_plano(estimados: Any) -> str:
    """A estimativa do Planner em potência de 2 (p16, p32...): o tamanho do plano como parte da chave dos turnos."""
    if not isinstance(estimados, (int, float)) or isinstance(estimados, bool) or estimados <= 0:
        return ""
    return f"p{2 ** math.ceil(math.log2(estimados))}"


def chaves_turnos(agente: Any, modelo: Any, passo: str, plano: str = "") -> list[str]:
    """As chaves dos turnos com o tamanho do plano à frente: agente|modelo|passo|pN, agente|modelo|passo, ..."""
    base = chaves(agente, modelo, passo)
    return ([f"{base[0]}|{plano}"] if plano else []) + base


def observar_execucao(step: str | None, agente: str | None, modelo: str | None, turnos: Any, tokens: Any,
                      quando: float | None = None, plano: str = "") -> None:
    """Uma execução de agente registrada (observability.registrar): os turnos e os tokens não cacheados dela. `plano`
    (faixa_plano da estimativa do Planner) põe o tamanho do plano na chave mais específica dos turnos."""
    passo = str(step or "?").split("-", 1)[0]
    chs = chaves(agente, modelo, passo)
    if isinstance(turnos, int) and not isinstance(turnos, bool) and turnos > 0:
        observar("turnos", chaves_turnos(agente, modelo, passo, plano), turnos, quando=quando)
    if isinstance(tokens, int) and not isinstance(tokens, bool) and tokens > 0:
        observar("tokens", chs, tokens, quando=quando)


def recalcular(dias: int = 180) -> int:
    """Refaz turnos e tokens do zero a partir de agent_runs, e a duração a partir de tasks (python3 -m app.registro).
    O orçamento, a entrada do passo, os MCPs e a taxonomia não se refazem daqui: recomeçam a encher."""
    rows = db.q("""SELECT ar.step, ar.agent, ar.model, ar.turns, ar.input_tokens, t.payload->>'turnos_estimados' AS estimados,
                          extract(epoch FROM coalesce(ar.ended_at, ar.created_at)) AS t
                   FROM agent_runs ar LEFT JOIN tasks t ON t.id = ar.task_id
                   WHERE ar.created_at > now() - make_interval(days => %s) ORDER BY ar.id""", dias)
    db.q("DELETE FROM nucleo_estatisticas WHERE alvo IN ('turnos', 'tokens')")
    for r in rows:
        est = r.get("estimados")
        plano = faixa_plano(int(est)) if isinstance(est, str) and est.isdigit() else ""
        observar_execucao(r["step"], r["agent"], r["model"], r["turns"], r["input_tokens"], float(r["t"]), plano)
    return len(rows) + recalcular_duracao(dias)


def recalcular_duracao(dias: int = 180) -> int:
    """Refaz a duração por passo e por grupo dos gates do zero a partir de tasks, com a mesma regra de
    estimadores.observar_passo (do claimed_at ao finished_at; nos gates, os segundos de cada grupo que rodou)."""
    rows = db.q("""SELECT j.repo, t.step, extract(epoch FROM t.finished_at - t.claimed_at) AS s,
                          extract(epoch FROM t.finished_at) AS quando, t.result->'gates'->'tests'->'grupos' AS grupos
                   FROM tasks t JOIN jobs j ON j.id = t.job_id
                   WHERE t.status = 'done' AND t.claimed_at IS NOT NULL AND t.finished_at IS NOT NULL
                     AND t.finished_at > now() - make_interval(days => %s) ORDER BY t.id""", dias)
    db.q("DELETE FROM nucleo_estatisticas WHERE alvo = 'duracao'")
    for r in rows:
        passo, quando = str(r["step"] or "?").split("-", 1)[0], float(r["quando"])
        if r["s"] is not None and float(r["s"]) > 0:
            observar("duracao", [f"{r['repo']}|{passo}", passo], float(r["s"]), quando=quando)
        for nome, g in (r["grupos"] or {}).items() if passo == "gates" and isinstance(r["grupos"], dict) else ():
            seg = g.get("segundos") if isinstance(g, dict) else None
            if isinstance(seg, (int, float)) and not isinstance(seg, bool) and seg > 0 and not g.get("reaproveitado"):
                observar("duracao", [f"{r['repo']}|gates|{nome}"], float(seg), quando=quando)
    return len(rows)


def estado(alvo: str | None = None, limite: int = 200) -> list[dict]:
    agora = time.time()
    out = []
    for r in db.q("""SELECT alvo, chave, opcao, peso, soma, soma2, hist, atualizado FROM nucleo_estatisticas
                     WHERE %s::text IS NULL OR alvo = %s ORDER BY alvo, chave LIMIT %s""", alvo, alvo, limite):
        e = decair({**r, "hist": list(r["hist"] or [])}, agora)
        out.append({"alvo": r["alvo"], "chave": r["chave"], "opcao": r["opcao"], "peso": round(e["peso"], 1),
                    "media": round(media(e), 2) if media(e) is not None else None,
                    **{f"p{int(q * 100)}": round(v, 2) if (v := quantil_de(e, q)) is not None else None for q in (0.5, 0.9, 0.95)}})
    return out


if __name__ == "__main__":
    init()
    print(f"{recalcular()} execuções")
