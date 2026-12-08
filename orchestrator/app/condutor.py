"""O condutor da esteira: fecha o ciclo dos gargalos. Desligado por padrão (VVBUILDER_CONDUTOR=0).

O mapa de gargalos (gargalos.py) diz onde o trabalho se acumula em cada repositório; os reguladores sabem mexer cada um
num recurso (vagas e máquinas na operação, CPUs do sandbox no worker, regras e roteador pelo autoajuste). O condutor
liga os dois, como a teoria das restrições manda: um gargalo por vez, uma ação por vez, e medir se aliviou.

A cada hora, para cada repositório com trabalho na janela:

    perfil      o retrato aprendido do repositório: o gargalo, o serviço e a fila de cada passo, o retrabalho, a
                qualidade, o custo por entrega e o tempo. É o que diz que o DW3 é "gates pesados com a máquina cheia"
                sem ninguém escrever isso à mão
    avaliação   a decisão aberta que já tem AVALIAR_H horas: mede de novo o mesmo passo e compara com o antes. O efeito é
                a melhora relativa da métrica do gargalo (a fila p90, o serviço p50 ou o retrabalho), menos a queda da
                qualidade do repositório, que conta em dobro. Sem passos suficientes depois, espera até 3 × AVALIAR_H
    decisão     sem decisão aberta: entre os reguladores que o mapa recomenda para o gargalo de agora, o de maior
                condutância naquele repositório e passo; com probabilidade PISO, o menos tentado (exploração)
    ação        no modo aplicar, o regulador que o orquestrador alcança age: autoajuste e roteador chamam o Proponente
                (autoajuste_proponente.py) com validar, se VVBUILDER_CONDUTOR_AGENTE e VVBUILDER_CONDUTOR_TETO_USD estão
                definidos e o autoajuste não está desligado. Vagas, máquinas e CPUs são do worker e da operação: ficam
                como recomendação, e o efeito também é medido (alguém pode ter seguido)

A condutância é a do Physarum, como no roteador (condutancia.py): cada decisão avaliada vira sucesso s = 0,5 + efeito
(entre 0 e 1) com peso 0,5 ** (idade / MEIA_VIDA_DIAS), e o regulador tem Beta(1 + Σ w·s, 1 + Σ w·(1 − s)). O caminho
que alivia engrossa; o que não alivia afina; nenhum some.

Modos (VVBUILDER_CONDUTOR): 0 (padrão, nada roda), observar (perfil, decisões e avaliações, sem agir), aplicar (age).
GET /api/esteira/condutor mostra o modo, os perfis, as decisões e a condutância por repositório, passo e regulador.
"""

from __future__ import annotations

import os
import random
import time
from typing import Any, Callable

from fastapi import APIRouter

from . import db, gargalos

router = APIRouter()

MODOS = ("0", "observar", "aplicar")
TICK_S = 3600.0
JANELA_S = 7 * 86400
AVALIAR_H = 24.0
PASSOS_MIN = 3
MEIA_VIDA_DIAS = 30
PISO = 0.10
PESO_QUALIDADE = 2.0
# Os reguladores que o orquestrador alcança; os outros são recomendação.
AGEM = ("autoajuste", "roteador")

SCHEMA = """
CREATE TABLE IF NOT EXISTS condutor_perfis (
  repo text PRIMARY KEY,
  perfil jsonb NOT NULL,
  atualizado timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS condutor_decisoes (
  id serial PRIMARY KEY,
  repo text NOT NULL,
  passo text,
  tipo text NOT NULL,
  regulador text NOT NULL,
  modo text NOT NULL,
  antes jsonb NOT NULL,
  acao jsonb,
  status text NOT NULL DEFAULT 'aberta',
  depois jsonb,
  efeito double precision,
  criada timestamptz NOT NULL DEFAULT now(),
  avaliada timestamptz
);
CREATE INDEX IF NOT EXISTS condutor_decisoes_repo ON condutor_decisoes (repo, id);
"""


def modo() -> str:
    m = (os.environ.get("VVBUILDER_CONDUTOR") or "0").strip().lower()
    return m if m in MODOS else "0"


def init() -> None:
    db.script(SCHEMA)
    from . import replicas

    replicas.leader_loop("condutor", tick, TICK_S)


# ------------------------------------------------------------------ puro

