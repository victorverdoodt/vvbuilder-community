"""O item que patina se divide sozinho em subitens entregáveis (esteira nova dividir).

O caso é a madrugada de 04 para 05/11 no DW3: os jobs 423 (item 28) e 421 (item 62) passaram a noite em rodadas de
correção e retries, cada rodada abrindo um bloqueio novo ou voltando a um antigo, porque o critério de cada item juntava
várias provas difíceis (o mecanismo, o resultado decidido pelo servidor, a pasta, a invocação remota). Só destravaram
quando o gerente dividiu à mão o 28 em 28a-28d e o 62 em 62a-62c, com dependência (vvbuilder-DW3#69): o item ficou com o
primeiro pedaço (o mecanismo, que já estava quase provado), o job que rodava seguiu com ele e passou no primeiro fix
depois do recorte (o 421 no gates-9), e o resto virou itens novos que dependem dele.

Aqui a esteira faz o mesmo sozinha. Antes de mandar o job para mais uma rodada do Fixer, ou de desistir dele, ela olha
o histórico (patinando): várias rodadas sem convergir (o mesmo bloqueio de volta, ou um bloqueio novo a cada rodada), as
correções no fim, ou o item custando várias vezes o que custa um item feito. Patinando, o passo dividir (o Planner, numa
sessão nova, sem mudar arquivos) lê o critério frase a frase, o que cada rodada tentou e o que bloqueou, e propõe de 2 a
4 subitens com dependência, cada frase do critério em algum deles; o primeiro é o que este job entrega e fica com o id
do item (quem dependia do item continua dependendo dele, como no recorte à mão), os outros ganham o id com a letra (28b,
28c) e dependem dele ou um do outro. A proposta validada vai ao líder dos projetos (projetos_divisao.py), que grava o
backlog novo na principal por um PR e troca o item no projeto. O job segue com o critério menor, duas rodadas a mais e o
modelo de volta ao de antes; os subitens novos entram na fila e herdam o caderno do item e as notas do gerente, e a
memória das provas vale para eles como para qualquer item. As rodadas contam as tentativas anteriores do item: o 62 já
vinha de 6 correções no 417 e no 419, e teria se dividido no gates-1 do 421 (04/11 23:56), não às 14:12 do dia seguinte.
Um item se divide uma vez: o subitem não se divide de novo (vai para uma pessoa, como hoje).

O primeiro caso real (DW3, 05/11, job 423) ensinou três regras. A proposta parte do item como está na principal agora,
não da cópia que o projeto guardava do começo do job (o 28 já tinha sido recortado à mão no #69, e o recorte automático
partiu do critério antigo). O Planner recebe o backlog atual e não cria pedaço que outro item já cobre: a frase coberta
vai em "cobertas" com o id dele, e um pedaço cujo critério repete o de um item que existe invalida a proposta (o 28c
duplicava o 64). E mudar o critério é decisão de uma pessoa: o PR da divisão fica sempre aberto, o job espera até
REVISAO_ESPERA_S, e só o PR juntado por uma pessoa muda o projeto. Nota do gerente que chega enquanto o Planner divide
refaz a proposta uma vez, com ela.

O segundo (job 421, item 62) ensinou mais duas. O pedido curto e concreto do Revisor ou da auditoria (a final pediu 2
pontos pequenos) cabe numa rodada: não é patinar. E as notas do job valem antes de tudo: a nota que pede para não
dividir (a 153, "NÃO divida o 62", já estava lá) segura a divisão, vai no pedido ao Planner, que pode recusar
({"nao_dividir": ...}), e vence a proposta se chegar no meio.
"""

from __future__ import annotations

import json
import re

from . import db, esteira_nova, graph, regua

