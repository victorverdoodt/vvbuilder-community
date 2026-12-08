"""O simulador da camada global (alocacao.py): N clientes, uma capacidade fixa e chegadas determinísticas, em segundos e
sem LLM. É o irmão do replay das decisões (decisoes_replay.py) para a fase 2: antes de a fórmula sair da sombra na fila,
ela ganha da regra de hoje aqui.

Cada cenário é uma lista de itens (chegada, parte serial e paralela em minutos, custo do atraso por hora, dependências,
cliente) e uma capacidade em CPUs. A cada minuto, a política escolhe o que começa e com quantos núcleos; o item roda até
o fim com os núcleos que recebeu (sem encolher no meio). As políticas:

    hoje        a fila de hoje: por ordem de chegada, sem saber de cliente, com núcleos fixos (o -j 2, o 3g/4)
    proposta    a fórmula: piso por cliente, enchimento justo com dívida e valor, prioridade com esforço, espera e
                desbloqueio, e núcleos pela regra do ganho contra o que o núcleo renderia em outra task
    sjf         a proposta com o esforço puro (γ = 1, sem envelhecimento nem espera máxima): o menor primeiro
    sem_piso    a proposta sem o piso por cliente

As métricas, por cliente e no total: espera p95 e máxima (de pronto a começar), itens vencidos (espera acima da
máxima), piso cumprido (fração dos minutos com fila em que o cliente tinha o piso ou estava abaixo dele há no máximo
t_piso_min, o tempo de a capacidade voltar sem preempção), utilização, índice de
Jain do share médio, makespan e atraso ponderado (Σ custo do atraso × horas até entregar).

    cd orchestrator && python3 -m app.alocacao_replay           a tabela de todos os cenários
    cd orchestrator && python3 -m app.alocacao_replay --json
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass, field, replace
from typing import Any

from . import alocacao as al


@dataclass
class Item:
    id: str
    cliente: str
    chegada: float
    serial: float            # minutos que não escalam
    paralelo: float          # minutos de CPU que escalam com os núcleos
    cod: float = 1.0         # custo do atraso, valor por hora
    depende_de: list[str] = field(default_factory=list)
    c_eff: float | None = None  # 1,25·cpu_p90: acima disso o passo não usa
    marco: bool = False
    # o que a simulação preenche
    pronto: float | None = None
    inicio: float | None = None
    fim: float | None = None
    cpu: int = 0


@dataclass
class Cenario:
    nome: str
    cpus: int
    itens: list[Item]
    params: al.Params = al.Params()
    c_hoje: int = 2           # os núcleos fixos de hoje
    descricao: str = ""


def _politica_params(nome: str, base: al.Params) -> al.Params:
    if nome == "sjf":
        return replace(base, gamma=1.0, a=0.0, espera_max_h=1e9, espera_max_marco_h=1e9)
    if nome == "sem_piso":
        return replace(base, piso_max=0.0)
    return base


def simular(cen: Cenario, politica: str, limite_min: int = 20000) -> dict[str, Any]:
    itens = {i.id: replace(i, depende_de=list(i.depende_de)) for i in cen.itens}
    p = _politica_params(politica, cen.params)
    clientes = {k: al.Cliente(k) for k in sorted({i.cliente for i in itens.values()})}
    cap = {"cpu": float(cen.cpus)}
    usado = 0
    uso_total = 0.0
    piso_ok = {k: [0, 0] for k in clientes}
    abaixo = {k: 0 for k in clientes}  # há quantos minutos o cliente com fila está abaixo do piso
    share_soma = {k: [0.0, 0] for k in clientes}
    t = 0
    while t < limite_min and any(i.fim is None or i.fim > t for i in itens.values()):
        # Terminam os que acabaram; ficam prontos os que chegaram com as dependências entregues.
        for i in itens.values():
            if i.inicio is not None and i.fim is not None and i.fim <= t and i.cpu:
                usado -= i.cpu
                clientes[i.cliente].uso["cpu"] -= i.cpu
                i.cpu = 0
        for i in itens.values():
            if i.pronto is None and i.chegada <= t and all(itens[d].fim is not None and itens[d].fim <= t for d in i.depende_de):
                i.pronto = float(t)
        prontos = sorted([i for i in itens.values() if i.pronto is not None and i.inicio is None], key=lambda i: (i.chegada, i.id))
        livres = cen.cpus - usado
        if prontos and livres > 0:
            for i, c in (_hoje(prontos, livres, cen.c_hoje) if politica == "hoje" else _proposta(prontos, itens, clientes, cap, livres, t, p)):
                i.inicio, i.cpu = float(t), c
                i.fim = t + al.tempo(i.serial, i.paralelo, c, i.c_eff)
                usado += c
                clientes[i.cliente].uso["cpu"] = clientes[i.cliente].uso.get("cpu", 0.0) + c
        # As medidas do minuto: a utilização, o piso de quem tinha fila e o share de quem tinha demanda.
        uso_total += usado
        com_fila = {i.cliente for i in itens.values() if i.pronto is not None and i.inicio is None}
        com_demanda = com_fila | {i.cliente for i in itens.values() if i.cpu}
        f = al.piso(len(com_demanda), cen.params)
        for k in com_demanda:
            s = clientes[k].uso.get("cpu", 0.0) / cen.cpus
            share_soma[k][0] += s
            share_soma[k][1] += 1
            if k in com_fila:
                abaixo[k] = 0 if s >= f - 1e-9 else abaixo[k] + 1
                piso_ok[k][1] += 1
                piso_ok[k][0] += abaixo[k] <= cen.params.t_piso_min
            else:
                abaixo[k] = 0
        al.envelhecer(list(clientes.values()), cap, 1 / 60, p)
        t += 1
    return _metricas(cen, itens, t, uso_total, piso_ok, share_soma)


def _hoje(prontos: list[Item], livres: int, c_fixo: int) -> list[tuple[Item, int]]:
    """A fila de hoje: a ordem de chegada, núcleos fixos, e o primeiro que não cabe espera (não pula a fila)."""
    out = []
    for i in prontos:
        c = min(c_fixo, math.ceil(i.c_eff) if i.c_eff else c_fixo)
        if c > livres:
            break
        out.append((i, c))
        livres -= c
    return out


def _proposta(prontos: list[Item], itens: dict[str, Item], clientes: dict[str, al.Cliente], cap: dict[str, float],
              livres: int, t: int, p: al.Params) -> list[tuple[Item, int]]:
    pendentes = {k: i for k, i in itens.items() if i.fim is None or i.fim > t}
    dependentes: dict[str, list[str]] = {}
    for i in pendentes.values():
        for d in i.depende_de:
            dependentes.setdefault(d, []).append(i.id)
    cod = {k: i.cod for k, i in pendentes.items()}
    dados = {}
    for i in prontos:
        desb = al.desbloqueio(i.id, dependentes, cod, p)
        esforco_h = p.cpu_min * al.tempo(i.serial, i.paralelo, p.cpu_min, i.c_eff) / 60
        espera_max = p.espera_max_marco_h if i.marco else p.espera_max_h
        vencido, rho = al.prioridade(i.cod, desb, esforco_h, (t - i.pronto) / 60, espera_max, p)
        dados[i.id] = (desb, esforco_h, vencido, rho, (i.cod + p.lambda_desb * desb) / max(esforco_h, 1e-6))
    pedidos = [al.Pedido(i.id, i.cliente, p.cpu_min, rho=dados[i.id][3], vencido=dados[i.id][2], valor=dados[i.id][4]) for i in prontos]
    copia = {k: al.Cliente(c.id, c.peso, c.divida, dict(c.uso)) for k, c in clientes.items()}
    ordem = al.alocar(list(copia.values()), pedidos, cap, {"cpu": float(livres)}, p)
    sobra = livres - len(ordem) * p.cpu_min
    out = []
    densidades = sorted((d[4] for d in dados.values()), reverse=True)
    for q in ordem:
        i = itens[q.id]
        desb, _, _, _, dens = dados[q.id]
        # y: o que o núcleo renderia na melhor outra task pronta (a própria fica de fora).
        outras = [x for x in densidades]
        outras.remove(dens)
        y = outras[0] if outras else 0.0
        c = al.nucleos(i.serial, i.paralelo, i.cod + p.lambda_desb * desb, y, p.cpu_min + sobra, c_eff=i.c_eff, p=p)
        sobra -= c - p.cpu_min
        out.append((i, c))
    return out


def _p95(xs: list[float]) -> float:
    if not xs:
        return 0.0
    xs = sorted(xs)
    return xs[min(len(xs) - 1, math.ceil(0.95 * len(xs)) - 1)]


def _metricas(cen: Cenario, itens: dict[str, Item], t_fim: int, uso_total: float, piso_ok, share_soma) -> dict[str, Any]:
    por_cliente = {}
    for k in sorted({i.cliente for i in itens.values()}):
        meus = [i for i in itens.values() if i.cliente == k]
        esperas = [(i.inicio - i.pronto) for i in meus if i.inicio is not None]
        maxima = [(cen.params.espera_max_marco_h if i.marco else cen.params.espera_max_h) * 60 for i in meus if i.inicio is not None]
        ok, n = piso_ok[k]
        s, m = share_soma[k]
        por_cliente[k] = {"itens": len(meus), "entregues": sum(1 for i in meus if i.fim is not None and i.fim <= t_fim),
                          "espera_p95_min": round(_p95(esperas), 1), "espera_max_min": round(max(esperas, default=0.0), 1),
                          "vencidos": sum(1 for e, w in zip(esperas, maxima) if e > w),
                          "piso_cumprido": round(ok / n, 3) if n else 1.0, "share_medio": round(s / m, 3) if m else 0.0}
    xs = [c["share_medio"] for c in por_cliente.values()]
    jain = (sum(xs) ** 2 / (len(xs) * sum(x * x for x in xs))) if xs and any(xs) else 1.0
    fim = max((i.fim for i in itens.values() if i.fim is not None), default=0.0)
    return {"clientes": por_cliente, "makespan_min": round(fim, 1),
            "utilizacao": round(uso_total / (cen.cpus * max(1, t_fim)), 3), "jain": round(jain, 3),
            "atraso_ponderado": round(sum(i.cod * ((i.fim or t_fim) - i.chegada) / 60 for i in itens.values()), 2),
            "vencidos": sum(c["vencidos"] for c in por_cliente.values()),
            "espera_max_min": max((c["espera_max_min"] for c in por_cliente.values()), default=0.0)}


# ------------------------------------------------------------------ cenários

def cenarios() -> list[Cenario]:
    out = []
    # 1. Um cliente despeja 30 itens de uma vez; o outro manda um a cada 20 min. A fila de hoje põe o constante atrás.
    a = [Item(f"a{n}", "rajada", 0, 5, 40) for n in range(30)]
    b = [Item(f"b{n}", "constante", 20 * n, 5, 20) for n in range(15)]
    out.append(Cenario("rajada_vs_constante", 12, a + b, descricao="um cliente em rajada contra um constante"))
    # 2. Um item grande (10× o pequeno) no meio de um fluxo de pequenos que enche a máquina: o SJF o deixa parado.
    grande = [Item("grande", "um", 0, 10, 200)]
    pequenos = [Item(f"p{n}", "um", n, 1, 3) for n in range(600)]
    out.append(Cenario("grande_no_meio", 4, grande + pequenos, params=al.Params(espera_max_h=2.0),
                       descricao="um item grande no meio de um fluxo de pequenos, espera máxima de 2 h"))
    # 3. Um desbloqueador com 6 dependentes pequenos e a máquina meio vazia: concentrar núcleos nele entrega antes.
    x = [Item("x", "um", 0, 5, 120)]
    deps = [Item(f"d{n}", "um", 0, 3, 10, depende_de=["x"]) for n in range(6)]
    soltos = [Item(f"s{n}", "um", 0, 5, 30) for n in range(2)]
    out.append(Cenario("desbloqueador", 12, x + deps + soltos, descricao="um item que destrava 6 pequenos, máquina meio vazia"))
    # 4. O DW3 (casos 15 e 18): o grupo resto-recomp-gpu, 923 s com -j 4 e 1065 s com -j 2 ⇒ S ≈ 13,0 min, P ≈ 9,5 min;
    #    o cpu_p90 de 9,73 de 10 dá c_eff ≈ 12. Hoje com -j 2 e 10 CPUs livres; a regra sobe até o teto.
    out.append(Cenario("dw3_j2", 12, [Item("gates-13", "dw3", 0, 13.0, 9.47, c_eff=12.0)],
                       descricao="o build da GPU do DW3 em -j 2 com 10 CPUs livres"))
    # 5. Um cliente de valor alto contra um de valor normal: o valor compra até 1+β, e o outro mantém o piso.
    alto = [Item(f"v{n}", "valor_alto", 0, 2, 30, cod=10.0) for n in range(20)]
    normal = [Item(f"n{n}", "normal", 0, 2, 30, cod=1.0) for n in range(20)]
    out.append(Cenario("valor_alto", 8, alto + normal, descricao="um cliente de valor alto contra um de valor normal"))
    return out


POLITICAS = ("hoje", "proposta", "sjf", "sem_piso")


def rodar(lista: list[Cenario] | None = None) -> dict[str, Any]:
    return {c.nome: {"descricao": c.descricao, **{pol: simular(c, pol) for pol in POLITICAS}} for c in (lista or cenarios())}


def tabela(r: dict[str, Any]) -> str:
    linhas = []
    for nome, res in r.items():
        linhas.append(f"\n{nome}: {res['descricao']}")
        linhas.append(f"  {'política':<10} {'makespan':>9} {'espera máx':>11} {'vencidos':>9} {'jain':>6} {'util':>6} {'atraso pond':>12}  piso cumprido / espera p95 por cliente")
        for pol in POLITICAS:
            m = res[pol]
            cl = "  ".join(f"{k}: {c['piso_cumprido']:.2f} / {c['espera_p95_min']:.0f} min" for k, c in m["clientes"].items())
            linhas.append(f"  {pol:<10} {m['makespan_min']:>8.1f}m {m['espera_max_min']:>10.1f}m {m['vencidos']:>9} {m['jain']:>6.3f} "
                          f"{m['utilizacao']:>6.3f} {m['atraso_ponderado']:>12.2f}  {cl}")
    return "\n".join(linhas)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="simulador da camada global da esteira")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    r = rodar()
    print(json.dumps(r, ensure_ascii=False, indent=1) if a.json else tabela(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