def perfil(medida: dict) -> dict:
    """O retrato do repositório a partir de uma medida (gargalos.medir)."""
    repo = (medida.get("repos") or [{}])[0]
    return {"gargalo": medida["gargalo"], "carga_maquinas": medida.get("carga_maquinas"),
            "passos": {p["passo"]: {k: p[k] for k in ("passos", "fila_p90_s", "servico_p50_s", "ocupacao", "retrabalho")} for p in medida["passos"]},
            **{k: repo.get(k) for k in ("qualidade", "custo_por_entrega", "lead_p50_s")}}


def metrica(regulador: str, tipo: str) -> str:
    """O que mostra se a ação aliviou: o retrabalho para o autoajuste, o serviço para as CPUs, a fila para o resto."""
    if regulador == "autoajuste":
        return "retrabalho"
    if regulador == "cpus" or tipo == "servico":
        return "servico_p50_s"
    return "fila_p90_s"


def efeito(antes: dict, depois: dict, passo: str, chave: str) -> float | None:
    """Melhora relativa da métrica do passo (positivo é melhor), menos a queda da qualidade em dobro. None sem dado."""
    a = ((antes.get("passos") or {}).get(passo) or {}).get(chave)
    d = ((depois.get("passos") or {}).get(passo) or {}).get(chave)
    if a is None or d is None:
        return None
    melhora = (a - d) / a if a else (0.0 if not d else -1.0)
    qa, qd = antes.get("qualidade"), depois.get("qualidade")
    queda = max(0.0, qa - qd) if qa is not None and qd is not None else 0.0
    return round(max(-1.0, min(1.0, melhora - PESO_QUALIDADE * queda)), 3)


def condutancia(decisoes: list[dict], agora: float) -> dict[tuple[str, str, str], dict]:
    """(repo, passo, regulador) → {alfa, beta, media, n} das decisões avaliadas, com decaimento."""
    out: dict[tuple[str, str, str], dict] = {}
    for d in decisoes:
        if d.get("efeito") is None:
            continue
        w = 0.5 ** (max(agora - d["em"], 0) / 86400 / MEIA_VIDA_DIAS)
        s = max(0.0, min(1.0, 0.5 + d["efeito"]))
        c = out.setdefault((d["repo"], d.get("passo") or "-", d["regulador"]), {"alfa": 1.0, "beta": 1.0, "n": 0})
        c["alfa"] += w * s
        c["beta"] += w * (1 - s)
        c["n"] += 1
    for c in out.values():
        c["media"] = round(c["alfa"] / (c["alfa"] + c["beta"]), 3)
        c["alfa"], c["beta"] = round(c["alfa"], 3), round(c["beta"], 3)
    return out


def escolher(repo: str, passo: str, candidatos: list[str], cond: dict, sorte: Callable[[], float] = random.random) -> tuple[str, str]:
    """(regulador, motivo): o de maior condutância; com probabilidade PISO, o menos tentado."""
    def c(r: str) -> dict:
        return cond.get((repo, passo, r)) or {"media": 0.5, "n": 0}
    if len(candidatos) > 1 and sorte() < PISO:
        r = min(candidatos, key=lambda x: (c(x)["n"], candidatos.index(x)))
        return r, f"exploração: {r} é o menos tentado neste gargalo"
    r = max(candidatos, key=lambda x: (c(x)["media"], -candidatos.index(x)))
    return r, f"condutância {c(r)['media']} em {c(r)['n']} decisão(ões)" if c(r)["n"] else "primeira vez neste gargalo"


# ------------------------------------------------------------------ ciclo

def _repos_ativos() -> list[str]:
    return [r["repo"] for r in db.q("""SELECT DISTINCT j.repo FROM jobs j JOIN tasks t ON t.job_id = j.id
                                       WHERE t.created_at > now() - make_interval(secs => %s) AND j.agent <> 'deploy'
                                       AND coalesce(j.ticket->>'kind', '') <> ALL(%s)""", float(JANELA_S), [*gargalos.FORA, "log_analysis"])]


def _decisoes() -> list[dict]:
    return db.q("SELECT repo, passo, regulador, efeito, extract(epoch FROM avaliada)::float AS em FROM condutor_decisoes WHERE efeito IS NOT NULL")


def tick() -> None:
    if modo() == "0":
        return
    for repo in _repos_ativos():
        try:
            conduzir(repo)
        except Exception as e:  # um repositório não segura os outros
            db.log("condutor", f"{repo}: {e}", "error")