# Rodadas do Fixer no item (este job e as tentativas anteriores) a partir das quais ele patina, com pelo menos uma neste
# job. No DW3, o 421 e o 423 chegaram a 10 e 11 rodadas; o gerente propôs dividir com 4 ou mais sem fechar o critério.
RODADAS = 4
# O job que acabou as correções divide com menos (em vez de parar e gastar uma tentativa do item).
RODADAS_SEM_CORRECAO = 3
# O item que já custou CUSTO_X vezes a mediana dos itens feitos (com 3 feitos ou mais) e ainda volta ao Fixer.
CUSTO_X = 3.0
# O pedido curto do Revisor ou da auditoria (até PEDIDO_CURTO bloqueantes, cada um com o arquivo ou em poucas palavras)
# cabe numa rodada: não é patinar (DW3, 05/11: a auditoria final do 421 pediu 2 pontos pequenos e o 62 foi dividido).
PEDIDO_CURTO = 2
PEDIDO_CURTO_CHARS = 600
# A nota do gerente que pede para não dividir o item (DW3, 05/11: a 153, "NÃO divida o 62", já estava no job).
_NAO_DIVIDA = re.compile(r"\b(n[ãa]o|sem|nunca)\s+(divid|quebr|parti)", re.I)
CUSTO_MIN_FEITOS = 3
# A proposta: de 2 a SUBITENS_MAX subitens, ids com a letra (28a, 28b...).
SUBITENS_MAX = 4
SUFIXOS = "abcd"
# Quanto o passo espera o líder aplicar a divisão no projeto (o tick roda a cada projetos.TICK_S).
ESPERA_S = 300
ESPERA_PASSO_S = 5
# Quanto o job espera uma pessoa juntar (ou fechar) o PR da divisão; depois, o caminho de sempre.
REVISAO_ESPERA_S = 7200
REVISAO_PASSO_S = 30
# Um pedaço novo cujo critério tem tantas palavras em comum com o de um item do backlog (Jaccard) repete esse item.
REPETE = 0.5
# As correções que o job ganha para o primeiro subitem, contadas das que já fez.
FIXES_DEPOIS = 2


def _item(job: dict, ticket: dict) -> dict | None:
    if not esteira_nova.ligada(ticket, "dividir") or ticket.get("resolver_conflito") or ticket.get("fase") != "execucao":
        return None
    it = regua.item_do_job(ticket)
    if not it or it.get("dividido_de") or len(frases(it.get("criterio"))) < 2:
        return None  # o subitem não se divide de novo; o critério de uma frase não tem o que dividir
    return it


def da_principal(ticket: dict, item: dict) -> tuple[dict, list[dict]]:
    """O item como está no backlog da principal agora (título, descrição e critério) e o backlog inteiro. Sem a
    principal (GitHub fora), o item do projeto e a lista do projeto."""
    from . import projetos
    p = db.one("SELECT repo, itens FROM projetos WHERE id = %s", int(ticket["projeto"])) or {}
    try:
        repo = db.one("SELECT id, name, kind, connection_id, full_name, default_branch FROM repos WHERE name = %s", p.get("repo"))
        lidos = projetos.ler_backlog(projetos.backlog_do_repo(repo), projetos.LER_ATE,
                                     [i["id"] for i in p.get("itens") or [] if i.get("status") in projetos.FIXOS])
    except Exception as e:  # segue com o que o projeto guarda
        db.log("projetos", f"projeto #{ticket.get('projeto')}: o backlog da principal não foi lido para a divisão: {e}", "warn")
        return item, list(p.get("itens") or [])
    status = {i["id"]: i.get("status") for i in p.get("itens") or []}
    lidos = [{**i, "status": status.get(i["id"], i.get("status"))} for i in lidos]
    atual = next((i for i in lidos if i["id"] == str(item["id"])), None)
    return ({**item, **{c: atual[c] for c in ("titulo", "descricao", "criterio")}} if atual else item), lidos


def _palavras(texto: object) -> set[str]:
    return {w for w in re.findall(r"\w+", str(texto or "").lower()) if len(w) > 3}


def repete(criterio: str, outros: list[dict]) -> str | None:
    """O id do item do backlog cujo critério o pedaço novo repete (Jaccard das palavras), ou None."""
    a = _palavras(criterio)
    for o in outros:
        b = _palavras(o.get("criterio"))
        if a and b and len(a & b) / len(a | b) >= REPETE:
            return str(o["id"])
    return None


