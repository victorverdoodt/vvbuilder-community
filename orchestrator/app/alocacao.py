"""A camada global da esteira: quem recebe o quê da infra compartilhada, entre N clientes, a cada tick.

É a fase 2 do plano da esteira que decide sozinha (seção 8 do plano no vvpost-enterprise, montada com o Fable sobre o
código de hoje). Aqui ficam só as contas, puras e sem banco, para o simulador (alocacao_replay.py) e, depois, a sombra
na fila usarem as mesmas:

    piso            todo cliente com task pronta recebe pelo menos min(0,15; 0,6/N) do share dominante; o que ele não
                    usa fica emprestado aos outros
    enchimento      o próximo é o cliente de menor share dominante (DRF ponderado), corrigido pela dívida de uso (meia-
                    vida de 24 h, como o fair-share do Slurm) e pelo valor, que compra no máximo um fator 1+β
    prioridade      dentro do cliente, rho = (CoD + λ_desb·D)·(1 + a·espera/espera_max) / esforço^γ: custo do atraso
                    (WSJF), o que a task destrava no DAG, o envelhecimento e o esforço; γ = 0,5 evita o SJF puro, e o
                    item que passa da espera máxima vai para o balde de vencidos, que roda primeiro
    núcleos         Amdahl T(c) = S + P/min(c, c_eff); mais um núcleo enquanto o que a task ganha terminando antes paga
                    o que o núcleo renderia na melhor task esperando (y); com a fila vazia, sobe até o teto

Unidades: tempo em minutos, CoD em valor por hora, esforço em CPU·hora. Os parâmetros (Params) são decisão do Victor;
os padrões são o ponto de partida do plano.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Params:
    piso_max: float = 0.15          # o piso de cada cliente, no máximo
    piso_total: float = 0.6         # a soma dos pisos não passa disto (o resto é fluxo)
    beta: float = 0.5               # quanto o valor compra de share: até um fator 1+β
    meia_vida_h: float = 24.0       # a dívida de uso esquece pela metade nesse tempo
    gamma: float = 0.5              # o peso do esforço: 1 é o WSJF puro, 0 ignora o esforço
    a: float = 1.0                  # o envelhecimento: 1 dobra a prioridade quando a espera chega na máxima
    espera_max_h: float = 24.0      # a espera máxima de um item pronto
    espera_max_marco_h: float = 8.0
    lambda_desb: float = 0.5        # o peso do que a task destrava
    delta: float = 0.5              # o dependente direto conta inteiro, o neto delta, o bisneto delta²
    cpu_min: int = 1                # o piso de núcleos de uma task (os PISOS do worker)
    t_piso_min: float = 10.0        # quanto um cliente pode ficar abaixo do piso esperando a capacidade voltar


def piso(n_clientes: int, p: Params = Params()) -> float:
    return min(p.piso_max, p.piso_total / max(1, n_clientes))


# ------------------------------------------------------------------ prioridade

def desbloqueio(item: str, dependentes: dict[str, list[str]], cod: dict[str, float], p: Params = Params()) -> float:
    """O custo do atraso que o item destrava: cada descendente no DAG pesa delta^(distância-1)."""
    total, vistos, fronteira, d = 0.0, {item}, [item], 0
    while fronteira:
        prox = []
        for x in fronteira:
            for y in dependentes.get(x, []):
                if y not in vistos:
                    vistos.add(y)
                    prox.append(y)
        total += sum(cod.get(y, 0.0) for y in prox) * p.delta ** d
        fronteira, d = prox, d + 1
    return total


def prioridade(cod: float, desb: float, esforco_h: float, espera_h: float, espera_max_h: float,
               p: Params = Params()) -> tuple[bool, float]:
    """(vencido, rho). O vencido passa da espera máxima e roda antes de qualquer outro do mesmo cliente."""
    rho = (cod + p.lambda_desb * desb) * (1 + p.a * espera_h / max(espera_max_h, 1e-9)) / max(esforco_h, 1e-6) ** p.gamma
    return espera_h >= espera_max_h, rho


# ------------------------------------------------------------------ núcleos

def tempo(serial_min: float, paralelo_min: float, c: int, c_eff: float | None = None) -> float:
    """Amdahl: a parte serial mais a paralela dividida pelos núcleos que a task consegue usar (c_eff = 1,25·cpu_p90)."""
    return serial_min + paralelo_min / max(1.0, min(c, c_eff or c))


def nucleos(serial_min: float, paralelo_min: float, valor_h: float, y: float, livres: int, teto: int | None = None,
            c_eff: float | None = None, p: Params = Params()) -> int:
    """Os núcleos da task: sobe de um em um enquanto (valor/h)·ΔT ≥ y·T(c+1), com y o valor por CPU·hora da melhor task
    que esperaria pelo núcleo. y = 0 (fila vazia) sobe até o teto; uma fila cheia de valor alto espalha."""
    limite = max(p.cpu_min, min(livres, teto or livres))
    if c_eff:
        limite = min(limite, max(p.cpu_min, math.ceil(c_eff)))
    c = p.cpu_min
    while c < limite:
        ganho = valor_h * (tempo(serial_min, paralelo_min, c) - tempo(serial_min, paralelo_min, c + 1)) / 60
        custo = y * tempo(serial_min, paralelo_min, c + 1) / 60
        if ganho < custo or ganho <= 0:
            break
        c += 1
    return c


# ------------------------------------------------------------------ entre clientes

@dataclass
class Cliente:
    id: str
    peso: float = 1.0
    divida: float = 0.0      # o uso passado com meia-vida (share·hora)
    uso: dict[str, float] = field(default_factory=dict)  # o que está alocado agora, por recurso


@dataclass
class Pedido:
    id: str
    cliente: str
    cpu: int
    mem: float = 0.0
    rho: float = 0.0
    vencido: bool = False
    valor: float = 0.0       # o valor por CPU·hora, para o fator do enchimento


def share(uso: dict[str, float], capacidade: dict[str, float], peso: float = 1.0) -> float:
    """O share dominante ponderado (DRF): o maior uso relativo entre os recursos, dividido pelo peso."""
    return max((uso.get(r, 0.0) / c for r, c in capacidade.items() if c > 0), default=0.0) / max(peso, 1e-9)


def fator_divida(c: Cliente, clientes: list[Cliente]) -> float:
    """2^(-U/W): 0,5 para quem usou exatamente a sua parte no horizonte, perto de 1 para quem ficou abaixo."""
    total_u = sum(x.divida for x in clientes)
    total_w = sum(x.peso for x in clientes)
    if total_u <= 0:
        return 1.0
    return 2 ** (-(c.divida / total_u) / (c.peso / total_w))


def envelhecer(clientes: list[Cliente], capacidade: dict[str, float], dt_h: float, p: Params = Params()) -> None:
    """A dívida esquece pela meia-vida e soma o share de agora (cobra o alocado, não o consumido)."""
    k = 2 ** (-dt_h / p.meia_vida_h)
    for c in clientes:
        c.divida = c.divida * k + share(c.uso, capacidade, 1.0) * dt_h


def _cabe(q: Pedido, livre: dict[str, float]) -> bool:
    return q.cpu <= livre.get("cpu", 0) + 1e-9 and q.mem <= livre.get("mem", math.inf) + 1e-9


def alocar(clientes: list[Cliente], pedidos: list[Pedido], capacidade: dict[str, float], livre: dict[str, float],
           p: Params = Params()) -> list[Pedido]:
    """A ordem em que os pedidos prontos entram neste tick (os que cabem). Piso primeiro (com os vencidos), depois o
    enchimento justo. Muda c.uso e livre como se os pedidos tivessem entrado."""
    por = {c.id: c for c in clientes}
    fila = {c.id: sorted([q for q in pedidos if q.cliente == c.id], key=lambda q: (not q.vencido, -q.rho, q.id)) for c in clientes}
    ativos = [c for c in clientes if fila[c.id]]
    f = piso(len(ativos), p)
    entrou: list[Pedido] = []

    def admitir(q: Pedido) -> None:
        c = por[q.cliente]
        c.uso["cpu"] = c.uso.get("cpu", 0.0) + q.cpu
        c.uso["mem"] = c.uso.get("mem", 0.0) + q.mem
        livre["cpu"] = livre.get("cpu", 0.0) - q.cpu
        if "mem" in livre:
            livre["mem"] -= q.mem
        fila[q.cliente].remove(q)
        entrou.append(q)

    def melhor(cid: str) -> Pedido | None:
        return next((q for q in fila[cid] if _cabe(q, livre)), None)

    # Fase 1: o piso. Quem está abaixo dele (ou tem item vencido) entra primeiro, em ordem de share.
    for c in sorted(ativos, key=lambda c: share(c.uso, capacidade, c.peso)):
        while fila[c.id] and (share(c.uso, capacidade, c.peso) * c.peso < f or (fila[c.id][0].vencido)):
            q = melhor(c.id)
            if q is None or (not q.vencido and share(c.uso, capacidade, c.peso) * c.peso >= f):
                break
            admitir(q)
    # Fase 2: o enchimento. O menor share efetivo (com a dívida), corrigido pelo valor até 1+β.
    valores = sorted(q.valor for q in pedidos if q.valor > 0)
    mediana = valores[len(valores) // 2] if valores else 1.0
    while True:
        candidatos = [(c, q) for c in ativos if (q := melhor(c.id))]
        if not candidatos:
            break

        def chave(cq):
            c, q = cq
            s = share(c.uso, capacidade, c.peso) / max(fator_divida(c, clientes), 1e-9)
            v = min(q.valor / mediana, 1.0) if mediana > 0 else 0.0
            return (s / (1 + p.beta * v), c.id)

        admitir(min(candidatos, key=chave)[1])
    return entrou
