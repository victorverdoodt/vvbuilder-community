"""A escada da triagem pelo critério de produção: o SNIPS do aprendiz, não o juiz.

A triagem ficou presa na guarda (aprendiz.SO_GUARDA) porque o sintético que a validou (sintetico_peso, as linhas
escada_sem_parar) subiu o aprendiz do núcleo do sintético pelo juiz, e em produção quem sobe é outro: o aprendiz.py, sem
contexto (uma Beta por opção e por escopo), pelo SNIPS com a propensão gravada (aprendiz.avaliar e decidir_degrau).
Aqui o caminho é o de produção, peça por peça:

    a escolha      aprendiz.escolher(regra, triagem.APRENDIZ, aprendiz.posterior(contagens, ...), degrau, rng): a
                   mesma exploração e a mesma propensão de triagem.decidir. Antes do teto só; no teto quem segue é o
                   plano (sintetico.sombra_triagem), como o teto.py segue em produção
    a regra        o fix, ou a sugestão do classificador quando o núcleo a deixa agir (`regra="sugestao"`)
    a recompensa   a de decisoes.resultado_triagem: 1 quando os gates seguintes passaram (a decisão seguinte da tarefa
                   é a revisão), 0 quando falharam; falharam no teto, 0,5 se a tarefa entregou certo depois; sem
                   gates seguintes, a entrega (a errada vale 0)
    o degrau       a cada TIQUE tarefas, aprendiz.avaliar(as decisões fechadas) e aprendiz.decidir_degrau: sobe da
                   guarda ao aplicado com o limite de baixo do SNIPS acima da regra, cai para a sombra MARGEM abaixo.
                   Na sombra, o MIN_FECHADAS da produção o devolve à guarda

O que conta é o que a subida faz com a entrega, não o degrau: cada mistura roda a escada e a guarda fixa (a de hoje)
nas mesmas tarefas e sementes, e a linha diz o degrau final, as mudanças, a fração das triagens que o aprendiz decidiu
e o acerto da escada menos o da guarda. Tirar a triagem do SO_GUARDA vale quando a escada sobe onde entrega mais (ou
igual) e não sobe, ou volta, onde entrega menos.

    cd orchestrator && python3 -m app.sintetico_snips --tarefas 600 --sementes 3
"""

from __future__ import annotations

import argparse
import json
import random
from collections import defaultdict
from typing import Any

from . import aprendiz
from . import sintetico as sn
from .sintetico_tipos import MISTURAS

TIQUE = 25       # tarefas entre duas avaliações (o tick do núcleo em produção é de minutos; o job, horas)
PROJETO = 0      # o escopo: as triagens do sintético são de um projeto só, como as do DW3


def _opcoes() -> list[str]:
    from . import triagem  # importa o banco só por nome; o benchmark segue puro
    return list(triagem.APRENDIZ)


def recompensa(decisoes: list[dict], i: int, resultado: dict) -> float:
    """A recompensa da triagem i da tarefa, na forma de decisoes.resultado_triagem."""
    entregou = 0.0 if resultado["errada"] else float(bool(resultado["acertou"]))
    seguinte = next((d for d in decisoes[i + 1:] if d["ponto"] in ("triagem", "revisao")), None)
    if seguinte is None:
        return entregou
    if seguinte["ponto"] == "revisao":
        return 1.0
    x = seguinte["observado"]
    if x["rodada"] >= x["max_fixes"]:  # os gates seguintes falharam no teto: a triagem espera a tarefa
        return 0.5 * entregou
    return 0.0


class TriagemSnips:
    """A política do sintético: o aprendiz de produção na triagem, o plano nos outros pontos."""

    def __init__(self, degrau: str = "guarda", subir: bool = True, regra: str = "fix", tique: int = TIQUE) -> None:
        self.inicial, self.subir, self.regra, self.tique = degrau, subir, regra, tique
        self.opcoes = _opcoes()
        self.passos: list[dict] = []
        self.finais: list[str] = []
        self.decididas = self.triagens = 0
        self.semente = None
        self.nova_semente(0)

    def nova_semente(self, semente: int) -> None:
        if self.semente is not None and self.tarefa:
            self.finais.append(self.degrau)
        self.semente, self.degrau, self.tarefa = semente, self.inicial, 0
        self.rng = random.Random(f"snips|{semente}")
        self.hist: list[dict] = []
        self.cont: dict = defaultdict(lambda: defaultdict(lambda: [0.0, 0.0]))
        self.pendentes: list[dict] = []

    def __call__(self, ponto: str, x: dict, verdade: dict) -> str:
        if ponto != "triagem":
            return sn.sombra(ponto, x, verdade)
        if x["rodada"] >= x["max_fixes"]:
            return sn.sombra_triagem(x)
        hoje = "fix"
        if self.regra == "sugestao":
            s = sn.sombra_triagem(x)
            hoje = s if s in self.opcoes else "fix"
        post = aprendiz.posterior(self.cont, self.opcoes, f"p{PROJETO}")
        escolha, politica, prob, _ = aprendiz.escolher(hoje, self.opcoes, post, self.degrau, self.rng)
        self.pendentes.append({"projeto": PROJETO, "opcoes": self.opcoes, "escolha": escolha, "escolha_regra": hoje,
                               "politica": politica, "propensao": prob})
        self.triagens += 1
        self.decididas += escolha != hoje
        return escolha

    def aprender(self, resultado: dict) -> None:
        ds = resultado["decisoes"]
        minhas = [i for i, d in enumerate(ds) if d["ponto"] == "triagem"
                  and d["observado"]["rodada"] < d["observado"]["max_fixes"]]
        for i, p in zip(minhas, self.pendentes):
            d = {**p, "recompensa": recompensa(ds, i, resultado)}
            self.hist.append(d)
            aprendiz.somar(self.cont, d)
        self.pendentes = []
        self.tarefa += 1
        if self.subir and self.tarefa % self.tique == 0:
            self._julgar()

    def _julgar(self) -> None:
        e = {"fechadas": len(self.hist), **aprendiz.avaliar(self.hist, random.Random(f"avaliar|{self.semente}|{self.tarefa}"))}
        mudar = aprendiz.decidir_degrau(e, self.degrau)
        if mudar:
            self.passos.append({"semente": self.semente, "tarefa": self.tarefa, "de": self.degrau, "para": mudar[0],
                                "aprendiz": e["aprendiz"], "regra": e["regra"], "erro_padrao": e["erro_padrao"],
                                "amostra_efetiva": e["amostra_efetiva"]})
            self.degrau = mudar[0]

    def relatorio(self) -> dict:
        return {"degrau_final": self.finais + [self.degrau], "passos": list(self.passos),
                "fora_da_regra": round(self.decididas / self.triagens, 3) if self.triagens else 0.0}


