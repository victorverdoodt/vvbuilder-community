"""O juiz único (revisão de arquitetura do núcleo, seção 3.4 e passo 5): um teste sequencial bayesiano no lugar dos
limiares fixos de cada guarda, e a comparação contemporânea pelo ε.

    sem_alvo(job, alvo, degrau)   o job está na fração ε que roda sem o alvo: por hash do job e do alvo, determinístico
                                  (EXPLORA em guarda, EXPLORA_APLICADO em aplicado, os do aprendiz)
    julgar(com, sem, agora)       "aplicar", "voltar" ou None. Cada lado é uma Beta sobre o resultado do job em [0, 1]
                                  (condutancia.resultado). Sobe quando P(com ≥ sem − DELTA) ≥ P_SOBE e desce quando
                                  P(com < sem − DELTA) ≥ P_DESCE, com N_MIN jobs de cada lado: um efeito grande fecha
                                  com poucos jobs, um pequeno espera. Com `agora` (os jobs da mesma época que rodaram
                                  sem o alvo, o ε), o "antes" vira só o prior do lado sem, encolhido a PESO_PRIOR jobs.

O veredito é lexicográfico, como a moeda (entrega.chave): a entrega primeiro, o resto só desempata. Antes do teste no
resultado, o juiz faz o mesmo teste na entrega binária (resultado > 0: o job entregou, com ou sem consertos):

    voltar    P(entrega com < entrega sem − DELTA) ≥ P_DESCE: o alvo perde entregas, por mais barato que seja
    aplicar   P(entrega com > entrega sem + DELTA) ≥ P_SOBE: o alvo ganha entregas, por mais caro que seja
    senão     a entrega empata (ou ainda não se sabe) e decide o teste no resultado, que carrega o custo dos consertos;
              o resultado só aplica se a entrega com o alvo não for mais provavelmente pior que melhor
              (P(menos entregas) < ENTREGA_DUVIDA)

O juiz vê a entrega e o sinal da errada: condutancia.resultado dá 1 ou 0,5 ao job entregue e 0 ao que a produção marcou
como entrega errada (errada.py: o revert do PR, a issue reaberta, o gerente). A errada que ninguém marcou ainda conta
como entregue.

Isso vale para todo alvo, inclusive a ferramenta da forja (forja:<forma>:<assinatura>): a economia que a forja estima
só ordena as propostas; a ferramenta que custa uma entrega volta, economize o que economizar.

Em sombra: as guardas de hoje (nucleo.julgar_guarda nos mecanismos, na esteira, nas decisões e no trem de merge)
continuam decidindo; cada volta grava, por alvo, o que elas decidiram e o que o juiz decidiria (juiz_sombra).
GET /api/esteira/nucleo/juiz separa as contradições (um aplicar, o outro voltar) dos atrasos (a guarda decidiu e o juiz
ainda espera jobs). O juiz passa a decidir com zero contradições em TIQUES_LIMPOS voltas seguidas de cada alvo.
"""

from __future__ import annotations

import hashlib
import math
import random
from typing import Any, Callable

from . import db
from .aprendiz import EXPLORA, EXPLORA_APLICADO

DELTA = 0.05      # a tolerância de ruído no acerto (a TOL_ACERTO de hoje)
P_SOBE = 0.95
P_DESCE = 0.90
N_MIN = 8         # jobs de cada lado antes de qualquer veredito
SORTEIOS = 4000   # os pares sorteados de P(com ≥ sem − DELTA): erro padrão de menos de 0,01
TIQUES_LIMPOS = 30  # voltas seguidas sem contradição em cada alvo para o juiz passar a decidir (30 × 10 min = 5 h)
ENTREGA_DUVIDA = 0.5  # no desempate, o resultado não aplica se a entrega com o alvo for mais provavelmente pior
PESO_PRIOR = 4.0  # quantos jobs o "antes" vale como prior do lado sem, quando há o lado sem contemporâneo

SCHEMA = """
CREATE TABLE IF NOT EXISTS juiz_sombra (
  alvo text PRIMARY KEY,
  hoje text,
  juiz text,
  p_ok double precision,
  n_com int NOT NULL DEFAULT 0,
  n_sem int NOT NULL DEFAULT 0,
  contemporaneo boolean NOT NULL DEFAULT false,
  motivo text,
  tiques int NOT NULL DEFAULT 0,
  contradicoes int NOT NULL DEFAULT 0,
  tiques_sem_contradicao int NOT NULL DEFAULT 0,
  em timestamptz NOT NULL DEFAULT now()
);
"""


def init() -> None:
    db.script(SCHEMA)


# ------------------------------------------------------------------ puro

def sem_alvo(job_id: Any, alvo: str, degrau: str) -> bool:
    """O job roda sem o alvo (o ε da comparação contemporânea)? Determinístico por job e alvo."""
    eps = EXPLORA if degrau == "guarda" else EXPLORA_APLICADO if degrau == "aplicado" else 0.0
    if job_id is None or eps <= 0:
        return False
    h = int(hashlib.sha256(f"juiz|{alvo}|{job_id}".encode()).hexdigest()[:12], 16)
    return h / 16 ** 12 < eps


