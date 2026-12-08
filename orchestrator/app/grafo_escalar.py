"""Subir o modelo do Fixer quando a correção não anda (esteira nova escalar_modelo).

O caso é o job 420 do DW3 (item 28): três rodadas do Fixer no modelo barato (deepseek-flash) no mesmo menu de troca,
lendo a mesma coisa, numa descoberta difícil. Agora, cada rodada do Fixer grava a assinatura do que ela foi corrigir
(os gates que falharam com o que não foi alcançado, ou os bloqueantes do Revisor e da auditoria). Duas rodadas seguidas
sem avanço medido, a mesma assinatura antes delas e depois de cada uma, e a próxima rodada vai no modelo forte do papel:
o "modelo_forte" do item no backlog ou o irmão forte do modelo de agora (FORTE_DE). Quando a assinatura muda (avançou),
a rodada seguinte volta ao modelo de antes. O teto do job e do projeto continuam valendo (budget.check no despacho).
Job com o agente "auto" já sobe de nível pelo roteador (roteador.nivel_do_fix) e fica de fora.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata

from . import db, esteira_nova, graph, roteador

# Rodadas seguidas sem avanço antes de subir.
RODADAS = 2
# O modelo forte de cada modelo barato, pelo último pedaço do nome (o provedor e a CLI ficam).
FORTE_DE = {"deepseek-flash": "deepseek-v4-pro", "deepseek-v4-flash": "deepseek-v4-pro", "deepseek-v4.1-flash": "deepseek-v4-pro",
            "claude-haiku-5-5": "claude-sonnet-5-5", "gemini-2.5-flash": "gemini-2.5-pro", "gemini-2.5-flash-lite": "gemini-2.5-pro"}
_NUMEROS = re.compile(r"\d+(\.\d+)?")
# O resumo degenerado (vídeo, 11/11: o fix-7 do job 648 devolveu idiomas e símbolos misturados): letras de mais de
# ESCRITAS_MAX escritas, ou menos de LETRAS_MIN do texto em letras, espaço e pontuação comum. Abaixo de RESUMO_MIN
# caracteres não se julga. Uma escrita só conta com ESCRITA_FRACAO das letras (a citação de uma string japonesa num
# resumo em português não conta; o degenerado é mistura espalhada), e hiragana, katakana e CJK são uma escrita só.
ESCRITAS_MAX = 2
ESCRITA_FRACAO = 0.15
_JAPONES = {"HIRAGANA": "CJK", "KATAKANA": "CJK", "HANGUL": "CJK"}
LETRAS_MIN = 0.7
RESUMO_MIN = 80


def degenerado(texto: object) -> str | None:
    """Por que o resumo do agente parece texto sem sentido, ou None."""
    t = str(texto or "")
    if len(t.strip()) < RESUMO_MIN:
        return None
    por_escrita: dict[str, int] = {}
    comuns = 0
    for c in t:
        if c.isalpha():
            comuns += 1
            # fora do latim (com acentos): a escrita é a primeira palavra do nome Unicode
            e = unicodedata.name(c, "?").split(" ")[0] if ord(c) > 0x24F else "LATIN"
            e = _JAPONES.get(e, e)
            por_escrita[e] = por_escrita.get(e, 0) + 1
        elif c.isspace() or c.isdigit() or c in ".,;:!?()[]{}'\"`-_/*#=<>+%@&|~^$\\":
            comuns += 1
    letras = sum(por_escrita.values()) or 1
    escritas = {e for e, k in por_escrita.items() if k / letras >= ESCRITA_FRACAO}
    if len(escritas) > ESCRITAS_MAX:
        return f"letras de {len(escritas)} escritas misturadas ({', '.join(sorted(escritas)[:5])})"
    if comuns / len(t) < LETRAS_MIN:
        return f"só {comuns * 100 // len(t)}% do texto é letra, número ou pontuação"
    return None


def _norm(texto: object, n: int = 160) -> str:
    """O texto sem números (tempo, linha, contagem mudam de uma rodada para a outra sem ser avanço) e sem espaço sobrando."""
    return " ".join(_NUMEROS.sub("#", str(texto or "")).lower().split())[:n]


def assinatura(state: graph.State, by_critique: bool) -> str:
    """O que esta rodada do Fixer vai corrigir, reduzido ao que muda quando a correção avança."""
    if by_critique:
        partes = sorted(f"{f.get('arquivo') or ''}|{f.get('categoria') or ''}|{_norm(f.get('texto'))}"
                        for f in graph.blocking_findings(state))
    else:
        partes = []
        for nome, g in sorted(((state.get("gates") or {}).get("gates") or {}).items()):
            if g.get("ok"):
                continue
            partes.append(nome)
            partes += [f"{nome}:falhou:{_norm(x)}" for x in sorted(map(str, g.get("failed") or []))]
            partes += [f"{nome}:nao_alcancado:{_norm(x)}" for x in sorted(map(str, g.get("nao_alcancado") or []))]
    return hashlib.sha1("\n".join(partes).encode()).hexdigest()[:12] if partes else ""


def modelo_base(job: dict, ticket: dict) -> str | None:
    """O modelo que o Fixer usaria: o do item, o do projeto ou o do job."""
    from . import projetos
    return projetos.modelo_do_item(ticket.get("projeto"), ticket.get("item")) or ticket.get("model") or job.get("model") or None


def forte(base: str | None, item: dict | None) -> str | None:
    """O modelo forte do papel: o "modelo_forte" do item, senão o irmão forte do modelo de agora, senão nenhum."""
    if item and item.get("modelo_forte"):
        return str(item["modelo_forte"])
    if not base:
        return None
    prefixo, _, nome = base.rpartition("/")
    irmao = FORTE_DE.get(nome)
    return f"{prefixo}/{irmao}" if irmao and prefixo else irmao


def escolher(job: dict, state: graph.State, n: int, sig: str) -> str | None:
    """O modelo forte desta rodada do Fixer, ou None (o de sempre). Grava a decisão no resultado e no log do job."""
    ticket = graph._ticket(job)
    if job.get("agent") == roteador.AUTO or not sig or not esteira_nova.ligada(ticket, "escalar_modelo"):
        return None
    sigs = [*(state.get("assinaturas_fix") or []), sig]
    lixo = degenerado(state.get("fix_summary"))
    if not lixo and (len(sigs) < RODADAS + 1 or len(set(sigs[-(RODADAS + 1):])) != 1):
        if state.get("modelo_escalado"):
            db.event(job["id"], "info", f"fix-{n}: a correção avançou; o Fixer volta ao modelo de antes.", f"fix-{n}")
        return None
    from . import regua
    base = modelo_base(job, ticket)
    m = forte(base, regua.item_do_job(ticket))
    if not m or m == base:
        if not state.get("modelo_escalado"):
            motivo = f"o resumo anterior degenerou ({lixo})" if lixo else f"{RODADAS} rodadas sem avanço"
            db.event(job["id"], "warn", f"fix-{n}: {motivo}, mas não há modelo forte para {base or 'o modelo do job'} "
                     "(dê \"modelo_forte\" no item do backlog).", f"fix-{n}")
        return None
    porque = (f"a rodada anterior devolveu um resumo degenerado ({lixo})" if lixo
              else f"{RODADAS} rodadas sem avanço (o mesmo bloqueio antes e depois de cada uma)")
    db.event(job["id"], "info", f"fix-{n}: {porque}; o Fixer sobe de {base or 'o modelo do job'} para {m} até a correção andar.", f"fix-{n}")
    r = (db.one("SELECT result FROM jobs WHERE id = %s", job["id"]) or {}).get("result") or {}
    db.merge_result(job["id"], {"escaladas": [*(r.get("escaladas") or []), {"rodada": n, "de": base, "para": m}][-10:]})
    return m
