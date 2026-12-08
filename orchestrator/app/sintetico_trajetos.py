"""Os trajetos da esteira: a forma (as receitas de D11) e o que cada passo recebe (os mecanismos do orquestrador
token-eficiente) como uma escolha só, com a fonte de cada padrão e o ranking por tipo de tarefa no benchmark sintético.

Uma esteira mal montada gasta mais token que qualquer prompt inchado, e o mapa, o filtro e o índice só valem dentro de
uma forma. Por isso o trajeto junta as duas coisas:

    forma       os campos da sintetico.Receita: plano ou não, fixes, divisão, evidência antes, revisor junto...
    mecanismos  os do orquestrador (mecanismos.py) que mudam os tokens do passo: orçamento D13, filtro de saída,
                ferramentas por evidência, índice, protocolo, sessão nova por classe
    fonte       o padrão publicado de que o trajeto vem (Agentless, Reflexion, ADaPT, SWE-agent, MetaGPT...)

O efeito de cada mecanismo nos tokens (EFEITOS) é o fator no prefixo, na leitura por turno e nos turnos do passo, com a
origem dita: "prior" é uma hipótese conservadora, com a fonte; "medido" vem do replay do próprio registro (calibrar:
o D13 em sombra, o replay do índice, a conta do filtro no resultado dos passos). Nada aqui inventa número sem dizer.

O ranking usa o motor das receitas (sintetico_receitas.rodar, com tokens): a poda por não regressão contra hoje, a
melhor por tipo e a uma-para-tudo. O trajeto de um projeto é o melhor na mistura de tipos dele; os candidatos que
passam viram braços da campanha (contexto/bracos.py), só com o que a rodada sabe ligar (os mecanismos e o plano).

    GET /api/esteira/trajetos?mistura=dw3[&calibrado=1]
    cd orchestrator && python3 -m app.sintetico_trajetos --mistura dw3
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, replace
from typing import Any

from fastapi import APIRouter

from . import sintetico as sn
from . import sintetico_receitas as sr
from .sintetico_tipos import MISTURAS

router = APIRouter()

PASSOS_CONTEXTO = ("plan", "code", "fix", "critique")


@dataclass(frozen=True)
class Efeito:
    prefixo: float = 1.0   # fator no prefixo do passo (o que vai em todo turno)
    leitura: float = 1.0   # fator na leitura nova por turno (saídas de ferramenta, arquivos)
    turnos: float = 1.0    # fator nos turnos
    passos: tuple[str, ...] = PASSOS_CONTEXTO
    origem: str = "prior"
    fonte: str = ""


# Priores conservadores: menores que o que a fonte reporta, porque a fonte mede o caso favorável. calibrar() troca pelo
# medido quando o registro tem dado.
EFEITOS: dict[str, Efeito] = {
    "orcamento": Efeito(prefixo=0.9, fonte="TokenEconomizer (o mapa fixo encarece em 15 de 30); D13 em sombra mede o poupado"),
    "filtro_saida": Efeito(leitura=0.9, passos=("code", "fix"), fonte="Codex (corte em 10K tokens); Anthropic, Code execution with MCP"),
    "ferramentas_evidencia": Efeito(prefixo=0.95, fonte="benchmark de agentes do VVPost (12 de 56 usadas); sem ferramentas por passo +19%"),
    "indice": Efeito(turnos=0.95, passos=("plan", "code"), fonte="Aider repo map; Agentless (localizar antes de reparar)"),
    "protocolo": Efeito(prefixo=0.97, passos=("code", "fix"), fonte="MetaGPT (mensagem estruturada), Agora (protocolo para o repetido)"),
    "sessao_por_classe": Efeito(leitura=0.9, passos=("fix",), fonte="LLMs Get Lost in Multi-Turn; compactar"),
}


@dataclass(frozen=True)
class Trajeto:
    nome: str
    forma: dict[str, Any]
    mecanismos: tuple[str, ...]
    fonte: str


TRAJETOS: tuple[Trajeto, ...] = (
    Trajeto("hoje", {}, (), "a esteira do DW3 em 05/11"),
    Trajeto("contexto_minimo", {}, ("orcamento", "filtro_saida", "ferramentas_evidencia", "protocolo"),
            "as sete leis do token (plano do orquestrador, seção 3)"),
    Trajeto("agentless", {"plan": False, "max_fixes": 4}, ("indice", "filtro_saida"),
            "Agentless (Xia et al., 2024): localizar, reparar e validar, sem laço longo de agente"),
    Trajeto("plano_e_indice", {}, ("indice", "protocolo"), "Plan-and-Solve (Wang et al., 2023) com a localização do índice"),
    Trajeto("verificar_no_laco", {"evidencia_antes": True}, ("filtro_saida",),
            "SWE-agent ACI (Yang et al., 2024) e CodeAct: o agente vê a evidência barata antes do gate"),
    Trajeto("reflexao_curta", {"compactar": True}, ("sessao_por_classe", "protocolo"),
            "Reflexion (Shinn et al., 2023): a lição da rodada passa como pacote, a conversa longa não"),
    Trajeto("revisor_portao", {"revisor_junto": True, "verificar_bloqueantes": True}, ("protocolo",),
            "MetaGPT e ChatDev: o revisor como portão, com o bloqueante verificado"),
    Trajeto("dividir_quando_precisa", {"rodadas_dividir": 2}, ("indice",), "ADaPT (Prasad et al., 2023): decompor só quando falha"),
    Trajeto("medir_antes", {"mapa_fluxo": True, "evidencia_antes": True, "compactar": True}, ("orcamento", "filtro_saida"),
            "a esteira orgânica do DW3: medir o fluxo antes do plano"),
    Trajeto("tudo", {"mapa_fluxo": True, "evidencia_antes": True, "revisor_junto": True, "compactar": True, "verificar_bloqueantes": True},
            tuple(EFEITOS), "todas as formas e todos os mecanismos juntos"),
)


def receita(t: Trajeto, efeitos: dict[str, Efeito] | None = None) -> sn.Receita:
    return replace(sn.HOJE, nome=t.nome, tokens=True, **t.forma, efeitos=fatores(t.mecanismos, efeitos))


def fatores(mecanismos: tuple[str, ...], efeitos: dict[str, Efeito] | None = None) -> tuple:
    """Por passo, o produto dos fatores dos mecanismos: ((passo, prefixo, leitura, turnos), ...), estável e imutável."""
    efeitos = efeitos or EFEITOS
    out = []
    for p in PASSOS_CONTEXTO:
        f = [1.0, 1.0, 1.0]
        for m in mecanismos:
            e = efeitos.get(m)
            if e and p in e.passos:
                f = [f[0] * e.prefixo, f[1] * e.leitura, f[2] * e.turnos]
        if f != [1.0, 1.0, 1.0]:
            out.append((p, *[round(x, 6) for x in f]))
    return tuple(out)


def calibrar(efeitos: dict[str, Efeito] | None = None, dias: int = 30) -> dict[str, Efeito]:
    """Os efeitos com o que o registro já mede no lugar do prior (precisa do banco). O que não tem dado fica no prior."""
    from . import db
    from .contexto import replay
    efeitos = dict(efeitos or EFEITOS)
    d13 = db.one("""SELECT sum((resultado->>'poupado')::float) AS poupado, sum((resultado->>'custo_hoje')::float) AS hoje, count(*) AS n
                    FROM decisoes WHERE ponto = 'contexto' AND status = 'fechada' AND criada > now() - make_interval(days => %s)""", dias) or {}
    if (d13.get("n") or 0) >= 20 and d13.get("hoje"):
        f = max(0.3, 1 - float(d13["poupado"] or 0) / float(d13["hoje"]))
        efeitos["orcamento"] = replace(efeitos["orcamento"], prefixo=round(f, 4), origem=f"medido: D13 em sombra, {d13['n']} decisões")
    filtro = db.one("""SELECT sum((result->'filtro_saida'->>'chars_antes')::float) AS antes,
                              sum((result->'filtro_saida'->>'chars_depois')::float) AS depois, count(*) AS n
                       FROM tasks WHERE result ? 'filtro_saida' AND finished_at > now() - make_interval(days => %s)""", dias) or {}
    leitura = db.one("""SELECT sum(input_tokens + cache_read_tokens)::float AS t FROM agent_runs
                        WHERE job_id IN (SELECT job_id FROM tasks WHERE result ? 'filtro_saida') AND started_at > now() - make_interval(days => %s)""",
                     dias) or {}
    if (filtro.get("n") or 0) >= 20 and leitura.get("t"):
        cortado = (float(filtro["antes"] or 0) - float(filtro["depois"] or 0)) / 3.5
        f = max(0.3, 1 - cortado / float(leitura["t"]))
        efeitos["filtro_saida"] = replace(efeitos["filtro_saida"], leitura=round(f, 4), origem=f"medido: {filtro['n']} passos com o filtro")
    try:
        from .contexto import indice
        repos = [r["repo"] for r in db.q("SELECT j.repo FROM jobs j GROUP BY 1 ORDER BY count(*) DESC LIMIT 3")]
        ganhos = [indice.avaliar(indice.episodios(r)) for r in repos]
        ganhos = [g for g in ganhos if g["pontuados"] >= 20 and g["novos_por_job"] is not None]
        if ganhos:
            novos = sum(g["novos_por_job"] for g in ganhos) / len(ganhos)
            # Cada arquivo achado é uma busca a menos; uma busca é um turno de ~BUSCA_TOKENS (replay.py).
            turnos = db.one("SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY turns) AS t FROM agent_runs WHERE step = 'code' AND turns > 0") or {}
            if turnos.get("t"):
                f = max(0.5, 1 - novos / float(turnos["t"]))
                efeitos["indice"] = replace(efeitos["indice"], turnos=round(f, 4),
                                            origem=f"medido: replay do índice, {novos:.2f} arquivos novos por job (busca {replay.BUSCA_TOKENS} tokens)")
    except Exception:  # noqa: BLE001 - sem o índice, o prior
        pass
    return efeitos


def rodar(mistura: str = "dw3", politica: str = "regra", n: int = 200, sementes: int = 3,
          efeitos: dict[str, Efeito] | None = None) -> dict[str, Any]:
    """O ranking dos trajetos na mistura, com tokens: a tabela por tipo, a poda e a melhor por tipo."""
    catalogo = {t.nome: receita(t, efeitos) for t in TRAJETOS}
    r = sr.rodar(mistura, politica, n, sementes, catalogo)
    por_nome = {t.nome: t for t in TRAJETOS}
    for nome, a in r["receitas"].items():
        t = por_nome[nome]
        a.update(forma=t.forma, mecanismos=list(t.mecanismos), fonte=t.fonte)
    r["efeitos"] = {m: {"prefixo": e.prefixo, "leitura": e.leitura, "turnos": e.turnos, "passos": list(e.passos),
                        "origem": e.origem, "fonte": e.fonte} for m, e in (efeitos or EFEITOS).items()}
    r["bracos"] = bracos(r)
    return r


# O que cada mecanismo do trajeto vira na rodada do benchmark (mecanismos.NOMES). "protocolo" e "sessao_por_classe" ainda
# não têm chave no worker (fases 4 e 5): o braço vai sem eles e diz isso.
CHAVE = {"orcamento": None, "filtro_saida": "filtro_saida", "ferramentas_evidencia": "ferramentas_evidencia", "indice": "indice",
         "protocolo": None, "sessao_por_classe": None}


def bracos(r: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Os candidatos (não perdem de hoje em tipo nenhum e ganham em algum) como braços da campanha: os mecanismos que a
    rodada sabe ligar, o plano quando a forma o tira, e o que fica de fora."""
    out = {}
    por_nome = {t.nome: t for t in TRAJETOS}
    for nome, a in r["receitas"].items():
        if not a.get("candidata"):
            continue
        t = por_nome[nome]
        mec = {CHAVE[m]: True for m in t.mecanismos if CHAVE.get(m)}
        fora = [m for m in t.mecanismos if not CHAVE.get(m)] + [k for k in t.forma if k != "plan"]
        out[nome] = {"mecanismos": mec, **({"plano": "nunca"} if t.forma.get("plan") is False else {}), "fica_de_fora": fora}
    return out


