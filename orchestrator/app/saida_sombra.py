"""A saída da sombra por projeto dos pontos da fase 2 (recursos, falhar_cedo, fila e vagas): o critério da seção 8 do
plano da esteira que decide sozinha, medido nas decisões fechadas de cada projeto.

    recursos      30 rodadas do projeto com a curva; mediana do erro da curva ≤ 30 %; viés (a média do erro com sinal,
                  previsto − real sobre real) entre −0,10 e 0,10; cobertura do p90 entre 0,85 e 0,95 e o valor no
                  replay da sombra ≥ ao da regra. O p90 é walk-forward: cada rodada usa o quantil 90 da razão real ÷
                  previsto das rodadas anteriores do projeto (no mínimo MIN_HIST delas), como faria na hora. O valor, por
                  enquanto, é o tempo: a soma do tempo previsto com os núcleos da sombra contra a soma do previsto com
                  os da regra. O que o núcleo a mais tira da fila entra quando a fila tiver o resultado medido.
                  Erro mediano acima de REBAIXA (45 %) derruba o ponto de volta para a sombra.
    falhar_cedo   30 notas fechadas do projeto; cortar acerta (recompensa 1, ou 0,5 se a rodada falhou por outro gate)
                  com o limite inferior de Wilson acima de 0,5, e o valor de cortar (os segundos poupados quando acerta,
                  menos uma rodada inteira quando erra) maior que o de esperar (zero)
    fila, vagas   gravam a escolha, mas ainda não medem o resultado (o tempo até a entrega, a espera pela vaga contra o
                  tempo do grupo): ficam em sombra, com o motivo dito

Este módulo só diz se o projeto cumpre o critério. Quem sobe é o núcleo (nucleo_decisoes.tick_projetos), e a primeira
subida de cada ponto espera o Victor (o pedido "aprovar" no cartão): é o que o plano chama de cartão com os números.

    GET /api/esteira/sombra/saida?projeto=     o critério de cada ponto em cada projeto, com os números
"""

from __future__ import annotations

import math
import statistics
from typing import Any

from fastapi import APIRouter

from . import db

router = APIRouter()

PONTOS = ("recursos", "falhar_cedo", "fila", "vagas")
RODADAS = 30
ERRO_MAX = 0.30
REBAIXA = 0.45
VIES_MAX = 0.10
COBERTURA = (0.85, 0.95)
MIN_HIST = 10
DIAS = 60


# ------------------------------------------------------------------ puro

def _quantil(xs: list[float], q: float) -> float:
    s = sorted(xs)
    if not s:
        return math.nan
    i = q * (len(s) - 1)
    lo, hi = math.floor(i), math.ceil(i)
    return s[lo] + (s[hi] - s[lo]) * (i - lo)


def wilson_inferior(acertos: float, n: int, z: float = 1.96) -> float:
    if n <= 0:
        return 0.0
    p = acertos / n
    centro = p + z * z / (2 * n)
    margem = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (centro - margem) / (1 + z * z / n)


def criterio_recursos(linhas: list[dict]) -> dict[str, Any]:
    """linhas: as decisões "recursos" fechadas com curva, em ordem de criação, com real_s, previsto_s e
    previsto_sugerido_s (o resultado gravado por curvas.registrar_sombra)."""
    pts = [x for x in linhas if (x.get("real_s") or 0) > 0 and (x.get("previsto_s") or 0) > 0]
    n = len(pts)
    out: dict[str, Any] = {"ponto": "recursos", "n": n, "precisa": RODADAS}
    if not n:
        return {**out, "sai": False, "rebaixa": False, "motivo": "nenhuma rodada com a curva"}
    erros = [abs(x["real_s"] - x["previsto_s"]) / x["real_s"] for x in pts]
    vies = statistics.fmean((x["previsto_s"] - x["real_s"]) / x["real_s"] for x in pts)
    cobertos, avaliadas = 0, 0
    for i in range(MIN_HIST, n):
        fator = _quantil([p["real_s"] / p["previsto_s"] for p in pts[:i]], 0.9)
        avaliadas += 1
        cobertos += pts[i]["real_s"] <= pts[i]["previsto_s"] * fator
    cobertura = cobertos / avaliadas if avaliadas else None
    com_sugestao = [x for x in pts if (x.get("previsto_sugerido_s") or 0) > 0]
    valor_regra = -sum(x["previsto_s"] for x in com_sugestao)
    valor_sombra = -sum(x["previsto_sugerido_s"] for x in com_sugestao)
    mediana = statistics.median(erros)
    out.update({"mediana_erro": round(mediana, 3), "vies": round(vies, 3),
                "cobertura_p90": round(cobertura, 3) if cobertura is not None else None, "avaliadas_p90": avaliadas,
                "valor": {"regra_s": round(valor_regra, 1), "sombra_s": round(valor_sombra, 1), "rodadas": len(com_sugestao)},
                "rebaixa": n >= RODADAS and mediana > REBAIXA})
    falta = []
    if n < RODADAS:
        falta.append(f"{n} de {RODADAS} rodadas")
    if mediana > ERRO_MAX:
        falta.append(f"erro mediano {mediana:.0%} (até {ERRO_MAX:.0%})")
    if abs(vies) > VIES_MAX:
        falta.append(f"viés {vies:+.2f} (até ±{VIES_MAX:.2f})")
    if cobertura is None or not COBERTURA[0] <= cobertura <= COBERTURA[1]:
        falta.append("cobertura do p90 sem medida" if cobertura is None
                     else f"cobertura do p90 {cobertura:.0%} (entre {COBERTURA[0]:.0%} e {COBERTURA[1]:.0%})")
    if not com_sugestao or valor_sombra < valor_regra:
        falta.append("sem sugestão da sombra para comparar" if not com_sugestao
                     else f"no replay a sombra soma {-valor_sombra:.0f} s contra {-valor_regra:.0f} s da regra")
    if falta:
        return {**out, "sai": False, "motivo": "; ".join(falta)}
    return {**out, "sai": True, "motivo": (f"{n} rodadas, erro mediano {mediana:.0%}, viés {vies:+.2f}, cobertura do p90 "
                                           f"{cobertura:.0%}, a sombra {-valor_sombra:.0f} s contra {-valor_regra:.0f} s da regra")}


