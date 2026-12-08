"""N clientes na mesma infra, no benchmark sintético: as trilhas das tarefas (o que cada uma pediu à máquina, passo a passo,
de sintetico.simular_tarefa) escalonadas pela camada global (alocacao.py), minuto a minuto, contra a fila de hoje.

O autômato decide o que a esteira faz (rodadas, fix, Revisor); aqui se decide quando roda e com quantos núcleos. As duas políticas:

    hoje        a fila por ordem de chegada, sem saber de cliente, núcleos fixos nos gates (-j 2) e uma vaga de gates
    proposta    alocacao.alocar (piso por cliente, enchimento justo com dívida e valor, rho) e alocacao.nucleos (a curva
                de Amdahl contra o que o núcleo renderia na melhor task esperando); as vagas são o recurso que sobra

Um passo de agente ocupa 1 núcleo; os gates pedem núcleos pela curva (s, p, c_eff) da trilha. O relógio da tarefa passa a
ser o de parede: da chegada à entrega, fila incluída, e é ele que entra na moeda. A justiça (piso cumprido, Jain, vencidos)
é restrição: a política que fura o piso não vale, por mais valor que faça.

    cd orchestrator && python3 -m app.sintetico_clientes                 os cenários de referência
    cd orchestrator && python3 -m app.sintetico_clientes --json
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass, field
from typing import Any

from . import alocacao as al
from . import decisoes_replay
from . import sintetico as sn

VAGAS_GATES_HOJE = 1   # WORKER_LANES no PC do DW3
AGENTES_MAX_HOJE = 4   # passos de agente ao mesmo tempo na fila de hoje
CPUS = 12
ESPERA_MAX_H = 24.0


@dataclass
class Trilha:
    """Uma tarefa já decidida pelo autômato, à espera da máquina."""
    id: str
    cliente: str
    chegada: float
    passos: list[dict]
    resultado: dict
    cod: float = 1.0
    depende_de: list[str] = field(default_factory=list)
    marco: bool = False
    # o que a simulação preenche
    cursor: int = 0
    pronto: float | None = None     # quando o passo atual ficou pronto para começar
    inicio: float | None = None
    fim_passo: float | None = None
    cpu: int = 0
    fim: float | None = None
    esperas: list[float] = field(default_factory=list)


@dataclass
class Cenario:
    nome: str
    cpus: int
    trilhas: list[Trilha]
    descricao: str = ""
    params: al.Params = al.Params()


def trilhas(mistura: str | dict, n: int, cliente: str, chegadas: list[float], receita: sn.Receita = sn.HOJE,
            politica=sn.sombra, semente: int = 0, cod: float = 1.0) -> list[Trilha]:
    """As trilhas de um cliente: as tarefas da mistura, cada uma decidida pelo autômato, chegando nos instantes dados."""
    out = []
    for t, chegada in zip(sn.tarefas(mistura, n, semente, cliente), chegadas):
        r = sn.simular_tarefa(t, receita, politica, semente)
        out.append(Trilha(f"{cliente}:{t.id}", cliente, chegada, r["passos"], r, cod=cod * t.tipo.cod, marco=t.tipo.marco))
    return out


def _duracao(passo: dict, c: int) -> float:
    g = passo.get("gates")
    if not g:
        return passo["min"]
    s, p, c_eff, _ = g
    return sn.DURACAO_MIN["gates_fixo"] + al.tempo(s, p, c, c_eff)


def simular(cen: Cenario, politica: str, limite_min: int = 60000) -> dict[str, Any]:
    tr = {x.id: Trilha(x.id, x.cliente, x.chegada, x.passos, x.resultado, x.cod, list(x.depende_de), x.marco) for x in cen.trilhas}
    p = cen.params
    clientes = {k: al.Cliente(k) for k in sorted({x.cliente for x in tr.values()})}
    cap = {"cpu": float(cen.cpus)}
    usado, uso_total, t = 0, 0.0, 0
    piso_ok = {k: [0, 0] for k in clientes}
    abaixo = {k: 0 for k in clientes}
    share_soma = {k: [0.0, 0] for k in clientes}
    while t < limite_min and any(x.fim is None for x in tr.values()):
        for x in tr.values():
            if x.inicio is not None and x.fim_passo is not None and x.fim_passo <= t:
                usado -= x.cpu
                clientes[x.cliente].uso["cpu"] -= x.cpu
                x.cpu, x.inicio, x.fim_passo = 0, None, None
                x.cursor += 1
                x.pronto = float(t) if x.cursor < len(x.passos) else None
                if x.cursor >= len(x.passos):
                    x.fim = float(t)
        for x in tr.values():
            if x.fim is None and x.cursor == 0 and x.pronto is None and x.chegada <= t \
                    and all(tr[d].fim is not None and tr[d].fim <= t for d in x.depende_de):
                x.pronto = float(t)
        prontos = sorted([x for x in tr.values() if x.fim is None and x.pronto is not None and x.inicio is None],
                         key=lambda x: (x.pronto, x.id))
        livres = cen.cpus - usado
        if prontos and livres > 0:
            escolha = _hoje(prontos, tr, livres) if politica == "hoje" else _proposta(prontos, tr, clientes, cap, livres, t, p)
            for x, c in escolha:
                x.inicio, x.cpu = float(t), c
                x.fim_passo = t + _duracao(x.passos[x.cursor], c)
                x.esperas.append(t - x.pronto)
                usado += c
                clientes[x.cliente].uso["cpu"] = clientes[x.cliente].uso.get("cpu", 0.0) + c
        uso_total += usado
        com_fila = {x.cliente for x in tr.values() if x.fim is None and x.pronto is not None and x.inicio is None}
        com_demanda = com_fila | {x.cliente for x in tr.values() if x.cpu}
        f = al.piso(len(com_demanda), p)
        for k in com_demanda:
            s = clientes[k].uso.get("cpu", 0.0) / cen.cpus
            share_soma[k][0] += s
            share_soma[k][1] += 1
            if k in com_fila:
                abaixo[k] = 0 if s >= f - 1e-9 else abaixo[k] + 1
                piso_ok[k][1] += 1
                piso_ok[k][0] += abaixo[k] <= p.t_piso_min
            else:
                abaixo[k] = 0
        al.envelhecer(list(clientes.values()), cap, 1 / 60, p)
        t += 1
    return _metricas(cen, tr, t, uso_total, piso_ok, share_soma)


def _hoje(prontos: list[Trilha], tr: dict[str, Trilha], livres: int) -> list[tuple[Trilha, int]]:
    """Ordem de chegada; gates com os núcleos fixos da trilha e uma vaga só; agentes até AGENTES_MAX_HOJE."""
    gates_rodando = sum(1 for x in tr.values() if x.cpu and x.passos[x.cursor].get("gates"))
    agentes_rodando = sum(1 for x in tr.values() if x.cpu and not x.passos[x.cursor].get("gates"))
    out = []
    for x in prontos:
        g = x.passos[x.cursor].get("gates")
        c = g[3] if g else 1
        if c > livres:
            break
        if g and gates_rodando >= VAGAS_GATES_HOJE:
            continue
        if not g and agentes_rodando >= AGENTES_MAX_HOJE:
            continue
        out.append((x, c))
        livres -= c
        gates_rodando += bool(g)
        agentes_rodando += not g
    return out


def _proposta(prontos, tr, clientes, cap, livres, t, p) -> list[tuple[Trilha, int]]:
    pendentes = {k: x for k, x in tr.items() if x.fim is None}
    dependentes: dict[str, list[str]] = {}
    for x in pendentes.values():
        for d in x.depende_de:
            dependentes.setdefault(d, []).append(x.id)
    cod = {k: x.cod for k, x in pendentes.items()}
    dados = {}
    for x in prontos:
        desb = al.desbloqueio(x.id, dependentes, cod, p)
        esforco_h = max(sum(_duracao(q, p.cpu_min) for q in x.passos[x.cursor:]), 1.0) / 60
        espera_max = p.espera_max_marco_h if x.marco else p.espera_max_h
        vencido, rho = al.prioridade(x.cod, desb, esforco_h, (t - x.pronto) / 60, espera_max, p)
        dados[x.id] = (desb, rho, vencido, (x.cod + p.lambda_desb * desb) / esforco_h)
    pedidos = [al.Pedido(x.id, x.cliente, p.cpu_min, rho=dados[x.id][1], vencido=dados[x.id][2], valor=dados[x.id][3]) for x in prontos]
    copia = {k: al.Cliente(c.id, c.peso, c.divida, dict(c.uso)) for k, c in clientes.items()}
    ordem = al.alocar(list(copia.values()), pedidos, cap, {"cpu": float(livres)}, p)
    sobra = livres - len(ordem) * p.cpu_min
    densidades = sorted((d[3] for d in dados.values()), reverse=True)
    out = []
    for q in ordem:
        x = tr[q.id]
        g = x.passos[x.cursor].get("gates")
        c = p.cpu_min
        if g:
            outras = list(densidades)
            outras.remove(dados[q.id][3])
            y = outras[0] if outras else 0.0
            s, pp, c_eff, _ = g
            c = al.nucleos(s, pp, x.cod + p.lambda_desb * dados[q.id][0], y, p.cpu_min + sobra, c_eff=c_eff, p=p)
            sobra -= c - p.cpu_min
        out.append((x, c))
    return out


def _p95(xs):
    if not xs:
        return 0.0
    xs = sorted(xs)
    return xs[min(len(xs) - 1, math.ceil(0.95 * len(xs)) - 1)]


def _metricas(cen, tr, t_fim, uso_total, piso_ok, share_soma) -> dict[str, Any]:
    por_cliente, valores = {}, []
    for k in sorted({x.cliente for x in tr.values()}):
        meus = [x for x in tr.values() if x.cliente == k]
        esperas = [e for x in meus for e in x.esperas]
        vs = []
        for x in meus:
            horas = ((x.fim if x.fim is not None else t_fim) - x.chegada) / 60
            r = x.resultado
            vs.append((1.0 if r["acertou"] and x.fim is not None else 0.0) - r["usd"] * decisoes_replay.LAMBDA_USD
                      - horas * decisoes_replay.LAMBDA_H - (decisoes_replay.LAMBDA_ERRADA if r["errada"] else 0.0))
        valores.extend(vs)
        ok, n = piso_ok[k]
        s, m = share_soma[k]
        por_cliente[k] = {"tarefas": len(meus), "entregues": sum(1 for x in meus if x.fim is not None),
                          "valor": round(sum(vs) / max(1, len(vs)), 4),
                          "horas_relogio": round(sum(((x.fim or t_fim) - x.chegada) for x in meus) / max(1, len(meus)) / 60, 2),
                          "espera_p95_min": round(_p95(esperas), 1), "espera_max_min": round(max(esperas, default=0.0), 1),
                          "vencidos": sum(1 for e in esperas if e > ESPERA_MAX_H * 60),
                          "piso_cumprido": round(ok / n, 3) if n else 1.0, "share_medio": round(s / m, 3) if m else 0.0}
    xs = [c["share_medio"] for c in por_cliente.values()]
    jain = (sum(xs) ** 2 / (len(xs) * sum(x * x for x in xs))) if xs and any(xs) else 1.0
    fim = max((x.fim for x in tr.values() if x.fim is not None), default=0.0)
    return {"clientes": por_cliente, "valor": round(sum(valores) / max(1, len(valores)), 4),
            "makespan_min": round(fim, 1), "utilizacao": round(uso_total / (cen.cpus * max(1, t_fim)), 3),
            "jain": round(jain, 3), "vencidos": sum(c["vencidos"] for c in por_cliente.values()),
            "piso_minimo": min((c["piso_cumprido"] for c in por_cliente.values()), default=1.0),
            # Justo: todo cliente com fila teve o piso (ou a capacidade em até t_piso_min) e nada venceu a espera máxima. O
            # Jain fica como medida, não como restrição: clientes com demandas diferentes têm shares diferentes de direito.
            "justo": all(c["piso_cumprido"] >= 0.95 for c in por_cliente.values()) and not any(c["vencidos"] for c in por_cliente.values())}


# ------------------------------------------------------------------ cenários

def cenarios(semente: int = 0, receita: sn.Receita = sn.HOJE, params: al.Params = al.Params()) -> list[Cenario]:
    """Os cenários de referência (seção 3 do plano, misturas `n_clientes`); a receita e os parâmetros valem para todos."""
    out = []
    kw = {"semente": semente, "receita": receita}
    rajada = trilhas("dw3", 15, "rajada", [0.0] * 15, **kw)
    constante = trilhas("operador", 12, "constante", [30.0 * i for i in range(12)], **kw)
    out.append(Cenario("rajada_vs_constante", CPUS, rajada + constante, "um cliente despeja 15 itens do DW3; outro manda um item do operador a cada 30 min"))
    rajada = trilhas("dw3", 15, "rajada", [0.0] * 15, **kw)
    for n in (4, 8):
        outros = [t for i in range(1, n) for t in trilhas("operador", 6, f"c{i}", [45.0 * k + 7 * i for k in range(6)], semente=semente + i, receita=receita)]
        out.append(Cenario(f"{n}_clientes", CPUS, rajada + outros,
                           f"{n} clientes: um em rajada e {n - 1} constantes, piso min(0,15; 0,6/{n})"))
    alto = trilhas("operador", 10, "valor_alto", [0.0] * 10, cod=10.0, **kw)
    normal = trilhas("operador", 10, "normal", [0.0] * 10, semente=semente + 1, receita=receita)
    out.append(Cenario("valor_alto", 8, alto + normal, "um cliente de valor 10× contra um normal: o valor compra até 1+β"))
    x = trilhas("uniforme", 1, "um", [0.0], **kw)
    deps = trilhas("operador", 6, "um", [0.0] * 6, semente=semente + 2, receita=receita)
    for d in deps:
        d.depende_de = [x[0].id]
    out.append(Cenario("desbloqueador", CPUS, x + deps + trilhas("dw3", 3, "um", [0.0] * 3, semente=semente + 3, receita=receita),
                       "um item que destrava 6 pequenos, com 3 pesados soltos ao lado"))
    out.append(Cenario("dw3_sozinho", CPUS, trilhas("dw3", 6, "dw3", [0.0] * 6, **kw),
                       "só o DW3: 6 itens pesados, uma vaga de gates hoje contra as vagas pela CPU livre"))
    for c in out:
        c.params = params
    return out


POLITICAS = ("hoje", "proposta")


def rodar(lista: list[Cenario] | None = None) -> dict[str, Any]:
    return {c.nome: {"descricao": c.descricao, **{pol: simular(c, pol) for pol in POLITICAS}} for c in (lista or cenarios())}


def tabela(r: dict[str, Any]) -> str:
    linhas = []
    for nome, res in r.items():
        linhas.append(f"\n{nome}: {res['descricao']}")
        linhas.append(f"  {'política':<9} {'valor':>7} {'makespan':>9} {'util':>6} {'jain':>6} {'piso mín':>9} {'vencidos':>9} {'justo':>6}  valor / horas / espera p95 por cliente")
        for pol in POLITICAS:
            m = res[pol]
            cl = "  ".join(f"{k}: {c['valor']:+.2f} / {c['horas_relogio']:.1f} h / {c['espera_p95_min']:.0f} min" for k, c in m["clientes"].items())
            linhas.append(f"  {pol:<9} {m['valor']:>7.3f} {m['makespan_min']:>8.0f}m {m['utilizacao']:>6.2f} {m['jain']:>6.2f} "
                          f"{m['piso_minimo']:>9.2f} {m['vencidos']:>9} {'sim' if m['justo'] else 'não':>6}  {cl}")
    return "\n".join(linhas)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="N clientes na mesma infra, no benchmark sintético")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--semente", type=int, default=0)
    a = ap.parse_args(argv)
    r = rodar(cenarios(a.semente))
    print(json.dumps(r, ensure_ascii=False, indent=1) if a.json else tabela(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
