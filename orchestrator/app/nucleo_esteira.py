"""O núcleo sobre a esteira nova: as mudanças do estudo do DW3 (esteira_nova.MUDANCAS) sobem e descem sozinhas pela
escada, em vez de esperar uma pessoa ligar cada uma no projeto. É a lacuna maior da auditoria das falhas e pausas do DW3:
as peças existiam (22 mudanças, cada uma com o caso que a motivou), mas todas ligavam só pela mão do dono.

A evidência para sair da sombra depende do que a mudança faz (evidencia):

    sintético    a mudança tem receita no benchmark sintético (sintetico_receitas.CATALOGO): sobe se a receita, na
                 mistura do DW3, não perde valor nem acerto em nenhum tipo de tarefa e ganha em algum (a poda do
                 Self-Harness). A que perde fica em sombra com os tipos em que perde.
    operacional  a mudança não mexe no código que o agente escreve, só tira a espera de uma pessoa (o vigia, a ficha, a
                 auto-cura, a reserva pela estimativa, o regulador dentro da faixa): sobe pelo estudo das intervenções,
                 com o número de mensagens que ela evitaria, e a guarda acompanha o resultado.
    do dono      a delegação muda quem decide, não como a esteira trabalha: nunca sobe sozinha.
    sem medida   o resto (auditor, critério no plano, descoberta...) não tem receita nem braço: fica em sombra, e o cartão
                 diz o que falta medir.

Cada projeto aprende a sua esteira: o alvo é "esteira:<mudança>@<projeto>", a mistura do sintético é a do projeto
(projetos.mistura, padrão a do DW3, a única calibrada) e a guarda olha só os itens dele. Assim dá para comparar como cada
projeto se organizou (nucleo_fluxo.api_projetos).

Na guarda, a mudança vale em metade dos itens (intercalado, pelo hash do id do item), e o núcleo compara os itens com e
sem ela no mesmo período, o que tira a deriva do projeto da conta. A mudança de projeto (vigia, auto-cura, reserva,
regulador) vale no projeto inteiro e se compara com os itens de antes. Aplicada, vale em todos os itens. O que o dono ligou
à mão no projeto continua valendo por cima (esteira_nova.ligadas).
"""

from __future__ import annotations

import hashlib
import time
from typing import Any, Callable

from . import db, esteira_nova

# A receita do benchmark sintético que mede cada mudança (sintetico_receitas.CATALOGO).
RECEITA = {"mapa_fluxo": "mapa_fluxo", "smoke_antes": "evidencia_antes", "verificar_bloqueantes": "bloqueante_verificado",
           "dividir": "dividir_cedo", "criterio_auditado": "auditor_da_prova", "criterio_no_plano": "criterio_no_plano",
           "escalar_modelo": "escalar_modelo", "descobrir": "descobrir", "fatos_projeto": "fatos_projeto", "fix_exige_diff": "fix_exige_diff",
           "gate_uma_passada": "gate_uma_passada", "explorador": "explorador", "memoria_itens": "memoria_itens",
           "nota_viva": "nota_viva"}
# As que só tiram a espera de uma pessoa, com as mensagens do dono no DW3 que cada uma evitaria (intervencoes-victor.md).
OPERACIONAIS = {"vigia": 17, "documentar": 29, "auto_cura": 75, "reserva_estimativa": 8, "regulador": 38}
# As que valem no projeto inteiro, não por item (não se intercalam).
DE_PROJETO = {"vigia", "documentar", "auto_cura", "reserva_estimativa", "regulador", "delegacao"}
DO_DONO = {"delegacao"}
# As que põem uma pessoa no caminho (o item espera alguém aprovar ou escrever a nota): contra a meta, nunca sobem sozinhas.
PEDE_PESSOA = {"visual_fechada", "teto_revisor"}
MISTURA = "dw3"  # a mistura do projeto sem projetos.mistura: a do DW3, a única calibrada no real
SINTETICO_S = 6 * 3600

_cache: dict[str, tuple[float, Any]] = {}


def intercalado(item: Any) -> bool:
    """O item está na metade que recebe a mudança em guarda. Estável entre réplicas e reinícios (não usa hash())."""
    return int(hashlib.sha1(str(item).encode()).hexdigest()[:8], 16) % 2 == 0