def rodar(mistura: str = "dw3", n: int = 600, sementes: int = 3, regra: str = "fix",
          receita: sn.Receita = sn.HOJE) -> dict[str, Any]:
    """A escada e a guarda fixa nas mesmas tarefas; o acerto e o V de cada uma e a diferença pareada por semente."""
    pols = {"escada": TriagemSnips(regra=regra), "guarda": TriagemSnips(regra=regra, subir=False)}
    out: dict[str, Any] = {"mistura": mistura, "tarefas": n, "sementes": sementes, "regra": regra}
    por: dict[str, dict[str, list[float]]] = {k: {"acertou": [], "valor": []} for k in pols}
    for s in range(sementes):
        lote = sn.tarefas(mistura, n, s)
        for nome, pol in pols.items():
            pol.nova_semente(s)
            rs = []
            for t in lote:
                r = sn.simular_tarefa(t, receita, pol, s)
                pol.aprender(r)
                rs.append(r)
            por[nome]["acertou"].append(sum(r["acertou"] for r in rs) / max(1, n))
            por[nome]["valor"].append(sum(r["valor"] for r in rs) / max(1, n))
    for nome, pol in pols.items():
        pol.nova_semente(-1)  # fecha a última semente no relatório
        out[nome] = {"acertou": round(sum(por[nome]["acertou"]) / sementes, 4),
                     "valor": round(sum(por[nome]["valor"]) / sementes, 4), **pol.relatorio()}
        out[nome]["degrau_final"] = out[nome]["degrau_final"][:sementes]
    out["delta_acertou"] = round(out["escada"]["acertou"] - out["guarda"]["acertou"], 4)
    out["delta_valor"] = round(out["escada"]["valor"] - out["guarda"]["valor"], 4)
    return out


def veredito(linhas: list[dict], tolerancia: float = 0.005) -> dict[str, Any]:
    """Tirar a triagem do SO_GUARDA vale quando nenhuma mistura entrega menos com a escada do que com a guarda."""
    piores = [r["mistura"] for r in linhas if r["delta_acertou"] < -tolerancia]
    subiu = [r["mistura"] for r in linhas if "aplicado" in r["escada"]["degrau_final"]]
    return {"liberar": not piores, "piores": piores, "subiu": subiu}


def tabela(linhas: list[dict]) -> str:
    out = [f"  {'mistura':<9} {'regra':<9} {'degraus finais':<28} {'mudanças':>8} {'fora':>6} {'acerto esc.':>11} "
           f"{'acerto guarda':>13} {'Δ acerto':>9} {'Δ V':>8}"]
    for r in linhas:
        e, g = r["escada"], r["guarda"]
        out.append(f"  {r['mistura']:<9} {r['regra']:<9} {','.join(e['degrau_final']):<28} {len(e['passos']):>8} "
                   f"{e['fora_da_regra']:>6.2f} {e['acertou']:>11.3f} {g['acertou']:>13.3f} {r['delta_acertou']:>+9.3f} "
                   f"{r['delta_valor']:>+8.3f}")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="a escada da triagem pelo SNIPS de produção, no sintético")
    ap.add_argument("--mistura", choices=sorted(MISTURAS))
    ap.add_argument("--tarefas", type=int, default=600)
    ap.add_argument("--sementes", type=int, default=3)
    ap.add_argument("--regra", choices=("fix", "sugestao"), default="fix")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    linhas = [rodar(m, a.tarefas, a.sementes, a.regra) for m in ([a.mistura] if a.mistura else sorted(MISTURAS))]
    res = {"linhas": linhas, "veredito": veredito(linhas)}
    print(json.dumps(res, ensure_ascii=False, indent=1) if a.json else tabela(linhas) + f"\n  {res['veredito']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