def criterio_falhar_cedo(linhas: list[dict]) -> dict[str, Any]:
    """linhas: as decisões "falhar_cedo" fechadas com recompensa (1, 0,5 ou 0) e, quando a rodada falhou, poupados_s."""
    pts = [x for x in linhas if x.get("recompensa") is not None]
    n = len(pts)
    out: dict[str, Any] = {"ponto": "falhar_cedo", "n": n, "precisa": RODADAS, "rebaixa": False}
    if not n:
        return {**out, "sai": False, "motivo": "nenhuma nota fechada"}
    acertos = sum(float(x["recompensa"]) for x in pts)
    inferior = wilson_inferior(acertos, n)
    poupados = [float(x["poupados_s"]) for x in pts if x.get("poupados_s")]
    rodada = statistics.median(poupados) if poupados else 0.0
    valor = sum(float(x["recompensa"]) * float(x.get("poupados_s") or rodada) for x in pts if x["recompensa"] > 0) \
        - rodada * sum(1 for x in pts if x["recompensa"] == 0)
    out.update({"acerto": round(acertos / n, 3), "wilson_inferior": round(inferior, 3),
                "valor": {"regra_s": 0.0, "sombra_s": round(valor, 1)}})
    falta = []
    if n < RODADAS:
        falta.append(f"{n} de {RODADAS} notas")
    if inferior <= 0.5:
        falta.append(f"acerto {acertos / n:.0%} com limite inferior {inferior:.0%} (precisa passar de 50 %)")
    if valor <= 0:
        falta.append(f"cortar poupa {valor:.0f} s no saldo")
    if falta:
        return {**out, "sai": False, "motivo": "; ".join(falta)}
    return {**out, "sai": True, "motivo": f"{n} notas, cortar acerta {acertos / n:.0%} (inferior {inferior:.0%}) e poupa {valor:.0f} s"}


def criterio_sem_resultado(ponto: str, n: int) -> dict[str, Any]:
    return {"ponto": ponto, "n": n, "precisa": RODADAS, "sai": False, "rebaixa": False,
            "motivo": f"{n} decisões gravadas; o resultado delas ainda não é medido, então o ponto fica em sombra"}


# ------------------------------------------------------------------ banco

def _linhas(ponto: str, projeto: int, dias: int) -> list[dict]:
    return db.q("""SELECT resultado, recompensa FROM decisoes
                   WHERE ponto = %s AND projeto = %s AND status = 'fechada' AND criada > now() - make_interval(days => %s)
                   ORDER BY id""", ponto, projeto, dias)


def criterio(ponto: str, projeto: int, dias: int = DIAS) -> dict[str, Any]:
    rows = _linhas(ponto, projeto, dias)
    if ponto == "recursos":
        return criterio_recursos([{**(r["resultado"] or {})} for r in rows if not (r["resultado"] or {}).get("sem_curva")])
    if ponto == "falhar_cedo":
        return criterio_falhar_cedo([{**(r["resultado"] or {}), "recompensa": r["recompensa"]} for r in rows])
    n = db.one("SELECT count(*) AS n FROM decisoes WHERE ponto = %s AND projeto = %s AND criada > now() - make_interval(days => %s)",
               ponto, projeto, dias)
    return criterio_sem_resultado(ponto, int((n or {}).get("n") or 0))


def projetos(dias: int = DIAS) -> list[int]:
    """Os projetos com alguma decisão de fase 2 na janela."""
    return [int(r["projeto"]) for r in db.q("""SELECT DISTINCT projeto FROM decisoes WHERE projeto IS NOT NULL AND ponto = ANY(%s)
                                               AND criada > now() - make_interval(days => %s) ORDER BY projeto""",
                                            list(PONTOS), dias)]


def estado(projeto: int | None = None, dias: int = DIAS) -> dict[str, Any]:
    ps = [projeto] if projeto is not None else projetos(dias)
    return {"dias": dias, "rodadas": RODADAS,
            "projetos": [{"projeto": p, "pontos": [criterio(x, p, dias) for x in PONTOS]} for p in ps]}


@router.get("/api/esteira/sombra/saida")
def api_saida(projeto: int | None = None, dias: int = DIAS):
    return estado(projeto, max(1, min(dias, 365)))