def frases(criterio: object) -> list[str]:
    from . import grafo_criterio
    return grafo_criterio.frases(str(criterio or ""))


def _custo_do_item(ticket: dict) -> tuple[float, float | None]:
    """O que o item já custou (todas as tentativas) e a mediana do custo dos itens feitos do projeto (None com poucos)."""
    from . import projetos
    custos = projetos.custo_por_item(int(ticket["projeto"]))
    p = db.one("SELECT itens FROM projetos WHERE id = %s", int(ticket["projeto"])) or {}
    feitos = sorted(custos.get(i["id"], 0.0) for i in p.get("itens") or [] if i.get("status") == "feito" and custos.get(i["id"]))
    mediana = feitos[len(feitos) // 2] if len(feitos) >= CUSTO_MIN_FEITOS else None
    return custos.get(str(ticket.get("item")), 0.0), mediana


def rodadas_anteriores(job: dict, ticket: dict) -> int:
    """As rodadas do Fixer das tentativas anteriores do mesmo item (os outros jobs dele)."""
    row = db.one("""SELECT count(*)::int AS n FROM tasks t JOIN jobs j ON j.id = t.job_id WHERE t.step = 'fix' AND t.status = 'done'
                    AND j.id <> %s AND j.ticket->>'kind' = 'projeto' AND j.ticket->>'projeto' = %s AND j.ticket->>'item' = %s""",
                 job["id"], str(ticket.get("projeto")), str(ticket.get("item")))
    return int((row or {}).get("n") or 0)


def _como(sigs: list[str]) -> str:
    """Como as últimas rodadas andaram, pelas assinaturas do bloqueio (grafo_escalar.assinatura)."""
    ultimas = [s for s in sigs if s][-3:]
    if len(ultimas) >= 2 and len(set(ultimas)) < len(ultimas):
        return ": o mesmo bloqueio voltou"
    if len(ultimas) >= 3:
        return ": cada rodada com um bloqueio diferente (o critério junta provas demais)"
    return ""


def patinando(job: dict, state: graph.State, sem_rodada: bool) -> str | None:
    """Por que o job patina (o motivo, para o log e para o Planner), ou None. sem_rodada: o job acabou as correções e
    pararia agora."""
    if state.get("divisoes"):
        return None
    ticket = graph._ticket(job)
    if _item(job, ticket) is None:
        return None
    n = int(state.get("fixes") or 0)
    if n < 1:
        return None
    if nota := nota_contra(job["id"]):
        db.log("projetos", f"job #{job['id']}: a nota {nota} pede para não dividir o item: segue o caminho de sempre", "info")
        return None
    if pedido_curto(state):
        return None
    antes = rodadas_anteriores(job, ticket)
    total = n + antes
    de_onde = f"{total} rodadas de correção no item" + (f" ({antes} nas tentativas anteriores)" if antes else "")
    if sem_rodada and total >= RODADAS_SEM_CORRECAO:
        return f"as correções acabaram e o critério não fecha: {de_onde}{_como(state.get('assinaturas_fix') or [])}"
    if total >= RODADAS:
        return f"{de_onde} sem fechar o critério{_como(state.get('assinaturas_fix') or [])}"
    if n >= 2:
        try:
            custo, mediana = _custo_do_item(ticket)
        except Exception as e:  # o custo ajuda a ver, mas não segura o job
            db.log("projetos", f"job #{job['id']}: o custo do item não foi lido: {e}", "warn")
            return None
        if mediana and custo >= CUSTO_X * mediana:
            return f"o item já custou US$ {custo:.2f}, {custo / mediana:.1f} vezes a mediana dos itens feitos (US$ {mediana:.2f})"
    return None


def notas_gerente_mod():
    from . import notas_gerente
    return notas_gerente


def nota_contra(job_id: int) -> int | None:
    """A nota do gerente que pede para não dividir o item (a mais nova), ou None; -1 quando as notas não foram lidas."""
    try:
        notas = notas_gerente_mod().do_job(job_id)
    except Exception as e:  # sem ler as notas não se divide: quem acompanha pode ter pedido o contrário
        db.log("projetos", f"job #{job_id}: as notas não foram lidas antes de dividir ({e}): o item não é dividido", "warn")
        return -1
    return next((int(n["id"]) for n in reversed(notas) if _NAO_DIVIDA.search(str(n.get("texto") or ""))), None)


def pedido_curto(state: graph.State) -> bool:
    """O Revisor ou a auditoria pedem pouco e concreto (cabe numa rodada), e não é o mesmo bloqueio que voltou."""
    if not (state.get("gates") or {}).get("ok"):
        return False
    achados = graph.blocking_findings(state)
    if not achados or len(achados) > PEDIDO_CURTO:
        return False
    if any(not f.get("arquivo") and len(str(f.get("texto") or "")) > PEDIDO_CURTO_CHARS for f in achados):
        return False
    sigs = [x for x in state.get("assinaturas_fix") or [] if x]
    return not (len(sigs) >= 2 and sigs[-1] == sigs[-2])


def desviar(state: graph.State, destino: str, sem_rodada: bool = False) -> str:
    """O destino de sempre, ou "dividir" quando o job patina (esteira nova dividir). Chamado pelo after_gates, pelo
    after_critique e pelo after_auditoria quando o job iria para o Fixer de novo (ou pararia sem correção)."""
    job = graph.job_of(state)
    try:
        motivo = patinando(job, state, sem_rodada)
    except Exception as e:  # a divisão ajuda, mas não muda o caminho de sempre quando falha
        db.log("projetos", f"job #{job['id']}: a conferência de item patinando falhou: {e}", "warn")
        return destino
    if not motivo:
        return destino
    db.event(job["id"], "warn", f"O item patina ({motivo}): a esteira propõe dividi-lo em subitens entregáveis antes de seguir.",
             "dividir")
    return "dividir"


def destino_de_sempre(state: graph.State, job: dict) -> str:
    """Para onde o job iria sem a divisão (a divisão que não deu certo volta ao caminho de sempre)."""
    if not (state.get("gates") or {}).get("ok"):
        return "fix" if state.get("fixes", 0) < job["max_fixes"] else "gates_failed"
    return "fix" if graph.blocking_findings(state) and state.get("fixes", 0) < job["max_fixes"] else "score"


_JSON = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S)


