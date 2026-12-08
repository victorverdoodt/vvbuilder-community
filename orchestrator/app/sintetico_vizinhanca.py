"""A vizinhança no sintético (revisão do núcleo, seção 4.4), em sombra: a posterior pelos k jobs mais parecidos prevê o
desfecho melhor que a posterior pela célula?

Em produção a tarefa vira um vetor (título, issue, arquivos, repositório) e a posterior de uma decisão passa a somar as
observações dos k jobs mais parecidos, pesadas pela similaridade, como a célula mais específica da hierarquia. Aqui o
sintético mede isso antes, porque sabe o tipo e a dificuldade escondidos de cada tarefa:

    o texto    o vetor da tarefa é o tipo (um-quente) e a dificuldade, mais um ruído gaussiano de desvio RUIDO, por hash
               da semente e da tarefa: RUIDO baixo é a issue que diz bem o que é; alto, a que não diz
    célula     a posterior do aprendiz de produção (aprendiz.beta_hierarquico sobre a frota e a célula observável do ponto)
    vizinhança a média da célula, com o peso dela encolhido a aprendiz.FROTA_MAX, mais os K vizinhos da mesma decisão (ponto e opção) entre as tarefas
               já vistas, cada um pesado por exp((cos − 1) / TAU): com a vizinhança vazia ou longe, volta à célula
    a medida   o log-loss de cada previsão contra a recompensa da decisão (o V do job em [0, 1], o que o aprendiz
               aprende), tarefa a tarefa, antes de aprender com ela: por terço, para ver a partir de quando a
               vizinhança ganha

O aprendiz que decide é o de produção com o V do job (sintetico_nucleo.Nucleo("job")); as duas previsões só observam.
Nada aqui decide: se a vizinhança ganhar no sintético e no replay de produção, entra como célula e o juiz decide.
`python3 -m app.sintetico_vizinhanca --mistura dw3`
"""

from __future__ import annotations

import argparse
import hashlib
import math
import random
from typing import Any

from . import aprendiz
from . import sintetico as sn
from . import sintetico_nucleo as nu
from .condutancia import PRIOR_OUTROS
from .sintetico_tipos import TIPOS

K = 20          # vizinhos por previsão
TAU = 0.1       # a largura do kernel no cosseno: cos 0,9 pesa e^-1
RUIDOS = (0.3, 1.0)
DIFICULDADE = {"facil": 0.0, "media": 0.5, "dificil": 1.0}
_EPS = 1e-6


def vetor(t: sn.Tarefa, semente: int, ruido: float) -> list[float]:
    h = hashlib.blake2b(f"viz|{semente}|{t.id}".encode(), digest_size=8).digest()
    rng = random.Random(int.from_bytes(h, "big"))
    v = [1.0 if z == t.tipo.id else 0.0 for z in TIPOS] + [DIFICULDADE.get(t.dificuldade, 0.5)]
    v = [x + rng.gauss(0.0, ruido) for x in v]
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def logloss(p: float, r: float) -> float:
    p = min(1 - _EPS, max(_EPS, p))
    return -(r * math.log(p) + (1 - r) * math.log(1 - p))


def prever_celula(pol: nu.Nucleo, ponto: str, cel: str, rot: str) -> tuple[float, float]:
    ops = list(nu.opcoes(ponto))
    c = pol.cont[ponto]
    local = {o: tuple(v) for o, v in c[cel].items()}
    frota = {o: (v[0] - local.get(o, (0.0, 0.0))[0], v[1] - local.get(o, (0.0, 0.0))[1]) for o, v in c["*"].items()}
    a, b = aprendiz.beta_hierarquico([frota, local], ops, {o: PRIOR_OUTROS for o in ops})[rot]
    return a, b


def prever_vizinhanca(a: float, b: float, vet: list[float], memoria: list[tuple[list[float], float]]) -> tuple[float, int]:
    """A média da célula com o peso dela, mais os K vizinhos pesados pelo kernel. Devolve a previsão e quantos vizinhos."""
    pesos = sorted(((math.exp((sum(x * y for x, y in zip(vet, v)) - 1) / TAU), r) for v, r in memoria), reverse=True)[:K]
    w = sum(p for p, _ in pesos)
    # A célula entra como o prior da célula de baixo, encolhida a FROTA_MAX (o mesmo de beta_hierarquico, seção 3.3):
    # sem isso, a contagem da célula afoga os K vizinhos.
    m, n = a / (a + b), min(a + b, aprendiz.FROTA_MAX)
    return (m * n + sum(p * r for p, r in pesos)) / (n + w), len(pesos)


def rodar(mistura: str = "dw3", n: int = 300, sementes: int = 3, ruidos: tuple[float, ...] = RUIDOS) -> dict[str, Any]:
    out: dict[str, Any] = {"mistura": mistura, "tarefas": n, "sementes": sementes, "k": K, "tau": TAU, "ruidos": {}}
    for ruido in ruidos:
        tercos = {"celula": [[] for _ in range(nu.TERCOS)], "vizinhanca": [[] for _ in range(nu.TERCOS)]}
        for s in range(sementes):
            pol = nu.Nucleo("job")
            pol.nova_semente(s)
            memoria: dict[tuple[str, str], list[tuple[list[float], float]]] = {}
            for i, t in enumerate(sn.tarefas(mistura, n, s)):
                res = sn.simular_tarefa(t, sn.HOJE, pol, s)
                vet = vetor(t, s, ruido)
                ultima = res["decisoes"][-1] if res["decisoes"] else None
                novas = []
                for d, v in zip(res["decisoes"], pol.vistas):
                    if v is None or d.get("nota") is None:
                        continue
                    ponto, cel, rot = v
                    r = pol._recompensa(d, res, d is ultima)
                    a, b = prever_celula(pol, ponto, cel, rot)
                    pv, _ = prever_vizinhanca(a, b, vet, memoria.get((ponto, rot), []))
                    terco = min(nu.TERCOS - 1, i * nu.TERCOS // max(1, n))
                    tercos["celula"][terco].append(logloss(a / (a + b), r))
                    tercos["vizinhanca"][terco].append(logloss(pv, r))
                    novas.append(((ponto, rot), r))
                for chave, r in novas:  # só depois de prever: a tarefa não vê a si mesma
                    memoria.setdefault(chave, []).append((vet, r))
                pol.aprender(res)
        media = lambda xs: round(sum(xs) / len(xs), 4) if xs else None  # noqa: E731
        out["ruidos"][str(ruido)] = {k: [media(x) for x in v] for k, v in tercos.items()}
    return out


def tabela(r: dict[str, Any]) -> str:
    linhas = [f"{r['mistura']}: log-loss da recompensa da decisão, por terço ({r['tarefas']} tarefas × {r['sementes']} sementes, "
              f"K={r['k']}, TAU={r['tau']}; menor é melhor)"]
    for ruido, m in r["ruidos"].items():
        for k, v in m.items():
            linhas.append(f"  ruído {ruido:<4} {k:<11} " + " → ".join(f"{x:.4f}" for x in v if x is not None))
    return "\n".join(linhas)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--mistura", default="dw3")
    ap.add_argument("--tarefas", type=int, default=300)
    ap.add_argument("--sementes", type=int, default=3)
    a = ap.parse_args()
    print(tabela(rodar(a.mistura, a.tarefas, a.sementes)))
