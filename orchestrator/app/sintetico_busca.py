"""A busca da melhor topologia estimada no benchmark sintético: a receita da esteira (D11) e os parâmetros do cérebro da
camada global (alocacao.Params), avaliados nos cenários de N clientes, com halving nas sementes, fronteira de Pareto e
sensibilidade por parâmetro.

Cada candidato é θ = (receita, κ). κ é amostrado por hipercubo latino com semente (determinístico, sem Optuna: a dependência
não vale 20 linhas de conta; o TPE entra quando o espaço crescer). A nota de um candidato é o valor médio por tarefa nos
cenários, com o relógio de parede, e a justiça é restrição: quem fura o piso ou vence a espera máxima em algum cenário sai.

    halving          todos os candidatos com 1 semente; o melhor quarto ganha 3; o melhor quarto desse, 9
    pareto           entre os sobreviventes, os não dominados em (acerto ↑, US$ ↓, horas ↓): a escolha do ponto é do Victor
    sensibilidade    cada parâmetro de κ do melhor ±20 %, com as mesmas sementes: o parâmetro que não mexe no valor vira
                     constante no código; o que mexe precisa do cérebro

    cd orchestrator && python3 -m app.sintetico_busca                       16 candidatos, receitas hoje e compactar
    cd orchestrator && python3 -m app.sintetico_busca --candidatos 32 --receitas hoje,compactar,medir_e_evidencia
    GET /api/esteira/sintetico                                              as tabelas das fases 1 a 3 (sem a busca)
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from dataclasses import asdict, replace
from functools import lru_cache
from typing import Any

from fastapi import APIRouter

from . import alocacao as al
from . import sintetico as sn
from . import sintetico_clientes as sc
from . import sintetico_receitas as sr

router = APIRouter()

# As faixas de κ (os padrões de alocacao.Params ficam no meio delas).
ESPACO: dict[str, tuple[float, float]] = {"piso_max": (0.05, 0.30), "beta": (0.0, 1.0), "gamma": (0.0, 1.0),
                                          "a": (0.0, 2.0), "lambda_desb": (0.0, 1.0), "meia_vida_h": (6.0, 72.0)}
RODADAS = (1, 3, 9)   # sementes por rodada do halving
FRACAO = 0.25


def amostrar(k: int, receitas: tuple[str, ...], semente: int = 0) -> list[dict[str, Any]]:
    """k candidatos por hipercubo latino: cada parâmetro dividido em k faixas, uma amostra por faixa, faixas embaralhadas
    por parâmetro; a receita roda em ciclo. O primeiro candidato é sempre o de hoje (κ padrão, receita hoje)."""
    out = [{"receita": "hoje", **{p: getattr(al.Params(), p) for p in ESPACO}}]
    for i in range(k - 1):
        c: dict[str, Any] = {"receita": receitas[i % len(receitas)]}
        for j, (p, (lo, hi)) in enumerate(ESPACO.items()):
            # a permutação das faixas por parâmetro: a ordem por ε, estável
            ordem = sorted(range(k - 1), key=lambda q: sn.epsilon(semente, "lhs", p, q))
            faixa = ordem[i]
            u = sn.epsilon(semente, "lhs", p, i, "u")
            c[p] = round(lo + (hi - lo) * (faixa + u) / (k - 1), 4)
        out.append(c)
    return out


def _params(c: dict[str, Any]) -> al.Params:
    return replace(al.Params(), **{p: c[p] for p in ESPACO})


def avaliar(c: dict[str, Any], sementes: range | list[int]) -> dict[str, Any]:
    """O candidato nos cenários de todas as sementes: valor médio, justiça, acerto, US$ e horas de parede."""
    valores, justo, acertos, usd, horas = [], True, [], [], []
    rec = sr.CATALOGO[c["receita"]]
    for s in sementes:
        for cen in sc.cenarios(s, rec, _params(c)):
            m = sc.simular(cen, "proposta")
            valores.append(m["valor"])
            justo = justo and m["justo"]
            n = sum(x["tarefas"] for x in m["clientes"].values())
            horas.append(sum(x["horas_relogio"] * x["tarefas"] for x in m["clientes"].values()) / max(1, n))
            acertos.append(sum(t.resultado["acertou"] for t in cen.trilhas) / max(1, len(cen.trilhas)))
            usd.append(sum(t.resultado["usd"] for t in cen.trilhas) / max(1, len(cen.trilhas)))
    return {**c, "valor": round(statistics.fmean(valores), 4), "justo": justo, "acertou": round(statistics.fmean(acertos), 3),
            "usd": round(statistics.fmean(usd), 3), "horas": round(statistics.fmean(horas), 2), "sementes": len(list(sementes))}


def halving(candidatos: list[dict], rodadas: tuple[int, ...] = RODADAS, fracao: float = FRACAO) -> list[list[dict]]:
    """Cada rodada avalia os sobreviventes com mais sementes e fica com o melhor quarto (os injustos saem primeiro)."""
    vivos, historico = candidatos, []
    for n in rodadas:
        avaliados = sorted((avaliar(c, range(n)) for c in vivos), key=lambda a: (a["justo"], a["valor"]), reverse=True)
        historico.append(avaliados)
        justos = [a for a in avaliados if a["justo"]] or avaliados
        vivos = justos[:max(1, int(len(justos) * fracao))]
        if len(vivos) <= 1:
            break
    return historico


def pareto(avaliados: list[dict]) -> list[dict]:
    """Os não dominados em (acerto maior, US$ menor, horas menores)."""
    def domina(a, b):
        return (a["acertou"] >= b["acertou"] and a["usd"] <= b["usd"] and a["horas"] <= b["horas"]
                and (a["acertou"], -a["usd"], -a["horas"]) != (b["acertou"], -b["usd"], -b["horas"]))
    return [a for a in avaliados if not any(domina(b, a) for b in avaliados)]


def sensibilidade(melhor: dict, sementes: range | list[int], passo: float = 0.2) -> dict[str, dict]:
    """∂valor/∂κ por diferenças finitas com as mesmas sementes (a sorte comum): cada parâmetro ±20 % da faixa."""
    base = avaliar(melhor, sementes)["valor"]
    out = {}
    for p, (lo, hi) in ESPACO.items():
        d = (hi - lo) * passo
        mais = avaliar({**melhor, p: min(hi, melhor[p] + d)}, sementes)["valor"]
        menos = avaliar({**melhor, p: max(lo, melhor[p] - d)}, sementes)["valor"]
        # e os extremos da faixa, para o parâmetro que só mexe longe do ponto
        extremos = [avaliar({**melhor, p: v}, sementes)["valor"] - base for v in (lo, hi)]
        out[p] = {"valor": melhor[p], "mais": round(mais - base, 4), "menos": round(menos - base, 4),
                  "extremos": [round(e, 4) for e in extremos],
                  "importa": max(abs(mais - base), abs(menos - base), *map(abs, extremos)) > 0.02}
    return out


def rodar(k: int = 16, receitas: tuple[str, ...] = ("hoje", "compactar"), semente: int = 0,
          rodadas: tuple[int, ...] = RODADAS, sensivel: bool = True) -> dict[str, Any]:
    historico = halving(amostrar(k, receitas, semente), rodadas)
    final = historico[-1]
    melhor = next((a for a in final if a["justo"]), final[0])
    ultimas = range(rodadas[len(historico) - 1])
    hoje = avaliar(amostrar(1, receitas)[0], ultimas)  # a linha de base com as mesmas sementes do melhor
    vistos, frente = set(), []
    for a in pareto([a for a in final if a["justo"]] or final):
        chave = (a["receita"], a["acertou"], a["usd"], a["horas"])
        if chave not in vistos:
            vistos.add(chave)
            frente.append(a)
    return {"candidatos": k, "receitas": list(receitas), "rodadas": list(rodadas[:len(historico)]),
            "hoje": hoje, "melhor": melhor, "pareto": frente,
            "sensibilidade": sensibilidade(melhor, ultimas) if sensivel else None,
            "historico": [[{k_: v for k_, v in a.items()} for a in rodada] for rodada in historico]}


def tabela(r: dict[str, Any]) -> str:
    cols = list(ESPACO)
    linhas = [f"busca: {r['candidatos']} candidatos, receitas {', '.join(r['receitas'])}, halving com sementes {r['rodadas']}",
              f"  {'':<8} {'receita':<18} {'valor':>7} {'acerto':>7} {'US$':>6} {'horas':>6} {'justo':>6}  " + " ".join(f"{c:>11}" for c in cols)]
    for rotulo, a in (("hoje", r["hoje"]), ("melhor", r["melhor"])):
        linhas.append(f"  {rotulo:<8} {a['receita']:<18} {a['valor']:>7.3f} {a['acertou']:>7.2f} {a['usd']:>6.2f} {a['horas']:>6.2f} "
                      f"{'sim' if a['justo'] else 'não':>6}  " + " ".join(f"{a[c]:>11.3f}" for c in cols))
    linhas.append(f"  fronteira de Pareto (acerto ↑, US$ ↓, horas ↓), {len(r['pareto'])} pontos:")
    for a in r["pareto"]:
        linhas.append(f"    {a['receita']:<18} valor {a['valor']:>7.3f}  acerto {a['acertou']:.2f}  US$ {a['usd']:.2f}  {a['horas']:.2f} h")
    if r["sensibilidade"]:
        linhas.append("  sensibilidade do melhor (Δvalor com o parâmetro ±20 % da faixa e nos extremos; ★ importa):")
        for p, s in r["sensibilidade"].items():
            linhas.append(f"    {p:<12} {s['valor']:>8.3f}   +: {s['mais']:+.3f}   −: {s['menos']:+.3f}   extremos: {s['extremos'][0]:+.3f} {s['extremos'][1]:+.3f} {'★' if s['importa'] else ''}")
    return "\n".join(linhas)


# ------------------------------------------------------------------ API

@lru_cache(maxsize=4)
def _tabelas(tarefas: int, sementes: int) -> dict[str, Any]:
    return {"politicas": [sn.rodar(m, tarefas, sementes) for m in sorted(sn.MISTURAS)],
            "receitas": [sr.rodar(m, "sombra", tarefas, sementes) for m in sorted(sn.MISTURAS)],
            "clientes": sc.rodar()}


@router.get("/api/esteira/sintetico")
def api_sintetico(tarefas: int = 100, sementes: int = 2) -> dict[str, Any]:
    """As tabelas das fases 1 a 3 (políticas por mistura, receitas por tipo, N clientes). Determinístico, em segundos; a
    busca (fase 4) fica na linha de comando, porque leva minutos."""
    return _tabelas(max(10, min(tarefas, 500)), max(1, min(sementes, 5)))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="a busca da topologia no benchmark sintético")
    ap.add_argument("--candidatos", type=int, default=16)
    ap.add_argument("--receitas", default="hoje,compactar")
    ap.add_argument("--semente", type=int, default=0)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    r = rodar(a.candidatos, tuple(x.strip() for x in a.receitas.split(",") if x.strip()), a.semente)
    print(json.dumps(r, ensure_ascii=False, indent=1) if a.json else tabela(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