def _recusa(texto: str) -> dict | None:
    """O bloco JSON {"nao_dividir": "..."} com que o Planner recusa a divisão."""
    for bruto in [*reversed(_JSON.findall(str(texto or ""))), str(texto or "").strip()]:
        try:
            d = json.loads(bruto)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("nao_dividir"):
            return d
    return None


def ler_proposta(texto: str) -> dict | None:
    """O último bloco JSON da resposta do Planner (ou a resposta inteira, se for só o JSON)."""
    blocos = _JSON.findall(str(texto or ""))
    for bruto in [*reversed(blocos), str(texto or "").strip()]:
        try:
            d = json.loads(bruto)
        except ValueError:
            continue
        if isinstance(d, dict) and isinstance(d.get("subitens"), list):
            return d
    return None


def _id(item_id: str, suf: str) -> str:
    """O primeiro subitem fica com o id do item; os outros, com a letra (28b, 28c)."""
    return item_id if suf == "a" else f"{item_id}{suf}"


def validar(item: dict, proposta: dict | None, backlog: list[dict] | None = None) -> tuple[list[dict], list[str]]:
    """Os subitens prontos para o backlog ({sufixo, id, titulo, descricao, criterio, depende_de (ids), frases}) e os
    problemas. Cada frase do critério num subitem, na ordem a, b, c..., dependência só para trás, o primeiro sem
    dependência dentro da divisão (é o que este job entrega) e com um critério menor que o do item. Com o backlog, a frase
    que outro item já cobre vai em "cobertas" ({"3": "64"}), e o pedaço novo não repete o critério de um item que existe."""
    if not proposta:
        return [], ["a resposta não trouxe o JSON com os subitens"]
    subs = proposta.get("subitens") or []
    item_id = str(item["id"])
    outros = [i for i in backlog or [] if str(i.get("id")) != item_id]
    ids = {str(i.get("id")) for i in outros}
    por_outro = {str(k): str(v) for k, v in (proposta.get("cobertas") or {}).items()} if isinstance(proposta.get("cobertas"), dict) else {}
    minimo = 1 if por_outro else 2  # só reduzir o item, com o resto já coberto por outros itens, também vale
    if not minimo <= len(subs) <= SUBITENS_MAX:
        return [], [f"a divisão precisa de {minimo} a {SUBITENS_MAX} subitens (veio {len(subs)})"]
    n_frases = len(frases(item.get("criterio")))
    out, erros, cobertas = [], [], set()
    for n, alvo in por_outro.items():
        if alvo not in ids:
            erros.append(f"a frase {n} está coberta pelo item {alvo}, que não está no backlog")
        elif n.isdigit():
            cobertas.add(int(n))
    for k, s in enumerate(subs):
        suf = SUFIXOS[k]
        if not isinstance(s, dict):
            erros.append(f"o subitem {suf} não é um objeto")
            continue
        campos = {c: str(s.get(c) or "").strip() for c in ("titulo", "descricao", "criterio")}
        if falta := [c for c in campos if not campos[c]]:
            erros.append(f"o subitem {suf} não tem {', '.join(falta)}")
        deps = []
        for d in s.get("depende_de") or []:
            d = str(d).strip().lower()
            deps.append(d[len(item_id):] if d.startswith(item_id.lower()) and len(d) == len(item_id) + 1 else d)
        if fora := [d for d in deps if d not in SUFIXOS[:k]]:
            erros.append(f"o subitem {suf} depende de {', '.join(fora)}: só de um subitem anterior")
        nums = {int(x) for x in s.get("frases") or [] if str(x).isdigit()}
        if fora := sorted(x for x in nums if not 1 <= x <= n_frases):
            erros.append(f"o subitem {suf} cita as frases {', '.join(map(str, fora))}, que o critério não tem")
        cobertas |= nums
        if k and (igual := repete(campos["criterio"], outros)):
            erros.append(f"o subitem {suf} repete o item {igual}, que já está no backlog: cite-o em \"cobertas\"")
        out.append({"sufixo": suf, "id": _id(item_id, suf), **campos, "depende_de": [_id(item_id, d) for d in dict.fromkeys(deps)],
                    "frases": sorted(nums)})
    if faltam := sorted(set(range(1, n_frases + 1)) - cobertas):
        erros.append(f"as frases {', '.join(map(str, faltam))} do critério não ficaram em nenhum subitem")
    if out and out[0]["depende_de"]:
        erros.append("o primeiro subitem é o que este job entrega: não depende de outro subitem")
    if out and len(out[0]["frases"]) >= n_frases and not por_outro:
        erros.append("o primeiro subitem tem o critério inteiro: não diminuiu o que este job entrega")
    for s in out[1:]:
        if not s["depende_de"]:
            s["depende_de"] = [item_id]  # o subitem novo vem depois do que este job entrega
    return (out, erros) if not erros else ([], erros)


