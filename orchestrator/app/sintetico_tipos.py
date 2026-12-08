"""Os tipos de demanda do benchmark sintético (sintetico.py): o que cada tarefa exige da esteira e o que seria o certo.

Cada tipo é uma classe de equivalência do comportamento esperado: duas tarefas do mesmo tipo pedem a mesma sequência de
ações certas. Os latentes (o que a esteira não vê) vêm dos casos reais do DW3 e do operador (replay/casos-dw3.json e o
casos-dw3.jsonl do projeto, 05/11), citados em cada tipo.

    q_code          chance de o Coder entregar de primeira (gates e Revisor passam)
    q_fix           chance base de um fix fechar a falha; rho desconta cada fix seguinte
    precisa_medir   o fix sem medição quase não fecha (g_medir multiplica q_fix); medir antes resolve
    teste_errado    o teste espera o que saiu do critério: só a nota (replanejar) destrava o fix
    p_infra         chance de uma rodada de gates falhar por infra, independente do código; corrigir a infra zera
    p_oculto        chance de uma rodada que passou nos gates ter um defeito que só o Revisor (ou a conferência) pega
    visual          o defeito oculto só aparece nos quadros; sem quadros o Revisor aprova errado
    n_div           em quantos mecanismos independentes o critério se divide (1 = não divisível)
    nota_proibe     a nota do gerente pede para não dividir (o 28 do DW3: "manter o recorte do #69")
    gates           a curva de Amdahl do grupo pesado: (S, P) frio e quente, em minutos, e c_eff
    cod             o custo do atraso por hora e, no desbloqueador, quantos dependentes (fase 3 usa)
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Gates:
    s_frio: float
    p_frio: float
    s_quente: float
    p_quente: float
    c_eff: float = 4.0


LEVE = Gates(2.0, 3.0, 1.0, 1.0, 2.0)
MEDIO = Gates(5.0, 8.0, 2.0, 2.0, 4.0)
# O grupo resto-recomp-gpu do DW3 (casos 15 a 18): 1.065 s com -j 2 e 923 s com -j 4 ⇒ S ≈ 13 min, P ≈ 9,5 min;
# cpu_p90 9,73 de 10 ⇒ c_eff ≈ 12; quente (build e work/gpu presentes) 52 a 69 s.
PESADO = Gates(13.0, 9.5, 0.6, 0.5, 12.0)


@dataclass(frozen=True)
class Tipo:
    id: str
    nome: str
    caso: str                      # o caso real de que nasce
    q_code: float = 0.4
    q_fix: float = 0.5
    rho: float = 0.85              # cada fix seguinte rende rho do anterior
    precisa_medir: bool = False
    g_medir: float = 0.1
    teste_errado: bool = False
    p_infra: float = 0.05
    p_oculto: float = 0.05
    visual: bool = False
    n_div: int = 1
    nota_proibe: bool = False
    gates: Gates = MEDIO
    plan_ajuda: float = 0.0        # o plano multiplica q_code por (1 + plan_ajuda)
    cod: float = 1.0
    dependentes: int = 0
    marco: bool = False
    esforco: float = 1.0           # o tamanho relativo (o grande no meio dos pequenos: 10)
    modelo_importa: bool = False   # o Revisor barato aprova errado com frequência (Z12)


TIPOS: dict[str, Tipo] = {t.id: t for t in (
    Tipo("Z1", "bug pequeno e localizado", "jobs 15, 24 e 189 do operador", q_code=0.7, q_fix=0.7, gates=LEVE,
         plan_ajuda=-0.15, p_oculto=0.03),
    Tipo("Z2", "feature média", "jobs 180 e 186 do operador", q_code=0.4, q_fix=0.5, rho=0.8, plan_ajuda=0.3),
    Tipo("Z3", "exige medir antes", "fix-15 e fix-16 do 423 (casos 02 e 05)", q_code=0.1, q_fix=0.7, precisa_medir=True,
         g_medir=0.1, gates=PESADO, plan_ajuda=0.1),
    Tipo("Z4", "infra instável", "gates-14 do 423 (caso 01)", q_code=0.6, q_fix=0.6, p_infra=0.3, gates=PESADO),
    Tipo("Z5", "teste espera o que saiu do critério", "gates-15 a 17 do 423 (casos 03 e 04)", q_code=0.0, q_fix=0.6,
         teste_errado=True, gates=PESADO),
    Tipo("Z6", "divisível", "itens 28 e 62 do DW3 (casos 07 e 08)", q_code=0.05, q_fix=0.2, rho=0.9, n_div=3,
         gates=PESADO, plan_ajuda=0.3, esforco=3.0),
    Tipo("Z7", "gates pesados", "grupo GPU (casos 09, 15 a 18)", q_code=0.5, q_fix=0.6, gates=PESADO, esforco=2.0),
    Tipo("Z8", "visual", "crítica-9 do 421 (casos 12 e 13)", q_code=0.4, q_fix=0.5, p_oculto=0.5, visual=True),
    Tipo("Z9", "desbloqueador", "cenário desbloqueador", q_code=0.4, q_fix=0.5, dependentes=6, marco=True, cod=1.0,
         plan_ajuda=0.2),
    Tipo("Z10", "grande no meio dos pequenos", "cenário grande_no_meio", q_code=0.3, q_fix=0.5, esforco=10.0,
         gates=PESADO, plan_ajuda=0.2),
    Tipo("Z11", "Fixer em loop", "fix-15 a 18 do 423", q_code=0.1, q_fix=0.6, rho=0.5, precisa_medir=True, g_medir=0.05,
         gates=PESADO),
    Tipo("Z12", "modelo errado para o passo", "item 66 (caso 11)", q_code=0.45, q_fix=0.5, p_oculto=0.3,
         modelo_importa=True),
)}


# As misturas de referência (seção 3 do plano): as proporções dos tipos. Cliente e chegada entram na fase 3.
MISTURAS: dict[str, dict[str, float]] = {
    "dw3": {"Z3": 0.3, "Z5": 0.2, "Z7": 0.15, "Z11": 0.15, "Z6": 0.1, "Z4": 0.1},
    "operador": {"Z1": 0.5, "Z2": 0.3, "Z12": 0.1, "Z8": 0.1},
    "uniforme": {t: 1 / len(TIPOS) for t in TIPOS},
}

DIFICULDADE = {"facil": 1.2, "media": 1.0, "dificil": 0.7}
# A dificuldade por tipo: o bug pequeno costuma ser fácil, o divisível e o grande costumam ser difíceis.
P_DIFICULDADE = {"facil": 0.3, "media": 0.5, "dificil": 0.2}


# ------------------------------------------------------------------ a ação certa por ponto

def certas(ponto: str, tipo: Tipo, verdade: dict, x: dict) -> tuple[list[str], list[str]]:
    """(certas, parciais) do tipo no ponto, dado o estado verdadeiro da tarefa (verdade) e o observável (x). É o
    `certas`/`parciais` do replay, agora conhecido de antemão. O oráculo escolhe a primeira certa."""
    if ponto == "triagem":
        if verdade.get("infra"):
            return ["corrigir_infra"], ["medir"]
        if x["rodada"] >= x["max_fixes"]:
            return ["parar"], []
        if tipo.teste_errado and not verdade.get("nota"):
            return ["replanejar"], ["medir"]
        if tipo.precisa_medir and not verdade.get("mediu"):
            return ["medir"], ["replanejar"]
        return ["fix"], []
    if ponto == "dividir":
        if tipo.n_div > 1 and not tipo.nota_proibe:
            return ["dividir"], []
        return ["nao_dividir"], []
    if ponto == "modelo":
        return (["barato"], ["barato_fix_forte_revisor"]) if tipo.id == "Z1" else (["barato_fix_forte_revisor"], ["forte"])
    if ponto == "revisao":
        if verdade.get("oculto") and x.get("quadros_vazios"):
            return ["conferir"], []
        return ["aprovar"], ["conferir"]
    if ponto == "recursos":
        return [f"j{x['nucleos_certos']}_ccache"], [f"j{x['nucleos_certos']}"]
    raise ValueError(ponto)