# A métrica é o acerto do job em [0, 1], que casa com a Beta. Quando ela virar o V do job (ilimitado, pode ser
# negativo), não ponha o V na Beta com um clip: troque _beta por uma normal com a variância estimada de cada lado e
# mantenha o mesmo teste (P(com ≥ sem − DELTA) por sorteio). A interface de julgar não muda.
#
# Os priors são assimétricos de propósito: o lado com começa em Beta(1, 1) e o lado sem contemporâneo leva o "antes"
# com PESO_PRIOR jobs (com N_MIN = 8, um terço do lado). Isso dificulta subir, que é o lado conservador.
def _beta(xs: list[float], a0: float = 1.0, b0: float = 1.0) -> tuple[float, float]:
    s = sum(min(1.0, max(0.0, x)) for x in xs)
    return a0 + s, b0 + len(xs) - s


def _media(a: float, b: float) -> float:
    return a / (a + b)


def p_nao_pior(com: tuple[float, float], sem: tuple[float, float], delta: float = DELTA) -> float:
    """P(com ≥ sem − delta) para duas Betas, por SORTEIOS pares com a semente fixa (a normal da diferença erra muito
    perto de 1, onde o acerto da esteira mora). Determinístico: o mesmo dado dá o mesmo veredito. Roda no tique do
    líder (milissegundos por alvo); se sair para uma rota, cacheie por (com, sem), que a semente já permite."""
    rng = random.Random(f"{com}|{sem}|{delta}")
    ok = sum(rng.betavariate(*com) >= rng.betavariate(*sem) - delta for _ in range(SORTEIOS))
    return ok / SORTEIOS


def p_nao_pior_normal(com: list[float], sem: list[float], delta: float = DELTA) -> float:
    """P(com ≥ sem − delta) para uma métrica sem teto (o V do job): a diferença das médias como normal, com a variância
    agrupada dos dois lados. Exata e determinística, sem sorteio. Lados com menos de 2 jobs: 0,5 (sem informação)."""
    nc, ns = len(com), len(sem)
    if nc < 2 or ns < 2:
        return 0.5
    mc, ms = sum(com) / nc, sum(sem) / ns
    ss = sum((x - mc) ** 2 for x in com) + sum((x - ms) ** 2 for x in sem)
    se = math.sqrt(ss / (nc + ns - 2) * (1 / nc + 1 / ns))
    z = mc - ms + delta
    if se <= 0:
        return 1.0 if z >= 0 else 0.0
    return 0.5 * (1 + math.erf(z / se / math.sqrt(2)))


def entregas(xs: list[float]) -> list[float]:
    """O resultado do job reduzido à entrega: 1 se entregou (com ou sem consertos), 0 se não."""
    return [1.0 if x > 0 else 0.0 for x in xs]


def _lado_sem(sem: list[float], agora: list[float] | None) -> tuple[tuple[float, float], int, bool]:
    """A Beta do lado sem: o ε contemporâneo com o "antes" como prior, ou o "antes" sozinho."""
    if agora is not None and len(agora) >= N_MIN:
        ms = sum(sem) / len(sem) if sem else 0.5
        return _beta(agora, 1 + PESO_PRIOR * ms, 1 + PESO_PRIOR * (1 - ms)), len(agora), True
    return _beta(sem), len(sem), False


def julgar(com: list[float], sem: list[float], agora: list[float] | None = None) -> tuple[str | None, str, dict]:
    """O veredito, o motivo e os números. `agora`: o lado sem contemporâneo (o ε); sem ele, `sem` é o lado sem.
    A entrega decide primeiro; o resultado só desempata (veja o topo do módulo)."""
    b_sem, n_sem, contemporaneo = _lado_sem(sem, agora)
    ev = {"n_com": len(com), "n_sem": n_sem, "contemporaneo": contemporaneo}
    if len(com) < N_MIN or n_sem < N_MIN:
        return None, f"{len(com)} jobs com o alvo e {n_sem} sem: menos de {N_MIN} de um lado", {**ev, "p_ok": None}
    e_com, (e_sem, _, _) = _beta(entregas(com)), _lado_sem(entregas(sem), None if agora is None else entregas(agora))
    pe_pior, pe_melhor = 1 - p_nao_pior(e_com, e_sem), 1 - p_nao_pior(e_sem, e_com)
    ev.update(p_entrega_pior=round(pe_pior, 4), p_entrega_melhor=round(pe_melhor, 4))
    entrega = f"entrega {_media(*e_com):.0%} com o alvo em {len(com)} jobs contra {_media(*e_sem):.0%} sem em {n_sem}"
    if pe_pior >= P_DESCE:
        return "voltar", f"{entrega}: P(menos entregas além de {DELTA:.0%}) = {pe_pior:.2f}", {**ev, "p_ok": round(1 - pe_pior, 4)}
    if pe_melhor >= P_SOBE:
        return "aplicar", f"{entrega}: P(mais entregas além de {DELTA:.0%}) = {pe_melhor:.2f}", {**ev, "p_ok": round(1 - pe_pior, 4)}
    p = p_nao_pior(_beta(com), b_sem)
    ev["p_ok"] = round(p, 4)
    mc, ms = _media(*_beta(com)), _media(*b_sem)
    texto = f"acerto {mc:.0%} com o alvo em {len(com)} jobs contra {ms:.0%} sem em {n_sem}"
    if 1 - p >= P_DESCE:
        return "voltar", f"{texto}: P(pior além de {DELTA:.0%}) = {1 - p:.2f}", ev
    if p >= P_SOBE and pe_pior >= ENTREGA_DUVIDA:
        return None, f"{texto}: P(não pior) = {p:.2f}, mas P(menos entregas) = {pe_pior:.2f}: o resultado não sobe sozinho", ev
    if p >= P_SOBE:
        return "aplicar", f"{texto}: P(não pior) = {p:.2f}", ev
    return None, f"{texto}: P(não pior) = {p:.2f}, ainda sem veredito", ev