def _backlog_texto(item: dict, backlog: list[dict]) -> str:
    linhas = []
    for i in backlog:
        if str(i.get("id")) == str(item["id"]):
            continue
        if i.get("status") == "feito":
            linhas.append(f"- {i['id']} (feito): {i.get('titulo') or ''}")
        else:
            deps = ", ".join(map(str, i.get("depende_de") or [])) or "nada"
            linhas.append(f"- {i['id']} ({i.get('status') or 'pendente'}, depende de {deps}): {i.get('titulo') or ''}. "
                          f"Critério: {str(i.get('criterio') or '')[:400]}")
    return "\n".join(linhas[-60:]) or "(nenhum outro item)"


def _pedido(job: dict, state: graph.State, item: dict, motivo: str, backlog: list[dict] | None = None) -> str:
    lista = "\n".join(f"{n}. {f}" for n, f in enumerate(frases(item["criterio"]), start=1))
    if (state.get("gates") or {}).get("ok"):
        bloqueio = graph.critique_text(state.get("critique") or {})
    else:
        bloqueio = graph.failures_text(state.get("gates") or {})
    return graph.prompt("dividir", title=job["title"], issue=f"{item.get('descricao') or ''}\n\nCritério de pronto: {item['criterio']}",
                        item=str(item["id"]), motivo=motivo, frases=lista, history=graph.history_text(state),
                        bloqueio=str(bloqueio or "(sem detalhe)")[-6000:], plan=str(state.get("plan") or "")[-4000:],
                        passagem=graph.passagem_text(state)[-4000:] or "(sem passagem)",
                        backlog=_backlog_texto(item, backlog or []), notas=_notas_texto(job["id"]))