@router.get("/api/esteira/trajetos")
def api_trajetos(mistura: str = "dw3", politica: str = "regra", tarefas: int = 200, sementes: int = 3, calibrado: int = 0) -> dict:
    if mistura not in MISTURAS:
        mistura = "uniforme"
    return rodar(mistura, politica, max(20, min(tarefas, 1000)), max(1, min(sementes, 5)), calibrar() if calibrado else None)


def tabela(r: dict[str, Any]) -> str:
    out = [sr.tabela(r), "\n  efeitos (fator no prefixo, leitura e turnos):"]
    out += [f"    {m:<22} {e['prefixo']:.2f} {e['leitura']:.2f} {e['turnos']:.2f}  {e['origem']}" for m, e in r["efeitos"].items()]
    out.append("  braços da campanha: " + (", ".join(r["bracos"]) or "nenhum candidato"))
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="os trajetos da esteira (forma e mecanismos) no benchmark sintético")
    ap.add_argument("--mistura", choices=sorted(MISTURAS), default="dw3")
    ap.add_argument("--politica", choices=sorted(sn.POLITICAS), default="regra")
    ap.add_argument("--tarefas", type=int, default=200)
    ap.add_argument("--sementes", type=int, default=3)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    r = rodar(a.mistura, a.politica, a.tarefas, a.sementes)
    print(json.dumps(r, ensure_ascii=False, indent=1, default=str) if a.json else tabela(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