def evidencia(nome: str, receitas: dict[str, dict] | None, mistura: str = MISTURA) -> tuple[bool, str, dict]:
    """(pode sair da sombra, o motivo, a evidência) para a mudança, pelo sintético ou pelo estudo do DW3."""
    if nome in DO_DONO:
        return False, "muda quem decide, não como a esteira trabalha: fica com o dono", {"tipo": "do_dono"}
    if nome in PEDE_PESSOA:
        return False, "põe uma pessoa no caminho do item (aprovar ou escrever a nota): contra a meta de zero intervenção", {"tipo": "pede_pessoa"}
    if nome in RECEITA:
        r = (receitas or {}).get(RECEITA[nome])
        if not r:
            return False, "o sintético ainda não rodou", {"tipo": "sintetico"}
        ev = {"tipo": "sintetico", "mistura": mistura, "receita": RECEITA[nome], "perde_em": r.get("perde_em"),
              "ganha_em": r.get("ganha_em"), "valor": r.get("valor"), "acertou": r.get("acertou")}
        if r.get("candidata"):
            return True, f"no sintético ({mistura}) não perde em nenhum tipo e ganha em {', '.join(r['ganha_em'])}", ev
        if r.get("perde_em"):
            return False, f"no sintético ({mistura}) perde em {', '.join(r['perde_em'])}", ev
        return False, f"no sintético ({mistura}) não ganha em nenhum tipo", ev
    if nome in OPERACIONAIS:
        n = OPERACIONAIS[nome]
        return True, f"não mexe no código; evitaria {n} mensagens do dono no DW3", {"tipo": "operacional", "mensagens": n}
    return False, "sem receita no sintético nem braço: falta medir", {"tipo": "sem_medida"}


def receitas_do_sintetico(mistura: str = MISTURA, rodar: Callable | None = None) -> dict[str, dict]:
    """A tabela das receitas na mistura, guardada SINTETICO_S (o sintético leva uns 3 s e é determinístico)."""
    agora, chave = time.time(), f"s:{mistura}"
    if chave in _cache and agora - _cache[chave][0] < SINTETICO_S:
        return _cache[chave][1]
    if rodar is None:
        from . import sintetico_receitas
        rodar = sintetico_receitas.rodar
    out = rodar(mistura, "sombra", 200, 3)["receitas"]
    _cache[chave] = (agora, out)
    return out


def estimativa(nome: str, receitas: dict[str, dict], ev: dict) -> dict:
    """Quanto a mudança deve ganhar: a receita contra a de hoje no sintético, ou as mensagens que o estudo conta."""
    from . import nucleo_fluxo
    if ev.get("tipo") == "sintetico" and receitas.get("hoje") and receitas.get(RECEITA[nome]):
        return nucleo_fluxo.estimar_receita(receitas["hoje"], receitas[RECEITA[nome]])
    if ev.get("tipo") == "operacional":
        return {"fonte": "estudo", "mensagens_evitadas": ev.get("mensagens")}
    return {}


def alvo(nome: str, projeto: Any) -> str:
    return f"esteira:{nome}@{projeto}"


def ligadas(projeto: Any, item: Any = None) -> set[str]:
    """As mudanças que o núcleo ligou no projeto para este item: as aplicadas, e as em guarda na metade intercalada (as de
    projeto valem para todos). Guardadas 60 s; sem banco ou sem tabela, nada."""
    if projeto in (None, ""):
        return set()
    agora = time.time()
    if "d" not in _cache or agora - _cache["d"][0] >= 60:
        try:
            rows = db.q("SELECT alvo, degrau FROM nucleo_degraus WHERE degrau IN ('guarda', 'aplicado') AND alvo LIKE 'esteira:%%'")
            _cache["d"] = (agora, {r["alvo"]: r["degrau"] for r in rows})
        except Exception:
            _cache["d"] = (agora, {})
    out = set()
    for nome in esteira_nova.MUDANCAS:
        degrau = _cache["d"][1].get(alvo(nome, projeto))
        if degrau == "aplicado" or (degrau == "guarda" and (nome in DE_PROJETO or item is None or intercalado(item))):
            out.add(nome)
    return out


def limpar() -> None:
    _cache.pop("d", None)


