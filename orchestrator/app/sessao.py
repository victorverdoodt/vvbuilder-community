"""D14: o Fixer retoma a sessão anterior ou começa uma nova (revisão do núcleo, seção 4.1 e passo 6), em sombra.

Hoje quem decide é o mecanismo compactar (compactar.py): retoma enquanto o contexto da sessão couber no limite e o modelo
não mudar. Aqui o aprendiz hierárquico (aprendiz.beta_hierarquico) escolhe ao lado, da rodada RODADA_MIN em diante, e
grava o que escolheria (sessao_sombra). Nada muda no passo até o juiz subir o alvo.

    recompensa   a imediata da rodada (seção 4.3): os gates depois dela passaram, menos o que ela leu. Em [0, 1]:
                 (1 − PESO_TOKENS) · passou + PESO_TOKENS · (1 − min(1, leitura / TOKENS_REF)), com a leitura pelo
                 preço, em tokens de entrada: entrada + PRECO_PREFIXO · cache lido + PRECO_CRIACAO · cache criado, de todas
                 as execuções da rodada (as continuações contam). Contar o cache lido como entrada puniria o retomar,
                 que é ler muito cache barato
    células      a frota de todos os Fixers, a classe da falha (gates, Revisor, pedido de uma pessoa) com a faixa da rodada
                 (2, 3, 4+) e, por cima, o repositório. Cada célula começa na de cima encolhida a FROTA_MAX
    observações  as rodadas fix-N fechadas (com os gates-N depois) da janela, pelo que o passo recebeu de verdade
                 (tasks.payload: com "resume" retomou; com "compactado", começou nova). A classe vem de "classe_falha";
                 nas rodadas antigas, sem ele, toda rodada com o pacote dos gates conta como "gates", inclusive as que
                 corrigiam o Revisor ou o pedido de uma pessoa
    replay       cada rodada refeita na criação do passo, só com as rodadas cujos gates já tinham terminado: o que o
                 aprendiz escolheria (pela média, sem sorteio) contra o que aconteceu

O viés de seleção: hoje a sessão nova só acontece quando o compactar disparou ou o modelo trocou, isto é, quando a
sessão já estava grande e falhando. O aprendiz aprende "nova é pior" por seleção, não por efeito, e a sombra concorda com
o compactar quase sempre. Por isso a concordância do replay não promove este alvo: o D14 só sobe para guarda com um ε
próprio (uma fração das rodadas fix-2 em diante começa sessão nova à força, por hash do job como no juiz) e com o tamanho
do contexto da sessão na hora da decisão como contexto da célula (o confundidor que a regra de hoje usa).

Desde o mecanismo fix_delta (07/11), o Fixer que retoma recebe só as regras e o novo da rodada, e o que começa sessão
nova recebe o prompt inteiro: a leitura do braço "retomar" cai por efeito do mecanismo, não da decisão. O V do retomar
medido depois dele inclui o ganho do fix_delta; compare as rodadas de antes e de depois em separado.

    GET /api/esteira/nucleo/sessao
"""

from __future__ import annotations

import random
import time
from typing import Any

from . import aprendiz, db
from .contexto.orcamento import PRECO_PREFIXO

