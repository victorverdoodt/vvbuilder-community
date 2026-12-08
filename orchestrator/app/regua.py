"""O que o orquestrador faz em volta do Revisor (graph.critique): o contexto curto, a régua fixa entre rodadas, a
aprovação pelo critério provado e a conferência visual.

O caso é o DW3:
- contexto: os critiques dos jobs 313 e 314 bateram no limite de 600 s com a issue inteira e o plano no prompt;
- régua: o 308 teve 4 rodadas com o resultado já "nao_alcancado", cada uma com achados novos;
- critério: um item com o critério provado ficava preso por achado de teste ou de documentação até o teto de rodadas;
- visual: o Revisor lia o JSON da evidência e não via que a imagem não mostrava o que o critério pedia.
"""

from __future__ import annotations

import os
import re

from . import db

# Da revisão de número RODADA_APROVA em diante (a 1ª é 1), o critério provado com só achados de teste, de documentação
# ou de rigor aprova; os achados vão para o próximo item do projeto.
RODADA_APROVA = 2
# O que continua bloqueando da segunda revisão em diante, sem ser um bloqueante anterior que voltou.
SEMPRE_BLOQUEIA = ("issue", "seguranca")
PERDA_DE_DADOS = re.compile(r"perd\w* de dados|corromp\w*|apaga\w*|sobrescrev\w*|data loss", re.I)
# O que o critério provado deixa para depois.
ADIAVEL = ("testes", "manutencao")
MAX_PENDENCIAS = 20


def item_do_job(ticket: dict) -> dict | None:
    """O item do backlog do job de projeto, como está agora (None fora de projeto ou no plano)."""
    if ticket.get("kind") != "projeto" or not ticket.get("item"):
        return None
    p = db.one("SELECT itens FROM projetos WHERE id = %s", int(ticket["projeto"])) if ticket.get("projeto") else None
    return next((i for i in (p or {}).get("itens") or [] if str(i.get("id")) == str(ticket["item"])), None)


def contexto(job: dict, ticket: dict, plano: str, anterior: dict | None, n: int) -> dict:
    """Os campos do prompt e do passo: no job de projeto, só o título e o critério do item (sem a issue inteira nem o
    plano); da segunda revisão em diante, os bloqueantes da anterior e a régua."""
    item = item_do_job(ticket)
    if item:
        issue = f"Critério de pronto: {item.get('criterio') or ''}"
        bloco_plano = ""
    else:
        issue = job["issue"]
        bloco_plano = f"Plano do implementador:\n{plano}\n\n" if plano else ""
    bloqueantes = [f for f in (anterior or {}).get("findings") or [] if f.get("gravidade") == "bloqueante"] if n else []
    anteriores = ""
    if n:
        lista = "\n".join(f"- {f.get('arquivo') or '?'}:{f.get('linha') or 0} ({f.get('categoria') or '?'}): {str(f.get('texto') or '')[:400]}"
                          for f in bloqueantes) or "- (nenhum: a revisão anterior não bloqueou, ou o bloqueio foi do mecânico ou do visual)"
        anteriores = (f"## Revisão anterior (esta é a {n + 1}ª)\n\nA régua é a da revisão anterior. Nesta rodada, confira só se cada "
                      "bloqueante abaixo foi resolvido e se a correção quebrou alguma coisa. O bloqueante que continua volta com "
                      "\"reaberto\": true. Achado novo entra como importante ou menor, a menos que seja de segurança, de perda de "
                      "dados ou que a mudança não cumpra o critério.\n\nBloqueantes da revisão anterior:\n" + lista + "\n\n")
    return {"issue": issue, "plano": bloco_plano, "anteriores": anteriores,
            **({"criterio": item.get("criterio") or ""} if item else {}),
            **({"escopo": item["escopo"]} if item and item.get("escopo") else {}),
            **({"produz": item["produz"]} if item and item.get("produz") else {})}


