"""O benchmark sintético e determinístico da esteira: tarefas geradas com a verdade conhecida, um autômato da esteira
que as leva do plano à entrega, e as políticas de decisão pontuadas pela moeda única. Sem LLM, sem máquina, em segundos.

É o nível 0,5 do funil: entre o replay dos
casos reais (decisoes_replay.py, só o que aconteceu) e o benchmark com LLM (benchmark.py, horas e dólares). O gerador
sabe o tipo de cada tarefa (sintetico_tipos.py) e, com ele, a ação certa em cada ponto de decisão; a política só vê o
observável. Três réguas: `regra` (o que o código fazia nos casos do DW3), `sombra` (o que o plano propõe) e `oraculo` (lê a
verdade e dá o teto do valor).

A sorte é um número ε = U(blake2b(semente, tarefa, passo, tentativa)): a mesma semente dá o mesmo resultado em qualquer
máquina, e duas políticas que chegam ao mesmo passo da mesma tarefa veem o mesmo ε (números aleatórios comuns). A
comparação entre políticas é pareada por semente.

    cd orchestrator && python3 -m app.sintetico                          a tabela nas misturas de referência
    cd orchestrator && python3 -m app.sintetico --mistura dw3 --tarefas 300 --sementes 5
    cd orchestrator && python3 -m app.sintetico --json

Por tarefa: V = 1[acertou] − US$/2,50 − horas/4 − 3·1[entrega errada] (as constantes do replay). Por decisão: a nota do
replay (certa 0, parcial metade, errada o custo da rodada que veio depois), que diz onde a política erra; o valor diz
quanto custa. A fase 1 roda uma tarefa por vez (sem fila nem clientes: fase 3) com a receita de hoje (o catálogo: fase 2).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import statistics
import sys
from dataclasses import dataclass, field
from typing import Any, Callable

from . import alocacao, decisoes_replay, sintetico_tokens
from .sintetico_tipos import DIFICULDADE, MISTURAS, P_DIFICULDADE, TIPOS, Tipo, certas

_NORMAL = statistics.NormalDist()
SIGMA = 0.5  # a dispersão lognormal de custos e durações

# Medianas calibradas no operador e no DW3 (plano da esteira, seção 1): fix US$ 0,17 a 0,61; Coder Sonnet US$ 6,54 por
# item contra DeepSeek 0,87 a 0,95; rodada de 25 a 50 min; fix de 5 a 27 min nos casos.
CUSTO_USD = {"plan": {"barato": 0.03, "forte": 0.10}, "code": {"barato": 0.15, "forte": 0.90},
             "fix": {"barato": 0.25, "forte": 0.50}, "critique": {"barato": 0.05, "forte": 0.35},
             "medir": {"barato": 0.08, "forte": 0.20}, "replanejar": {"barato": 0.06, "forte": 0.15},
             "conferir": {"barato": 0.04, "forte": 0.10}, "infra": {"barato": 0.0, "forte": 0.0}, "gates": {"barato": 0.0, "forte": 0.0},
             "dividir": {"barato": 0.06, "forte": 0.15}, "mapa": {"barato": 0.05, "forte": 0.12}, "evidencia": {"barato": 0.02, "forte": 0.05},
             "auditoria": {"barato": 0.05, "forte": 0.30}, "descobrir": {"barato": 0.06, "forte": 0.18},
             "explorar": {"barato": 0.02, "forte": 0.05}, "memoria": {"barato": 0.01, "forte": 0.03},
             "gate_turno": {"barato": 0.10, "forte": 0.30}, "conselho": {"barato": 0.03, "forte": 0.12}}
DURACAO_MIN = {"plan": 4.0, "code": 10.0, "fix": 8.0, "critique": 4.0, "medir": 4.0, "replanejar": 4.0, "conferir": 3.0,
               "infra": 3.0, "dividir": 4.0, "gates_fixo": 2.0, "mapa": 6.0, "evidencia": 2.0, "auditoria": 5.0, "descobrir": 5.0,
               "explorar": 3.0, "memoria": 1.0, "gate_turno": 6.0, "conselho": 1.0}
R_MODELO = {"barato": 0.9, "forte": 1.0}          # fator na chance de acerto do Coder e do Fixer
PI_REVISOR = {"barato": 0.2, "forte": 0.02}       # aprovação errada (DeepSeek 6 no DW3, Sonnet 0)
PI_FALSO_BLOQ = {"barato": 0.10, "forte": 0.03}   # bloqueante falso que gasta uma rodada
MODELOS = {"barato": ("barato", "barato"), "forte": ("forte", "forte"), "barato_fix_forte_revisor": ("barato", "forte")}
CRESCIMENTO_FIX = 0.15     # o contexto do Fixer cresce a cada fix (o fix-2 do 186 releu 676K); compactar zera
# O efeito do recomeço na entrega (compactar.py, 14 dias do DW3 até 10/11): por faixa do contexto da rodada anterior, a
# rodada seguinte passou nos gates em 78, 82 e 65 % quando retomou a sessão e em 50, 44 e 35 % quando começou nova (60-120K,
# 120-200K, acima de 200K), e a sessão nova leu o dobro de entrada (14,3M contra 7,0M de mediana). Parte é dificuldade (a
# sessão que estoura é a do item difícil): CAUSAL é a fração da diferença que fica com o recomeço.
CAUSAL = 0.5
Q_SESSAO_NOVA = 1 - CAUSAL * (1 - 0.58)        # 44/78 a 35/65: a sessão nova acerta ~0,58 do que a retomada acerta
Q_CONTEXTO_LONGO = 1 - CAUSAL * (1 - 0.79)     # 65/82: a retomada acima de 200K acerta menos que a de 120-200K
TURNOS_SESSAO_NOVA = 1 + CAUSAL * (2.0 - 1)    # e relê o que a retomada tinha no cache
CONTEXTO_RODADA = 90_000   # o contexto que uma rodada do Fixer soma à sessão (p25 de 109K; a retomada termina perto de 445K)
CONTEXTO_LONGO = 200_000
ETA_CLASSE = 0.15          # a chance de a triagem ler a falha de infra como código (o parado_s de 90 s do 423)
ETA_CLASSE_INVERSA = 0.03  # e a de ler uma falha de código como infra
P_NOTA_GERENTE = 0.25      # a chance de uma nota medida do gerente chegar numa rodada que falhou
P_QUADROS_VAZIOS = 0.5     # a chance de a visão voltar vazia numa tarefa visual (crítica-9 do 421: 4 de 4)
LIVRES_HOJE = 10           # CPUs livres no PC do DW3 com a fila vazia (-j 2 fixo com 10 livres)
PENALIDADE_DIVISAO_ERRADA = (15.0, 0.065)  # minutos e US$ dos #71 e #73: duplicatas no backlog e PR desfeito
P_MAPA_ACERTA_CRITERIO = 0.75  # o mapa do fluxo (vvbuilder#271) acha o teste fora do critério antes do plano
P_EVIDENCIA_VE = 0.8           # a evidência barata antes do gate vê a falha de código que o gate veria
# Os priors das esteiras novas que entram no catálogo (cada um com o caso do DW3 que o motivou; o braço real os troca):
P_AUDITOR_PEGA = 0.6           # o Auditor da prova acha a prova que não mede o critério (421, item 62: a prova forçava a
                               # jogada por um hook; o Revisor tinha aprovado)
P_CRITERIO_NO_PLANO = 0.6      # o critério virando teste no plano acha o teste fora do critério (421: o Coder escreveu o
                               # código e a prova juntos); mais barato que o mapa e menos certeiro
CRITERIO_NO_PLANO_PLAN = 1.5   # e o plano fica mais longo (a tabela frase → teste → fonte)
ESCALAR_APOS = 2               # duas rodadas sem avanço e o fix vai no modelo forte (420, item 28: três fixes no barato
                               # no mesmo menu de troca)
P_FIX_SEM_LIGACAO = 0.15       # a rodada do Fixer que não mexe no que bloqueou (só documenta, reverte ou desiste: o fix-7
                               # e o fix-8 do 421, os 7 pedidos do dono no estudo); com fix_exige_diff, ela vira replano
P_FATOS_JA_MEDIU = 0.5         # o fato do projeto já mediu o que a tarefa precisa medir (06/11: o endereço consultado no
                               # oráculo em 3 passos do 425; o 427 voltou ao fix pelo que o mapa já dava como caído)
GATE_UMA_PASSADA = 0.5        # o gate do item de marco numa passada só, com o cache dos grupos que não mudaram: metade do
                               # tempo nas rodadas depois da primeira (DW3: o marco rodava a suíte inteira sem cache, e
                               # duas passadas nas correções; 9 pedidos do dono no estudo)
P_CACHE_ESCONDE = 0.05         # e o grupo em cache que o diff tocava de lado esconde um defeito que só a suíte veria
P_EXPLORAR_MEDE = 0.5          # a ferramenta explorar do oráculo (entrada -> bytes da RAM) dá ao agente a medida que a
                               # tarefa precisa, na rodada (o 423 mapeou o menu de troca em 3 passos à mão)
P_EXPLORAR_A_TOA = 0.2         # e o agente a chama à toa na tarefa que não precisa medir
P_MEMORIA_SERVE = 0.3          # a prova parecida de um item anterior do projeto traz o teste certo ou a medida (o 62 repetiu
                               # a prova por hook que o 28 já tinha corrigido)
# O gate curto no Stop do Coder (worker ganchos.py, W2 dos aprendizados do Claude Code): os priors até o braço medir.
P_GATE_TURNO_VE = 0.7          # os grupos ligados aos arquivos mudados pegam a falha que os gates pegariam (o resto só a
                               # suíte inteira vê, ou precisa do que os gates preenchem)
GATE_TURNO_MAX = 3             # os bloqueios do gancho por execução (ganchos.TETO_STOP)
# Planner e Coder na mesma sessão (W6): na tarefa fácil e média, o plano sai no modelo do Coder, sem a passagem; o plano
# barato ajuda menos que o do Planner forte. A Anthropic diz que a divisão por tipo de trabalho perde contexto em cada
# passagem; o prior deixa o braço decidir.
PLANO_JUNTO_AJUDA = 0.8        # a fração do plan_ajuda que o plano na sessão do Coder mantém
PLANO_JUNTO_LEITURA = 0.85     # e o código que segue na mesma sessão relê menos (o plano já leu os arquivos)
# Executor barato com conselheiro forte (W7, o advisor do Claude Code): o Fixer fica no modelo do Coder e consulta o
# forte nos pontos de decisão, com a conversa inteira em cache.
R_CONSELHEIRO = 0.97           # entre o barato (0,9) e o forte (1,0) na chance de acerto da rodada
# Os parâmetros do modelo de tokens (sintetico_tokens.py) que reproduzem as medianas de CUSTO_USD; calibrar() os troca
# pelos ajustados nas execuções reais.
PARAM_TOKENS = sintetico_tokens.prior(CUSTO_USD)


# ------------------------------------------------------------------ a sorte com semente

def epsilon(semente: int | str, *chave: Any) -> float:
    """U[0, 1) determinístico em (semente, chave): o mesmo em qualquer máquina e em qualquer ordem de chamada."""
    h = hashlib.blake2b("|".join(map(str, (semente, *chave))).encode(), digest_size=8).digest()
    return int.from_bytes(h, "big") / 2 ** 64


def lognormal(mediana: float, eps: float, sigma: float = SIGMA) -> float:
    return mediana * math.exp(sigma * _NORMAL.inv_cdf(min(max(eps, 1e-9), 1 - 1e-9)))


# ------------------------------------------------------------------ tarefas e receitas

@dataclass(frozen=True)
class Tarefa:
    id: str
    tipo: Tipo
    dificuldade: str = "media"
    cliente: str = "c"
    chegada: float = 0.0


def tarefas(mistura: str | dict[str, float], n: int, semente: int = 0, cliente: str = "c") -> list[Tarefa]:
    """As n tarefas da mistura: só da semente e da posição, nunca da política (é o que torna a sorte comum)."""
    pesos = MISTURAS[mistura] if isinstance(mistura, str) else mistura
    nome = mistura if isinstance(mistura, str) else "mistura"
    total = sum(pesos.values())
    out = []
    for i in range(n):
        e, acc, tipo = epsilon(semente, nome, i, "tipo") * total, 0.0, None
        for z, w in pesos.items():
            acc += w
            if e < acc:
                tipo = TIPOS[z]
                break
        e, acc, dif = epsilon(semente, nome, i, "dificuldade"), 0.0, "media"
        for d, w in P_DIFICULDADE.items():
            acc += w
            if e < acc:
                dif = d
                break
        out.append(Tarefa(f"{nome}-{i}", tipo or TIPOS[next(reversed(pesos))], dif, cliente))
    return out


@dataclass(frozen=True)
class Receita:
    """A forma da esteira (D11). `hoje` é a do DW3 em 05/11: plano sempre, 20 fixes, divisão aos 4, -j 2. As outras
    chaves são as esteiras novas que já existem (esteira_nova.MUDANCAS): mapa do fluxo medido antes do plano (#271),
    evidência barata antes do gate (smoke_antes), Revisor junto dos gates, compactar (#273), bloqueante verificado (#274).
    O catálogo fica em sintetico_receitas.py."""
    nome: str = "hoje"
    plan: bool = True
    max_fixes: int = 20
    rodadas_dividir: int = 4
    c_hoje: int = 2
    compactar: bool = False
    # O limite do compactar em tokens de contexto: a sessão do Fixer começa nova quando a anterior passou dele. O padrão é
    # o de produção (compactar.LIMITE, test_sintetico confere); 0 é a sessão nova a cada rodada (o compactar até 10/11).
    # Sem compactar, a sessão sempre continua.
    compactar_limite: int = 300_000
    verificar_bloqueantes: bool = False
    mapa_fluxo: bool = False
    evidencia_antes: bool = False
    revisor_junto: bool = False
    # As esteiras novas que entram no catálogo com prior (ver P_AUDITOR_PEGA e os seguintes).
    auditar: bool = False            # criterio_auditado
    criterio_plano: bool = False     # criterio_no_plano
    escalar: bool = False            # escalar_modelo
    descobrir: bool = False          # descobrir (o passo discover antes do código, nas tarefas que precisam medir)
    fatos: bool = False              # fatos_projeto
    fix_diff: bool = False           # fix_exige_diff
    uma_passada: bool = False        # gate_uma_passada
    explorador: bool = False         # explorador
    memoria: bool = False            # memoria_itens
    nota_viva: bool = False          # nota_viva
    gate_turno: bool = False         # gate_stop: o Coder corrige a falha dos testes ligados na mesma sessão, antes dos gates
    plano_junto: bool = False        # W6: na tarefa fácil e média, o plano na sessão do Coder, no modelo dele
    conselheiro: bool = False        # W7: o Fixer barato consulta um modelo forte em cada rodada, sem trocar de modelo
    # O US$ de cada passo sai do modelo de tokens e cache (sintetico_tokens.py) em vez do lognormal direto; desligado, o
    # resultado é o de antes, byte a byte.
    tokens: bool = False
    # Os fatores dos mecanismos do trajeto nos tokens de cada passo (sintetico_trajetos.fatores): ((passo, prefixo,
    # leitura, turnos), ...). Vazio, o passo é o de hoje. Só vale com tokens.
    efeitos: tuple = ()


HOJE = Receita()
# O que roda em produção desde 10/11: HOJE é a foto de 05/11 (sem compactar), a base da poda das receitas.
HOJE_PRODUCAO = Receita(nome="producao", compactar=True)
# As correções a mais que o teto dá antes de parar (teto.RODADAS × teto.DIAGNOSTICOS_MAX), aqui para o sintético seguir
# sem o banco: test_sintetico confere que os dois andam juntos.
TETO_EXTRA = 6


# ------------------------------------------------------------------ as políticas

Politica = Callable[[str, dict, dict], str]


def regra(ponto: str, x: dict, verdade: dict) -> str:
    """O que a esteira fazia nos casos do DW3: fix até o teto, divisão pelo número de rodadas sem ler a nota, modelo do
    item em todo passo, aprovar o que o Revisor aprovou, -j 2."""
    if ponto == "triagem":
        return "fix" if x["rodada"] < x["max_fixes"] else "parar"
    if ponto == "dividir":
        return "dividir" if x["rodada"] >= x["rodadas_dividir"] else "nao_dividir"
    if ponto == "modelo":
        return "barato"
    if ponto == "revisao":
        return "aprovar"
    return f"j{x['nucleos_hoje']}"


def sombra(ponto: str, x: dict, verdade: dict) -> str:
    """O que o plano propõe, só pelo observável: a triagem de hoje (triagem.SUGESTAO pela classe; a mesma falha em 3
    rodadas sem nota nova replaneja), a divisão que lê a nota e os mecanismos (vvbuilder#260), o modelo barato no Coder e
    o forte no Revisor, a visão vazia como erro, a curva de núcleos. Ela não sabe pedir medição por falta de medida: é o
    `falta_medir` da fase 3 do plano, e a distância ao oráculo nos tipos Z3 e Z11 é o que ele vale."""
    if ponto == "triagem":
        return sombra_triagem(x)
    if ponto == "dividir":
        return "dividir" if x["rodada"] >= x["rodadas_dividir"] and not x["nota_proibe"] and x["mecanismos"] >= 2 else "nao_dividir"
    if ponto == "modelo":
        return "barato_fix_forte_revisor"
    if ponto == "revisao":
        return "conferir" if x["quadros_vazios"] else "aprovar"
    return f"j{x['nucleos_curva']}_ccache"


def gates_sinteticos(x: dict) -> tuple[dict, list[dict]]:
    """O observável da triagem no formato que o worker devolve (o resultado dos gates e o gate_history), para a sombra
    rodar o triagem.classificar de verdade: o mesmo código decide no simulador e na esteira (o contrato da fase 5)."""
    falha = {"ok": False, "parado": "sem progresso em 90 s", "output": "smoke parado"} if x["classe"] == "parado" \
        else {"ok": False, "output": "tempo esgotado"} if x["classe"] == "tempo" \
        else {"ok": False, "output": "AssertionError: esperado 2, veio 1"}
    r = {"ok": False, "gates": {"build": {"ok": True}, "smoke": falha}}
    n = 3 if x["repetida"] else 1
    historia = [{"iteration": i, "ok": False, "gates": {"smoke": False, "build": True}} for i in range(n)]
    return r, historia


def sombra_triagem(x: dict) -> str:
    from . import projetos, triagem  # importam o grafo e o banco; só aqui, para o benchmark seguir puro

    # No teto, a esteira não para: diagnostica (teto.py), com RODADAS correções a mais por diagnóstico, até
    # DIAGNOSTICOS_MAX. A nota do gerente chega como em qualquer rodada (P_NOTA_GERENTE), sem ajuda garantida.
    if x["rodada"] >= x["max_fixes"] + TETO_EXTRA:
        return "parar"
    r, historia = gates_sinteticos(x)
    return triagem.classificar(r, historia, projetos.POR_TEMPO, nota_nova=bool(x["nota_nova"]))["sugestao"]


def oraculo(ponto: str, x: dict, verdade: dict) -> str:
    return certas(ponto, verdade["tipo"], verdade, x)[0][0]


POLITICAS: dict[str, Politica] = {"regra": regra, "sombra": sombra, "oraculo": oraculo}


# ------------------------------------------------------------------ o autômato de uma tarefa

def _clip(p: float) -> float:
    return min(0.98, max(0.0, p))


def simular_tarefa(t: Tarefa, receita: Receita, politica: Politica, semente: int = 0) -> dict[str, Any]:
    """Leva a tarefa do plano à entrega (ou à parada) com a receita e a política, e devolve o resultado, o gasto, as
    rodadas e cada decisão com a sua nota (a do replay, com o custo da rodada que veio depois)."""
    tipo, dif = t.tipo, DIFICULDADE[t.dificuldade]
    verdade: dict[str, Any] = {"tipo": tipo, "mediu": False, "nota": False, "infra": False, "oculto": False}
    gasto = {"usd": 0.0, "min": 0.0}
    acc = {"usd": 0.0, "min": 0.0}
    decisoes: list[dict] = []
    contagem: dict[str, int] = {}

    def eps(*chave: Any) -> float:
        return epsilon(semente, t.id, *chave)

    # A sessão do Fixer: a rodada em que começou, o contexto que já leva e se a rodada atual começou nova.
    sessao = {"inicio": 0, "contexto": 0, "nova": False}

    def rodada_fix() -> float:
        """Abre a rodada do Fixer na sessão (continua ou começa nova) e devolve o fator na chance de acerto."""
        longo = sessao["contexto"] > CONTEXTO_LONGO
        sessao["nova"] = receita.compactar and sessao["contexto"] > receita.compactar_limite
        if sessao["nova"]:
            sessao["inicio"], sessao["contexto"] = contagem.get("fix", 0), 0
        sessao["contexto"] += CONTEXTO_RODADA
        return Q_SESSAO_NOVA if sessao["nova"] else Q_CONTEXTO_LONGO if longo else 1.0

    passos: list[dict] = []  # a trilha: o que a tarefa pediu à máquina, para a camada global (sintetico_clientes.py)

    def passo(nome: str, modelo: str, minutos: float | None = None, gates: tuple | None = None) -> None:
        k = contagem[nome] = contagem.get(nome, 0) + 1
        tok = None
        if receita.tokens and (nome, modelo) in PARAM_TOKENS:
            # A mesma sorte do US$ vira o fator dos turnos: as duas contas veem o mesmo passo sorteado.
            param = PARAM_TOKENS[(nome, modelo)]
            if f := next((e for e in receita.efeitos if e[0] == nome), None):
                param = {**param, "prefixo": param["prefixo"] * f[1], "leitura": param["leitura"] * f[2], "turnos": param["turnos"] * f[3]}
            fator = TURNOS_SESSAO_NOVA if nome == "fix" and sessao["nova"] else 1.0
            tok = sintetico_tokens.passo(param, modelo, fator * lognormal(1.0, eps(nome, k, "usd")), k - sessao["inicio"] if nome == "fix" else 1)
            usd = tok["usd"]
        else:
            usd = lognormal(CUSTO_USD[nome][modelo], eps(nome, k, "usd")) if CUSTO_USD[nome][modelo] else 0.0
            if nome == "fix":
                usd *= (1 + CRESCIMENTO_FIX * (k - sessao["inicio"] - 1)) * (TURNOS_SESSAO_NOVA if sessao["nova"] else 1.0)
        mins = minutos if minutos is not None else lognormal(DURACAO_MIN[nome], eps(nome, k, "min"))
        for d, v in (("usd", usd), ("min", mins)):
            gasto[d] += v
            acc[d] += v
        passos.append({"passo": nome, "min": round(mins, 3), "usd": round(usd, 4), "gates": gates, **({"tokens": tok} if tok else {})})

    def fechar_decisao(errada: bool = False) -> None:
        if decisoes:
            d = decisoes[-1]
            d["custo"] = {"usd": round(acc["usd"], 4), "minutos": round(acc["min"], 2)}
            d["errada"] = errada
            d["nota"], d["valor"] = decisoes_replay.nota(d["escolha"], d)
        acc["usd"] = acc["min"] = 0.0

    def decidir(ponto: str, x: dict) -> str:
        fechar_decisao()
        escolha = politica(ponto, x, verdade)
        c, p = certas(ponto, tipo, verdade, x)
        d = {"ponto": ponto, "escolha": escolha, "certas": c, "parciais": p, "x": x}
        if ponto == "triagem":  # o observável que a esteira real grava em decisoes.contexto (sintetico_real.py compara)
            d["observado"] = {k: x[k] for k in ("rodada", "max_fixes", "classe", "repetida", "nota_nova")}
        decisoes.append(d)
        return escolha

    # O modelo e o plano.
    m_code, m_rev = MODELOS[decidir("modelo", {"tipo_observado": tipo.id if tipo.visual or tipo.id == "Z1" else "?",
                                                "visual": tipo.visual})]
    junto = receita.plan and receita.plano_junto and t.dificuldade != "dificil"
    if junto:
        passo("plan", m_code)
    elif receita.plan:
        passo("plan", "forte")
        if receita.criterio_plano:
            # a tabela do critério alonga o plano; o custo extra entra como um passo próprio, para a trilha mostrar
            passo("mapa", "barato", minutos=DURACAO_MIN["plan"] * (CRITERIO_NO_PLANO_PLAN - 1))
            if tipo.teste_errado and eps("criterio_plano") < P_CRITERIO_NO_PLANO:
                verdade["nota"] = True
    if receita.memoria:
        passo("memoria", "barato")
        if (tipo.teste_errado or tipo.precisa_medir) and eps("memoria") < P_MEMORIA_SERVE:
            verdade["nota" if tipo.teste_errado else "mediu"] = True
    if receita.fatos and tipo.precisa_medir and eps("fatos") < P_FATOS_JA_MEDIU:
        verdade["mediu"] = True
    if receita.descobrir and tipo.precisa_medir and not verdade["mediu"]:
        passo("descobrir", "forte")
        verdade["mediu"] = True
    if receita.mapa_fluxo:
        passo("mapa", "forte")
        verdade["mediu"] = True
        if tipo.teste_errado and eps("mapa") < P_MAPA_ACERTA_CRITERIO:
            verdade["nota"] = True
    ajuda = tipo.plan_ajuda * (PLANO_JUNTO_AJUDA if junto else 1.0)
    q_code = _clip(tipo.q_code * dif * R_MODELO[m_code] * ((1 + ajuda) if receita.plan else 1.0))
    passo("code", m_code, minutos=DURACAO_MIN["code"] * PLANO_JUNTO_LEITURA if junto else None)
    correto = eps("code") < q_code
    if receita.gate_turno:
        # o gancho Stop roda os grupos ligados e devolve a falha: a correção sai no turno do Coder, com o cache quente,
        # mais barata que uma rodada do Fixer e sem a volta pelos gates
        for k in range(GATE_TURNO_MAX):
            if correto or eps("gate_turno_ve", k) >= P_GATE_TURNO_VE:
                break
            passo("gate_turno", m_code)
            q = tipo.q_fix * dif * R_MODELO[m_code] * (tipo.g_medir if tipo.precisa_medir and not verdade["mediu"] else 1.0)
            correto = not (tipo.teste_errado and not verdade["nota"]) and eps("gate_turno", k) < _clip(q)
    q_fix = tipo.q_fix
    rho = tipo.rho
    n_gates = n_fixes = seguidas = 0
    dividido = entregue = backlog_sujo = False
    infra_em: list[int] = []
    p_infra = tipo.p_infra
    nucleos = receita.c_hoje
    ccache = False
    g = tipo.gates

    while True:
        # Os gates: a primeira rodada do job builda do zero (fria); as outras acham a pasta (quente).
        if n_gates == 0:
            curva = alocacao.nucleos(g.s_frio, g.p_frio, 1.0, 0.0, LIVRES_HOJE, c_eff=g.c_eff)
            r = decidir("recursos", {"nucleos_hoje": receita.c_hoje, "nucleos_curva": min(curva, 4), "nucleos_certos": min(curva, 4),
                                     "livres": LIVRES_HOJE, "cache": "frio"})
            nucleos, ccache = int(r.split("_")[0][1:]), r.endswith("_ccache")
        passaria = correto and (not tipo.teste_errado or verdade["nota"])
        if receita.evidencia_antes and n_gates > 0:
            passo("evidencia", "barato")
        if receita.evidencia_antes and n_gates > 0 and not passaria and eps("evidencia", n_gates) < P_EVIDENCIA_VE:
            verdade["infra"] = False  # a evidência viu a falha: o gate não roda
        else:
            s, p = (g.s_frio, g.p_frio * (0.75 if ccache else 1.0)) if n_gates == 0 else (g.s_quente, g.p_quente)
            corte = GATE_UMA_PASSADA if receita.uma_passada and tipo.marco and n_gates > 0 else 0.0
            passo("gates", "barato", minutos=DURACAO_MIN["gates_fixo"] + alocacao.tempo(s, p, nucleos, g.c_eff) * (1 - corte),
                  gates=(s, p, g.c_eff, nucleos))
            n_gates += 1
            verdade["infra"] = eps("infra", n_gates) < p_infra
            if verdade["infra"]:
                infra_em.append(n_gates)
            if receita.revisor_junto:
                passo("critique", m_rev, minutos=0.0)  # roda em paralelo com os gates: gasta o token, não o relógio
        ok = not verdade["infra"] and passaria
        for d in decisoes:  # o observável da recompensa imediata: os gates seguintes à decisão passaram?
            d.setdefault("gates_seguintes", ok)
        if not ok:
            seguidas = 0 if verdade["infra"] else seguidas + 1
            if eps("nota", n_gates) < P_NOTA_GERENTE:
                verdade["nota"], nota_nova = True, True
            else:
                nota_nova = False
            classe = "parado" if verdade["infra"] else "codigo"
            if eps("classe", n_gates) < (ETA_CLASSE if verdade["infra"] else ETA_CLASSE_INVERSA):
                classe = "codigo" if classe == "parado" else "parado"
            x = {"rodada": n_fixes, "max_fixes": receita.max_fixes, "rodadas_dividir": receita.rodadas_dividir,
                 "repetida": seguidas >= 3, "nota_nova": nota_nova, "classe": classe, "mediu": verdade["mediu"],
                 "nota_proibe": tipo.nota_proibe, "mecanismos": tipo.n_div if eps("mecanismos") >= ETA_CLASSE else 1,
                 "cache": "quente"}
            if n_fixes >= 2 and not dividido and decidir("dividir", x) == "dividir":
                passo("dividir", "forte")
                dividido = True
                if tipo.n_div > 1:
                    q_fix, rho = _clip(q_fix * 1.8), 0.95
                else:
                    gasto["min"] += PENALIDADE_DIVISAO_ERRADA[0]
                    gasto["usd"] += PENALIDADE_DIVISAO_ERRADA[1]
                    acc["min"] += PENALIDADE_DIVISAO_ERRADA[0]
                    backlog_sujo = True
            a = decidir("triagem", x)
            if a == "parar" or n_fixes > receita.max_fixes + TETO_EXTRA:
                break
            if a == "corrigir_infra":
                passo("infra", "barato")
                p_infra = 0.0
                continue
            if a == "medir":
                passo("medir", m_code)
                verdade["mediu"] = True
            elif a == "replanejar":
                passo("replanejar", "forte")
                verdade["nota"] = True
                seguidas = 0  # o critério mudou: a falha seguinte é outra
            n_fixes += 1
            m_fix = "forte" if receita.escalar and seguidas >= ESCALAR_APOS else m_code
            q_sessao = rodada_fix()
            passo("fix", m_fix)
            conselho = receita.conselheiro and m_fix == "barato"
            if conselho:
                passo("conselho", "forte")
            if receita.explorador and (tipo.precisa_medir and not verdade["mediu"] or eps("explorar_toa", n_fixes) < P_EXPLORAR_A_TOA):
                passo("explorar", m_fix)
                if tipo.precisa_medir and eps("explorar", n_fixes) < P_EXPLORAR_MEDE:
                    verdade["mediu"] = True
            q = q_fix * dif * (R_CONSELHEIRO if conselho else R_MODELO[m_fix]) * rho ** (n_fixes - 1) * q_sessao
            if tipo.precisa_medir and not verdade["mediu"]:
                q *= tipo.g_medir
            if tipo.teste_errado and not verdade["nota"]:
                q = 0.0
            correto = correto or eps("fix", n_fixes) < _clip(q)
            if (receita.fix_diff and not correto and not verdade.get("replanejou")
                    and eps("fix_vazio", n_fixes) < P_FIX_SEM_LIGACAO / max(1e-9, 1 - _clip(q))):
                # a rodada falhou sem mexer no que bloqueou (a parte de q_fix que já era desperdício): com a esteira, o
                # Planner replaneja e o Fixer corrige de novo, uma vez por tarefa; a de hoje fica igual
                verdade["replanejou"] = True
                passo("replanejar", "forte")
                passo("fix", m_fix)
                correto = eps("fix_replanejado", n_fixes) < _clip(q)
            if receita.nota_viva and not correto and eps("nota", n_gates) >= P_NOTA_GERENTE \
                    and eps("nota_viva", n_fixes) < P_NOTA_GERENTE and (tipo.teste_errado or tipo.precisa_medir):
                # a nota do gerente chega durante a rodada (a de hoje só chega na falha seguinte): a sessão viva para,
                # lê a nota e continua; a rodada sai pela metade a mais
                verdade["nota" if tipo.teste_errado else "mediu"] = True
                passo("fix", m_fix, minutos=DURACAO_MIN["fix"] / 2)
                q = q_fix * dif * R_MODELO[m_fix] * rho ** (n_fixes - 1) * q_sessao * (tipo.g_medir if tipo.precisa_medir and not verdade["mediu"] else 1)
                correto = eps("fix_nota_viva", n_fixes) < _clip(q)
            continue
        # Passou nos gates: o defeito oculto, a revisão e a entrega.
        verdade["oculto"] = eps("oculto", n_fixes) < tipo.p_oculto + (P_CACHE_ESCONDE if receita.uma_passada and tipo.marco else 0.0)
        quadros_vazios = tipo.visual and eps("quadros", n_fixes) < P_QUADROS_VAZIOS
        a = decidir("revisao", {"rodada": n_fixes, "quadros_vazios": quadros_vazios, "visual": tipo.visual})
        pego = False
        if a == "conferir":
            passo("conferir", "forte")
            pego = verdade["oculto"]
        if not receita.revisor_junto:
            passo("critique", m_rev)
        if not pego and verdade["oculto"]:
            pego = not quadros_vazios and eps("revisor", n_fixes) >= PI_REVISOR[m_rev]
        if receita.auditar and not pego:
            passo("auditoria", "forte")
            pego = verdade["oculto"] and eps("auditor", n_fixes) < P_AUDITOR_PEGA
        falso = (not verdade["oculto"]) and eps("falso_bloq", n_fixes) < PI_FALSO_BLOQ[m_rev] * (0.5 if receita.verificar_bloqueantes else 1.0)
        if pego or falso:
            n_fixes += 1
            passo("fix", m_code)
            if pego and eps("fix", n_fixes) < 0.8:
                verdade["oculto"] = False
            continue
        entregue = True
        break

    errada = entregue and verdade["oculto"]
    fechar_decisao(errada=errada)
    acertou = entregue and not verdade["oculto"]
    for d in decisoes:  # sem gate depois (a revisão, a parada): a entrega é o gate que veio
        d.setdefault("gates_seguintes", acertou)
    resultado = "acertou" if acertou else "entrega_errada" if errada else "barrada" if correto else "nao_corrigiu"
    horas = gasto["min"] / 60
    valor = (1.0 if acertou else 0.0) - gasto["usd"] * decisoes_replay.LAMBDA_USD - horas * decisoes_replay.LAMBDA_H \
        - (decisoes_replay.LAMBDA_ERRADA if errada else 0.0)
    return {"id": t.id, "tipo": tipo.id, "dificuldade": t.dificuldade, "resultado": resultado, "usd": round(gasto["usd"], 4),
            "minutos": round(gasto["min"], 1), "rodadas": n_fixes, "gates": n_gates, "backlog_sujo": backlog_sujo, "infra_em": infra_em,
            "acertou": acertou, "errada": errada, "valor": round(valor, 4), "passos": passos,
            "decisoes": [{k: v for k, v in d.items() if k != "x"} for d in decisoes]}


# ------------------------------------------------------------------ rodar e agregar

def agregar(resultados: list[dict]) -> dict[str, Any]:
    n = max(1, len(resultados))
    por_tipo: dict[str, list[float]] = {}
    acerto_tipo: dict[str, list[int]] = {}
    pontos: dict[str, dict] = {}
    for r in resultados:
        por_tipo.setdefault(r["tipo"], []).append(r["valor"])
        acerto_tipo.setdefault(r["tipo"], []).append(int(r["resultado"] == "acertou"))
        for d in r["decisoes"]:
            p = pontos.setdefault(d["ponto"], {"n": 0, "certa": 0, "parcial": 0, "errada": 0, "perda": 0.0})
            p["n"] += 1
            p[d["nota"]] += 1
            p["perda"] = round(p["perda"] - d["valor"], 4)
    for p in pontos.values():
        p["acerto"] = round((p["certa"] + 0.5 * p["parcial"]) / max(1, p["n"]), 3)
    return {"tarefas": len(resultados), "valor": round(sum(r["valor"] for r in resultados) / n, 4),
            "acertou": round(sum(r["resultado"] == "acertou" for r in resultados) / n, 3),
            "entrega_errada": round(sum(r["resultado"] == "entrega_errada" for r in resultados) / n, 3),
            "usd": round(sum(r["usd"] for r in resultados) / n, 3), "horas": round(sum(r["minutos"] for r in resultados) / n / 60, 2),
            "rodadas_mediana": statistics.median(r["rodadas"] for r in resultados) if resultados else 0,
            "usd_em_fix": _fracao_fix(resultados),
            "por_tipo": {z: round(sum(v) / len(v), 4) for z, v in sorted(por_tipo.items())},
            "acerto_por_tipo": {z: round(sum(v) / len(v), 3) for z, v in sorted(acerto_tipo.items())},
            "n_por_tipo": {z: len(v) for z, v in sorted(por_tipo.items())}, "pontos": pontos}


def _fracao_fix(resultados: list[dict]) -> float:
    """A fração do gasto que foi correção, pela conta das medianas (o DW3 real: 44 %)."""
    total = sum(r["usd"] for r in resultados)
    fix = sum(min(r["usd"], r["rodadas"] * CUSTO_USD["fix"]["barato"]) for r in resultados)
    return round(fix / total, 3) if total else 0.0


def rodar(mistura: str = "dw3", n: int = 200, sementes: int = 3, receita: Receita = HOJE,
          politicas: dict[str, Politica] | None = None) -> dict[str, Any]:
    """Cada política nas mesmas tarefas e sementes; a diferença para a regra é pareada por semente."""
    politicas = politicas or POLITICAS
    por_pol: dict[str, list[dict]] = {k: [] for k in politicas}
    por_semente: dict[str, list[float]] = {k: [] for k in politicas}
    for s in range(sementes):
        lote = tarefas(mistura, n, s)
        for nome, pol in politicas.items():
            rs = [simular_tarefa(t, receita, pol, s) for t in lote]
            por_pol[nome].extend(rs)
            por_semente[nome].append(sum(r["valor"] for r in rs) / max(1, n))
    out = {"mistura": mistura, "receita": receita.nome, "tarefas": n, "sementes": sementes, "politicas": {}}
    base = por_semente.get("regra")
    for nome in politicas:
        a = agregar(por_pol[nome])
        if base and nome != "regra":
            d = [x - y for x, y in zip(por_semente[nome], base)]
            a["delta_vs_regra"] = round(sum(d) / len(d), 4)
            a["delta_erro_padrao"] = round(statistics.stdev(d) / math.sqrt(len(d)), 4) if len(d) > 1 else None
        out["politicas"][nome] = a
    return out


def tabela(r: dict[str, Any]) -> str:
    linhas = [f"\n{r['mistura']} (receita {r['receita']}, {r['tarefas']} tarefas × {r['sementes']} sementes)",
              f"  {'política':<9} {'valor':>7} {'Δ regra':>9} {'acertou':>8} {'errada':>7} {'US$':>6} {'horas':>6} {'rodadas':>8} {'$ em fix':>9}"]
    for nome, a in r["politicas"].items():
        delta = f"{a['delta_vs_regra']:+.3f}" if "delta_vs_regra" in a else "—"
        linhas.append(f"  {nome:<9} {a['valor']:>7.3f} {delta:>9} {a['acertou']:>8.2f} {a['entrega_errada']:>7.2f} "
                      f"{a['usd']:>6.2f} {a['horas']:>6.2f} {a['rodadas_mediana']:>8} {a['usd_em_fix']:>9.2f}")
    tipos = sorted({z for a in r["politicas"].values() for z in a["por_tipo"]}, key=lambda z: int(z[1:]))
    linhas.append("  por tipo: " + "  ".join(f"{z:>6}" for z in tipos))
    for nome, a in r["politicas"].items():
        linhas.append(f"  {nome:<9} " + "  ".join(f"{a['por_tipo'].get(z, 0):>6.2f}" for z in tipos))
    linhas.append("  acerto por ponto (certa + ½ parcial) e perda (0 é o máximo):")
    pontos = sorted({p for a in r["politicas"].values() for p in a["pontos"]})
    for nome, a in r["politicas"].items():
        linhas.append(f"  {nome:<9} " + "  ".join(f"{p} {a['pontos'][p]['acerto']:.2f}/{a['pontos'][p]['perda']:.1f}" for p in pontos if p in a["pontos"]))
    return "\n".join(linhas)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="benchmark sintético e determinístico da esteira")
    ap.add_argument("--mistura", choices=sorted(MISTURAS), help="só uma mistura (padrão: todas)")
    ap.add_argument("--tarefas", type=int, default=200)
    ap.add_argument("--sementes", type=int, default=3)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    rs = [rodar(m, a.tarefas, a.sementes) for m in ([a.mistura] if a.mistura else sorted(MISTURAS))]
    print(json.dumps(rs, ensure_ascii=False, indent=1) if a.json else "\n".join(tabela(r) for r in rs))
    return 0


if __name__ == "__main__":
    sys.exit(main())