ACOES = ("retomar", "nova")
RODADA_MIN = 2             # o fix-1 continua a sessão do Coder; a decisão que cresce é do fix-2 em diante
TOKENS_REF = 1_000_000     # a leitura de uma rodada que zera a parte de custo (o fix-2 do 186 leu 676 K)
PESO_TOKENS = 0.3          # quanto da recompensa é o custo da leitura (o resto é os gates seguintes passarem)
PRECO_CRIACAO = 1.25      # o token gravado no cache custa 1,25 do de entrada (o lido custa PRECO_PREFIXO)
JANELA_DIAS = 60
REPLAY_MAX = 300
CACHE_S = 600.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessao_sombra (
  job_id int NOT NULL,
  key text NOT NULL,
  repo text,
  classe text,
  rodada int,
  hoje text NOT NULL,
  sombra text NOT NULL,
  p_nova double precision,
  em timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (job_id, key)
);
"""

_cache: dict[str, Any] = {"em": 0.0, "obs": None}


def init() -> None:
    db.script(SCHEMA)


# ------------------------------------------------------------------ puro

def faixa(rodada: int) -> str:
    return str(rodada) if rodada < 4 else "4+"


def recompensa(passou: bool, leitura: float) -> float:
    return (1 - PESO_TOKENS) * float(bool(passou)) + PESO_TOKENS * (1 - min(1.0, max(0.0, leitura) / TOKENS_REF))


def classe_da_falha(payload: dict) -> str:
    """A classe que o fix recebeu (grafo_gates.fix grava "classe_falha"); nas rodadas antigas, pelo pacote dos gates."""
    c = payload.get("classe_falha")
    if c:
        return str(c)
    return "gates" if payload.get("pacote_falhas") else "outra"


def _celulas(obs: list[dict], repo: str | None, classe: str, rodada: int, agora: float) -> list[dict]:
    from .condutancia import peso  # a mesma meia-vida das outras decisões do aprendiz
    geral: dict[str, list[float]] = {}
    da_classe: dict[str, list[float]] = {}
    do_repo: dict[str, list[float]] = {}
    f = faixa(rodada)
    for o in obs:
        w = peso(agora - o["em"])
        alvo = [geral]
        if o["classe"] == classe and faixa(o["rodada"]) == f:
            alvo.append(da_classe)
            if o["repo"] == repo:
                alvo.append(do_repo)
        for c in alvo:
            s = c.setdefault(o["acao"], [0.0, 0.0])
            s[0] += w * o["r"]
            s[1] += w * (1 - o["r"])
    # A célula de baixo sem a de cima: cada observação conta uma vez só, na mais específica.
    def menos(a: dict, b: dict) -> dict:
        return {k: (v[0] - b.get(k, [0.0, 0.0])[0], v[1] - b.get(k, [0.0, 0.0])[1]) for k, v in a.items()}
    return [menos(geral, da_classe), menos(da_classe, do_repo), {k: tuple(v) for k, v in do_repo.items()}]


def posterior(obs: list[dict], repo: str | None, classe: str, rodada: int, agora: float) -> dict[str, tuple[float, float]]:
    return aprendiz.beta_hierarquico(_celulas(obs, repo, classe, rodada, agora), list(ACOES), {})


def escolheria(post: dict[str, tuple[float, float]], hoje: str) -> str:
    """Pela média; empate fica com o de hoje."""
    m = aprendiz.media(post)
    return max(ACOES, key=lambda a: (round(m[a], 9), a == hoje))


# ------------------------------------------------------------------ observações

def observacoes(dias: int = JANELA_DIAS) -> list[dict]:
    rows = db.q("""
        SELECT t.job_id, t.key, j.repo, t.payload, extract(epoch FROM t.created_at) AS decidido_em,
               split_part(t.key, '-', 2)::int AS rodada,
               (SELECT sum(coalesce(r.input_tokens, 0) + %s * coalesce(r.cache_read_tokens, 0)
                           + %s * coalesce(r.cache_creation_tokens, 0))
                FROM agent_runs r WHERE r.job_id = t.job_id AND (r.step = t.key OR r.step LIKE t.key || '-%%'))::float AS leitura,
               g.ok, extract(epoch FROM g.finished_at) AS em
        FROM tasks t JOIN jobs j ON j.id = t.job_id
        JOIN LATERAL (SELECT (g.result->>'ok')::boolean AS ok, g.finished_at FROM tasks g
                      WHERE g.job_id = t.job_id AND g.step = 'gates' AND g.status = 'done' AND g.finished_at IS NOT NULL
                        AND (g.key = 'gates-' || split_part(t.key, '-', 2) OR g.key LIKE 'gates-' || split_part(t.key, '-', 2) || '-%%')
                      ORDER BY g.id DESC LIMIT 1) g ON true
        WHERE t.step = 'fix' AND t.key ~ '^fix-[0-9]+$' AND t.status = 'done'
          AND split_part(t.key, '-', 2)::int >= %s AND t.created_at > now() - make_interval(days => %s)""",
                PRECO_PREFIXO, PRECO_CRIACAO, RODADA_MIN, dias)
    out = []
    for r in rows:
        p = r["payload"] or {}
        if p.get("resume"):
            acao = "retomar"
        elif p.get("compactado"):
            acao = "nova"
        else:
            continue  # sem sessão anterior não houve decisão
        out.append({"job": r["job_id"], "key": r["key"], "repo": r["repo"], "classe": classe_da_falha(p),
                    "rodada": int(r["rodada"]), "acao": acao, "leitura": float(r["leitura"] or 0),
                    "passou": bool(r["ok"]), "r": recompensa(bool(r["ok"]), float(r["leitura"] or 0)),
                    "decidido_em": float(r["decidido_em"]), "em": float(r["em"])})
    return out


def _obs_cache() -> list[dict]:
    if _cache["obs"] is None or time.time() - _cache["em"] > CACHE_S:
        _cache["obs"], _cache["em"] = observacoes(), time.time()
    return _cache["obs"]


# ------------------------------------------------------------------ a sombra no despacho

def sombra(job: dict, key: str, extra: dict) -> None:
    """Grava o que o aprendiz escolheria para o fix que vai sair. Nunca segura o passo."""
    try:
        if not key.startswith("fix-") or not key[4:].isdigit():
            return
        rodada = int(key[4:])
        if rodada < RODADA_MIN or not (extra.get("resume") or extra.get("compactado")):
            return
        hoje = "retomar" if extra.get("resume") else "nova"
        classe = classe_da_falha(extra)
        post = posterior(_obs_cache(), job.get("repo"), classe, rodada, time.time())
        escolha, p = aprendiz.thompson(post, random.Random(f"sessao|{job['id']}|{key}"))
        db.q("""INSERT INTO sessao_sombra (job_id, key, repo, classe, rodada, hoje, sombra, p_nova)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (job_id, key) DO NOTHING""",
             job["id"], key, job.get("repo"), classe, rodada, hoje, escolha, round(p.get("nova", 0.0), 4))
    except Exception as e:  # noqa: BLE001
        db.log("sessao", f"job #{job.get('id')}: {key}: sombra não gravada ({e})", "warn")


# ------------------------------------------------------------------ replay e estado

def replay(obs: list[dict], maximo: int = REPLAY_MAX) -> dict[str, Any]:
    decisoes = sorted(obs, key=lambda o: o["decidido_em"])[-maximo:]
    iguais, divergencias = 0, []
    for d in decisoes:
        t = d["decidido_em"]
        antes = [o for o in obs if o["em"] < t and o["job"] != d["job"]]
        e = escolheria(posterior(antes, d["repo"], d["classe"], d["rodada"], t), d["acao"])
        if e == d["acao"]:
            iguais += 1
        elif len(divergencias) < 20:
            divergencias.append({"job": d["job"], "key": d["key"], "repo": d["repo"], "classe": d["classe"],
                                 "hoje": d["acao"], "escolheria": e})
    por_acao = {a: [o for o in obs if o["acao"] == a] for a in ACOES}
    return {"decisoes": len(decisoes), "iguais": iguais,
            "concordancia": round(iguais / len(decisoes), 4) if decisoes else None,
            "divergencias": divergencias,
            "por_acao": {a: {"rodadas": len(xs),
                             "recompensa": round(sum(o["r"] for o in xs) / len(xs), 4) if xs else None,
                             "gates_passaram": round(sum(o["passou"] for o in xs) / len(xs), 4) if xs else None,
                             "leitura_media": round(sum(o["leitura"] for o in xs) / len(xs)) if xs else None}
                         for a, xs in por_acao.items()}}


def estado(dias: int = JANELA_DIAS) -> dict[str, Any]:
    t0 = time.time()
    out = replay(observacoes(dias))
    s = db.one("""SELECT count(*) AS n, count(*) FILTER (WHERE hoje = sombra) AS iguais,
                         count(*) FILTER (WHERE sombra = 'nova') AS nova FROM sessao_sombra
                  WHERE em > now() - make_interval(days => %s)""", dias) or {}
    return {**out, "sombra": {"decisoes": int(s.get("n") or 0), "iguais": int(s.get("iguais") or 0),
                              "nova": int(s.get("nova") or 0)},
            "segundos": round(time.time() - t0, 2)}