def _notas_texto(job_id: int) -> str:
    try:
        notas = notas_gerente_mod().do_job(job_id)
    except Exception:
        return "(as notas não foram lidas)"
    return "\n".join(f"- nota {n['id']} ({n.get('autor') or '?'}): {str(n.get('texto') or '')[:800]}" for n in notas) or "(nenhuma nota)"


def _ultima_nota(job_id: int) -> int | None:
    try:
        notas = notas_gerente_mod().do_job(job_id)
    except Exception:  # a nota ajuda, mas não segura a divisão
        return None
    return max((int(n["id"]) for n in notas), default=None)


def _estado(job_id: int) -> dict:
    return ((db.one("SELECT result FROM jobs WHERE id = %s", job_id) or {}).get("result") or {}).get("divisao") or {}


def _trocar_estado(job_id: int, de: str, para: str) -> bool:
    """Troca o estado da divisão do job só se ele ainda é o de: o passo e o líder disputam o "pedida"."""
    return bool(db.one("""UPDATE jobs SET result = jsonb_set(result, '{divisao,estado}', to_jsonb(%s::text)), updated_at = now()
                          WHERE id = %s AND result->'divisao'->>'estado' = %s RETURNING id""", para, job_id, de))


def dividir(state: graph.State) -> graph.State:
    job = graph.job_of(state)
    ticket = graph._ticket(job)
    item = _item(job, ticket)
    if item is None:
        return {"divisoes": 1, "divisao_ok": False}
    motivo = patinando(job, state, destino_de_sempre(state, job) in ("gates_failed", "score")) or "o item patina"
    item, backlog = da_principal(ticket, item)
    if len(frases(item.get("criterio"))) < 2:
        db.event(job["id"], "info", f"O critério do item {item['id']} na principal já é de uma frase: nada a dividir.", "dividir")
        return {"divisoes": 1, "divisao_ok": False}
    try:
        notas_antes = _ultima_nota(job["id"])
        r = graph.dispatch(job, "dividir", "plan", {"prompt": _pedido(job, state, item, motivo, backlog)})
        if (nova := _ultima_nota(job["id"])) != notas_antes:
            # A nota que chegou com o Planner dividindo (DW3, 05/11: a 151, 3 min depois do começo) refaz a proposta com ela.
            db.event(job["id"], "info", f"A nota {nova} chegou enquanto o Planner dividia: a proposta é refeita com ela.", "dividir-2")
            r = graph.dispatch(job, "dividir-2", "plan", {"prompt": _pedido(job, state, item, motivo, backlog)})
    except graph.StepFailed as e:
        db.event(job["id"], "error", f"A divisão do item não rodou ({e}): o job segue o caminho de sempre.", "dividir")
        return {"divisoes": 1, "divisao_ok": False}
    proposta = ler_proposta(r.get("plan") or "") or _recusa(r.get("plan") or "")
    if (nota := nota_contra(job["id"])) and not (proposta or {}).get("nao_dividir"):
        proposta = {"nao_dividir": f"a nota {nota} pede para não dividir o item" if nota > 0 else "as notas não foram lidas"}
    if (proposta or {}).get("nao_dividir"):
        db.event(job["id"], "info", f"O Planner não dividiu o item {item['id']}: {str(proposta['nao_dividir'])[:400]}. O job segue o "
                 "caminho de sempre.", "dividir")
        db.merge_result(job["id"], {"divisao": {"estado": "recusada_planner", "de": item["id"], "motivo": motivo,
                                                "porque": str(proposta["nao_dividir"])[:1000]}})
        return {"divisoes": 1, "divisao_ok": False}
    subitens, erros = validar(item, proposta, backlog)
    if erros:
        db.event(job["id"], "error", "A divisão proposta não vale (" + "; ".join(erros[:4]) + "): o job segue o caminho de sempre.",
                 "dividir")
        db.merge_result(job["id"], {"divisao": {"estado": "invalida", "de": item["id"], "motivo": motivo, "erros": erros[:8]}})
        return {"divisoes": 1, "divisao_ok": False}
    cobertas = {str(k): str(v) for k, v in ((proposta or {}).get("cobertas") or {}).items()}
    db.merge_result(job["id"], {"divisao": {"estado": "pedida", "de": item["id"], "motivo": motivo, "subitens": subitens,
                                            "cobertas": cobertas, "criterio_base": item["criterio"]}})
    db.event(job["id"], "info", f"Divisão do item {item['id']} proposta: " + "; ".join(
        f"{s['id']} ({s['titulo'][:80]})" + (f" depois de {', '.join(s['depende_de'])}" if s["depende_de"] else "") for s in subitens)
        + f". Este job segue com o {subitens[0]['id']}, só com a primeira parte.", "dividir")
    esperou, avisado = 0, False
    while (estado := _estado(job["id"]).get("estado")) in ("pedida", "aplicando", "em_revisao") \
            and esperou < (REVISAO_ESPERA_S if estado == "em_revisao" else ESPERA_S):
        if estado == "em_revisao" and not avisado:
            avisado = True
            db.event(job["id"], "warn", f"A divisão muda o critério do item {item['id']}: o PR #{_estado(job['id']).get('pr')} espera uma "
                     f"pessoa juntar (ou fechar) no backlog; o job espera até {REVISAO_ESPERA_S // 60} min.", "dividir")
        graph.time.sleep(REVISAO_PASSO_S if estado == "em_revisao" else ESPERA_PASSO_S)
        esperou += REVISAO_PASSO_S if estado == "em_revisao" else ESPERA_PASSO_S
    for de in ("pedida", "em_revisao"):
        if estado == de and _trocar_estado(job["id"], de, "abandonada"):
            estado = "abandonada"
    if estado in ("pedida", "aplicando", "em_revisao"):
        estado = _estado(job["id"]).get("estado")
    if estado != "aplicada":
        db.event(job["id"], "error", f"A divisão do item {item['id']} não foi aplicada no projeto ({estado}): o job segue o caminho "
                 "de sempre.", "dividir")
        return {"divisoes": 1, "divisao_ok": False}
    subitens = _estado(job["id"]).get("subitens") or subitens  # a pessoa pode ter mudado a divisão no PR
    fixes = int(state.get("fixes") or 0)
    db.q("UPDATE jobs SET max_fixes = GREATEST(max_fixes, %s) + %s WHERE id = %s", fixes, FIXES_DEPOIS, job["id"])
    db.event(job["id"], "info", f"O item {item['id']} foi dividido; este job segue com a primeira parte ({subitens[0]['criterio'][:300]}) "
             f"e mais {FIXES_DEPOIS} rodada(s) de correção; " + ", ".join(s["id"] for s in subitens[1:]) + " entram na fila.", "dividir")
    # A conta do escalar_modelo e o replanejamento recomeçam com o critério novo; a revisão anterior era do critério velho.
    return {"divisoes": 1, "divisao_ok": True, "assinaturas_fix": [], "modelo_escalado": "", "replanos": 0,
            "critique": {} if (state.get("gates") or {}).get("ok") else state.get("critique") or {}}


def after_dividir(state: graph.State) -> str:
    job = graph.job_of(state)
    if not state.get("divisao_ok"):
        return destino_de_sempre(state, job)
    # Com os gates passando, o Revisor (e a auditoria) olham de novo, agora contra o critério do subitem.
    return "critique" if (state.get("gates") or {}).get("ok") else "fix"