def conduzir(repo: str, sorte: Callable[[], float] = random.random) -> None:
    medida = gargalos.medir(JANELA_S, repo)
    p = perfil(medida)
    db.q("""INSERT INTO condutor_perfis (repo, perfil) VALUES (%s, %s)
            ON CONFLICT (repo) DO UPDATE SET perfil = EXCLUDED.perfil, atualizado = now()""", repo, db.j(p))
    aberta = db.one("""SELECT id, repo, passo, tipo, regulador, antes, extract(epoch FROM now() - criada)::float AS idade_s
                       FROM condutor_decisoes WHERE repo = %s AND status IN ('aberta', 'agiu', 'recomendada') ORDER BY id DESC LIMIT 1""", repo)
    if aberta is not None:
        avaliar(aberta)
        return
    g = medida["gargalo"]
    candidatos = list(dict.fromkeys(r["regulador"] for r in medida["recomendacoes"]))
    if not g.get("passo") or not candidatos:
        return
    regulador, motivo = escolher(repo, g["passo"], candidatos, condutancia(_decisoes(), time.time()), sorte)
    texto = next(r["texto"] for r in medida["recomendacoes"] if r["regulador"] == regulador)
    acao = {"motivo": motivo, "recomendacao": texto}
    status = "recomendada"
    if modo() == "aplicar" and regulador in AGEM:
        acao.update(agir(regulador))
        status = "agiu" if acao.get("job") else "recomendada"
    db.q("""INSERT INTO condutor_decisoes (repo, passo, tipo, regulador, modo, antes, acao, status) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
         repo, g["passo"], g["tipo"], regulador, modo(), db.j(p), db.j(acao), status)
    db.log("condutor", f"{repo}: gargalo {g['tipo']} em {g['passo']}; {regulador} ({motivo}); {status}")


def avaliar(d: dict) -> None:
    if d["idade_s"] < AVALIAR_H * 3600:
        return
    depois = perfil(gargalos.medir(d["idade_s"], d["repo"]))
    n = ((depois.get("passos") or {}).get(d["passo"]) or {}).get("passos") or 0
    if n < PASSOS_MIN and d["idade_s"] < 3 * AVALIAR_H * 3600:
        return
    e = efeito(d["antes"], depois, d["passo"], metrica(d["regulador"], d["tipo"])) if n >= PASSOS_MIN else None
    db.q("UPDATE condutor_decisoes SET status = %s, depois = %s, efeito = %s, avaliada = now() WHERE id = %s",
         "avaliada" if e is not None else "sem_dado", db.j(depois), e, d["id"])


def agir(regulador: str) -> dict:
    """O Proponente do autoajuste com validar; o agente "auto" leva as sugestões da condutância do roteador."""
    from fastapi import HTTPException

    from . import autoajuste, autoajuste_proponente as prop

    agente = (os.environ.get("VVBUILDER_CONDUTOR_AGENTE") or "").strip()
    teto = (os.environ.get("VVBUILDER_CONDUTOR_TETO_USD") or "").strip()
    if not agente or not teto:
        return {"nao_agiu": "sem VVBUILDER_CONDUTOR_AGENTE e VVBUILDER_CONDUTOR_TETO_USD"}
    if regulador == "roteador" and not agente.startswith("auto"):
        return {"nao_agiu": "o roteador só se testa com o agente auto"}
    if autoajuste.modo() == "0":
        return {"nao_agiu": "o autoajuste está desligado"}
    if db.one("SELECT 1 FROM autoajuste_ciclos WHERE status = 'running'"):
        return {"nao_agiu": "já há um ciclo do autoajuste em validação"}
    cli, _, modelo = agente.partition(":")
    try:
        r = prop.propor(prop.ProporInput(agente={"agent": cli, "model": modelo or None}, validar=True, teto_usd=float(teto)))
    except (HTTPException, ValueError) as e:
        return {"nao_agiu": str(getattr(e, "detail", e))}
    return {"job": r["job"]}


# ------------------------------------------------------------------ rota

@router.get("/api/esteira/condutor")
def get_condutor(repo: str | None = None) -> dict[str, Any]:
    perfis = db.q("SELECT repo, perfil, atualizado FROM condutor_perfis WHERE (%s::text IS NULL OR repo = %s) ORDER BY repo", repo, repo)
    decisoes = db.q("""SELECT id, repo, passo, tipo, regulador, modo, acao, status, efeito, criada, avaliada FROM condutor_decisoes
                       WHERE (%s::text IS NULL OR repo = %s) ORDER BY id DESC LIMIT 50""", repo, repo)
    cond = condutancia(_decisoes(), time.time())
    return {"modo": modo(), "avaliar_h": AVALIAR_H, "perfis": perfis, "decisoes": decisoes,
            "condutancia": [{"repo": k[0], "passo": k[1], "regulador": k[2], **v} for k, v in sorted(cond.items()) if repo in (None, k[0])]}