def acertos(nome: str, projeto: Any, desde: Any) -> tuple[list[float], list[float]]:
    """O resultado dos itens do projeto com e sem a mudança: intercalada, os dois lados desde a guarda; de projeto, depois
    contra antes."""
    from . import condutancia as cd
    rows = db.q("""
        SELECT j.status, j.retries, j.result ? 'delivery' AS delivered, j.result ? 'errada' AS errada, j.created_at >= %s AS depois, j.ticket->>'item' AS item,
               greatest(jsonb_array_length(coalesce(j.result->'gate_history', '[]')) - 1, 0) AS fixes
        FROM jobs j WHERE j.ticket->>'kind' = 'projeto' AND j.ticket->>'projeto' = %s
          AND (j.result ? 'delivery' OR j.status IN ('rejected', 'gates_failed'))
        ORDER BY j.id DESC LIMIT 400""", desde, str(projeto))
    com, sem = [], []
    for r in rows:
        e = cd.resultado(bool(r["delivered"]), r["status"], int(r["fixes"] or 0), int(r["retries"] or 0), bool(r.get("errada")))
        if e is None:
            continue
        if nome in DE_PROJETO:
            (com if r["depois"] else sem).append(e)
        elif r["depois"]:
            (com if intercalado(r["item"]) else sem).append(e)
    return com, sem


def projetos() -> list[dict]:
    """Os projetos em que o núcleo aprende: os abertos e os que fecharam há menos de 30 dias."""
    return db.q("""SELECT id, repo, coalesce(mistura, %s) AS mistura, coalesce(esteira_nova, '[]'::jsonb) AS esteira_nova FROM projetos
                   WHERE finished_at IS NULL OR finished_at > now() - interval '30 days' ORDER BY id""", MISTURA)


def tick(atual: dict[str, dict], mudar: Callable, modo: str, julgar_guarda: Callable,
         receitas: Callable[[str], dict] | None = None, lista: list[dict] | None = None) -> int:
    """Uma volta sobre a esteira nova de cada projeto: sobe o que tem evidência, acompanha o que está em guarda. Devolve
    quantas mudaram. O que o dono ligou à mão no projeto fica fora (já vale por cima)."""
    from . import nucleo_fluxo
    receitas = receitas or receitas_do_sintetico
    mudou = 0
    if lista is None:
        try:
            lista = projetos()
        except Exception as e:  # sem a tabela dos projetos (instalação sem projeto), nada a fazer
            db.log("nucleo", f"projetos da esteira: {e}", "warn")
            lista = []
    for p in lista:
        try:
            tabela = receitas(p["mistura"])
        except Exception as e:  # o sintético ajuda, mas não para o núcleo
            db.log("nucleo", f"sintético da esteira ({p['mistura']}): {e}", "warn")
            tabela = {}
        for nome in esteira_nova.MUDANCAS:
            if nome in (p.get("esteira_nova") or []):
                continue
            a = alvo(nome, p["id"])
            r = atual.get(a) or {}
            d = r.get("degrau", "sombra")
            if d == "sombra":
                if (r.get("evidencia") or {}).get("voltou"):
                    continue  # rollback: só sobe de novo com um pedido de reativar
                pode, motivo, ev = evidencia(nome, tabela, p["mistura"])
                est = estimativa(nome, tabela, ev)
                if not pode:
                    if r.get("motivo") != motivo:  # o cartão diz o que falta, sem regravar a cada volta
                        mudar(a, "sombra", motivo, ev, estimativa=est)
                    continue
                if modo == "auto":
                    mudar(a, "guarda", motivo, ev, estimativa=est)
                    mudou += 1
                elif (r.get("evidencia") or {}).get("proposto") != motivo:
                    mudar(a, "sombra", f"subiria para guarda: {motivo}", {**ev, "proposto": motivo}, estimativa=est)
            elif d in ("guarda", "aplicado"):
                com, sem = acertos(nome, p["id"], r["desde"])
                acao, motivo = julgar_guarda(com, sem, alvo=a)
                if acao == "voltar":
                    mudar(a, "sombra", f"voltou sozinha: {motivo}", {**(r.get("evidencia") or {}), "voltou": True},
                          estimativa=nucleo_fluxo.medida(com, sem))
                    mudou += 1
                elif acao == "aplicar" and d == "guarda":
                    mudar(a, "aplicado", f"sem regressão: {motivo}", r.get("evidencia"), estimativa=nucleo_fluxo.medida(com, sem))
                    mudou += 1
    return mudou