def aplicar(findings: list, n: int, resultado: dict) -> tuple[list, list, list[str]]:
    """Os achados depois da conferência visual, da régua fixa e do critério provado; os adiados para o próximo item; e
    as linhas para os eventos do job."""
    eventos: list[str] = []
    out = list(findings)
    visual = resultado.get("visual") if isinstance(resultado.get("visual"), dict) else None
    if visual and visual.get("bate") is False and not any(f.get("gravidade") == "bloqueante" and f.get("categoria") == "issue" for f in out):
        out.append({"gravidade": "bloqueante", "categoria": "issue", "arquivo": "", "linha": 0, "confianca": 1.0, "visual": True,
                    "texto": f"A imagem da evidência não mostra o que o critério pede. Mostra: {str(visual.get('imagem_mostra'))[:300]}. "
                             f"O critério pede: {str(visual.get('criterio_pede'))[:300]}."})
        eventos.append("Conferência visual: a imagem não bate com o critério (bloqueante).")
    elif visual and visual.get("bate") is None:
        eventos.append("Conferência visual: o Revisor não conseguiu ver os quadros (sem o MCP visao?).")
    if n:
        rebaixados = 0
        for k, f in enumerate(out):
            if (f.get("gravidade") == "bloqueante" and not f.get("reaberto") and not f.get("visual") and not f.get("mecanico")
                    and f.get("categoria") not in SEMPRE_BLOQUEIA
                    and not (f.get("categoria") == "defeito" and PERDA_DE_DADOS.search(str(f.get("texto") or "")))):
                out[k] = {**f, "gravidade": "importante", "rebaixado": f"régua fixa: achado novo na {n + 1}ª revisão"}
                rebaixados += 1
        if rebaixados:
            eventos.append(f"Régua fixa: {rebaixados} bloqueante(s) novo(s) da {n + 1}ª revisão viraram importantes.")
    adiados: list = []
    bloqueantes = [f for f in out if f.get("gravidade") == "bloqueante"]
    if resultado.get("criterio_provado") is True and n + 1 >= RODADA_APROVA and bloqueantes \
            and all(f.get("categoria") in ADIAVEL for f in bloqueantes):
        for k, f in enumerate(out):
            if f.get("gravidade") == "bloqueante":
                out[k] = {**f, "gravidade": "importante", "adiado": True}
                adiados.append(out[k])
        eventos.append(f"Critério provado na {n + 1}ª revisão: {len(adiados)} achado(s) de teste ou documentação vão para o próximo item.")
    return out, adiados, eventos


def adiar(ticket: dict, job_id: int, adiados: list) -> None:
    """Os achados adiados ficam no projeto e entram no prompt do próximo item (projetos.prompt_item)."""
    if not adiados or ticket.get("kind") != "projeto" or not ticket.get("projeto"):
        return
    novos = [{"job": job_id, "item": ticket.get("item"), "arquivo": f.get("arquivo") or "", "categoria": f.get("categoria"),
              "texto": str(f.get("texto") or "")[:500]} for f in adiados]
    atual = (db.one("SELECT pendencias FROM projetos WHERE id = %s", int(ticket["projeto"])) or {}).get("pendencias") or []
    db.q("UPDATE projetos SET pendencias = %s WHERE id = %s", db.j([*atual, *novos][-MAX_PENDENCIAS:]), int(ticket["projeto"]))


def pendencias(p: dict) -> str:
    """O bloco do prompt do item com os achados adiados dos itens anteriores (e os tira do projeto)."""
    lista = p.get("pendencias") or []
    if not lista:
        return ""
    db.q("UPDATE projetos SET pendencias = '[]'::jsonb WHERE id = %s", p["id"])
    return ("\n\nPendências do Revisor em itens anteriores (critério provado, achados de teste ou documentação adiados): "
            "resolva junto com este item o que tocar nos mesmos arquivos.\n"
            + "\n".join(f"- item {x.get('item')}, {x.get('arquivo') or '?'} ({x.get('categoria')}): {x.get('texto')}" for x in lista))


PEDIDOS_MAX = 5


def pedidos_text(state: dict) -> str:
    """As notas de "Pedir mudança" do job, para o Revisor conferir ponto a ponto. O Fixer chegou a declarar feito o que não
    fez e a revisão incremental, que lê só o que mudou, aprovou sem bloqueante (vídeo, job 566: o escapeXml e dois testes)."""
    pedidos = [p for p in state.get("pedidos_humanos") or [] if str(p.get("nota") or "").strip()]
    if not pedidos:
        return ""
    notas = "\n\n".join(f"Pedido {i} ({p.get('by') or 'painel'}):\n{str(p['nota']).strip()[:4000]}" for i, p in enumerate(pedidos, 1))
    return ("## Pedidos de mudança de quem revisou no painel\n\nConfira no código, ponto por ponto, cada pedido abaixo, mesmo "
            "no arquivo que esta rodada não mudou. O resumo do Fixer dizendo que fez não prova nada. Ponto não feito, ou "
            "feito só em parte (o teste pedido que não existe conta), é achado bloqueante, categoria \"issue\", com "
            "confianca de quanto você conferiu. O ponto que o Fixer disse discordar ou estar fora do escopo, com o motivo, "
            "entra como importante.\n\n" + notas + "\n\n")