# ------------------------------------------------------------------ a sombra das guardas de hoje

def registrar(alvo: str, hoje: str | None, com: list[float], sem: list[float], agora: list[float] | None = None) -> None:
    """Grava o veredito de hoje ao lado do do juiz. Nunca derruba a guarda."""
    try:
        acao, motivo, ev = julgar(com, sem, agora)
        c = int(contradiz(hoje, acao))
        limpo = int(not c and bool(acao))  # só conta como volta limpa a em que o juiz julgou (o atraso não prova nada)
        db.q("""INSERT INTO juiz_sombra AS t (alvo, hoje, juiz, p_ok, n_com, n_sem, contemporaneo, motivo, tiques,
                                              contradicoes, tiques_sem_contradicao, em)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 1, %s, %s, now())
                ON CONFLICT (alvo) DO UPDATE SET hoje = EXCLUDED.hoje, juiz = EXCLUDED.juiz, p_ok = EXCLUDED.p_ok,
                  n_com = EXCLUDED.n_com, n_sem = EXCLUDED.n_sem, contemporaneo = EXCLUDED.contemporaneo,
                  motivo = EXCLUDED.motivo, tiques = t.tiques + 1, contradicoes = t.contradicoes + EXCLUDED.contradicoes,
                  tiques_sem_contradicao = CASE WHEN EXCLUDED.contradicoes > 0 THEN 0
                                                ELSE t.tiques_sem_contradicao + EXCLUDED.tiques_sem_contradicao END,
                  em = now()""",
             alvo, hoje or "", acao or "", ev["p_ok"], ev["n_com"], ev["n_sem"], ev["contemporaneo"], motivo, c, limpo)
    except Exception as e:  # noqa: BLE001
        db.log("juiz", f"{alvo}: sombra não gravada ({e})", "warn")


def sombreado(guarda: Callable[[list[float], list[float]], tuple[str | None, str]]) -> Callable:
    """A guarda de hoje com o juiz em sombra ao lado: decide igual a ela e grava os dois quando sabe o alvo."""
    def julgar_guarda(com: list[float], sem: list[float], alvo: str | None = None, agora: list[float] | None = None,
                      com_juiz: list[float] | None = None) -> tuple[str | None, str]:
        acao, motivo = guarda(com, sem)
        if alvo:
            registrar(alvo, acao, com if com_juiz is None else com_juiz, sem, agora)
        return acao, motivo
    return julgar_guarda


def contradiz(hoje: str | None, juiz: str | None) -> bool:
    """A guarda e o juiz decidiram coisas opostas (um aplicar, o outro voltar). Um decidir e o outro ainda esperar é
    atraso, não erro: o juiz pede mais jobs que a guarda quando o efeito é pequeno."""
    return {hoje or "", juiz or ""} == {"aplicar", "voltar"}


def estado() -> dict:
    """Por alvo, os dois vereditos, e o critério para o juiz passar a decidir: TIQUES_LIMPOS voltas seguidas de cada alvo
    em que o juiz julgou sem contradizer a guarda (o atraso não conta contra nem a favor)."""
    rows = db.q("""SELECT alvo, hoje, juiz, p_ok, n_com, n_sem, contemporaneo, motivo, tiques, contradicoes,
                          tiques_sem_contradicao, em FROM juiz_sombra ORDER BY alvo""")
    for r in rows:
        h, j = r["hoje"] or "", r["juiz"] or ""
        r["situacao"] = "igual" if h == j else "contradicao" if contradiz(h, j) else "atraso"
    return {"alvos": rows, "contradicoes": sum(r["contradicoes"] for r in rows),
            "atrasos": sum(1 for r in rows if r["situacao"] == "atraso"),
            "contemporaneos": sum(1 for r in rows if r["contemporaneo"]),
            "pronto": bool(rows) and all(r["tiques_sem_contradicao"] >= TIQUES_LIMPOS for r in rows)}
