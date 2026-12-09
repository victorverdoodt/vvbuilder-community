"""O backlog do projeto: a leitura e a validação do backlog.json, o modelo e o escopo por item, as dependências, a vez de quem conflita e o gasto do projeto."""

from __future__ import annotations

import base64
import json
import os
import re

from fastapi import HTTPException

from . import db, faltantes, github, projetos


# ------------------------------------------------------------------ backlog

class BacklogInvalido(ValueError):
    pass


def ler_backlog(texto: str, max_itens: int, conhecidos: tuple[str, ...] | list[str] = ()) -> list[dict]:
    """Os itens de projeto/backlog.json, validados; BacklogInvalido diz o que está errado. conhecidos: ids que já estão no
    projeto (feitos ou rodando) e podem não estar mais no arquivo, para o depende_de apontar para eles."""
    try:
        data = json.loads(texto)
    except ValueError as e:
        raise projetos.BacklogInvalido(f"{projetos.BACKLOG} não é JSON: {e}") from None
    itens = data.get("itens") if isinstance(data, dict) else None
    if not isinstance(itens, list) or not itens:
        raise projetos.BacklogInvalido(f"{projetos.BACKLOG}: falta a lista \"itens\"")
    if len(itens) > max_itens:
        raise projetos.BacklogInvalido(f"{projetos.BACKLOG}: {len(itens)} itens, mais que o máximo do projeto ({max_itens})")
    out, ids = [], set()
    for k, i in enumerate(itens):
        if not isinstance(i, dict):
            raise projetos.BacklogInvalido(f"{projetos.BACKLOG}: o item {k + 1} não é um objeto")
        campos = {c: str(i.get(c) or "").strip() for c in ("id", "titulo", "descricao", "criterio")}
        campos["id"] = campos["id"] or str(k + 1)
        falta = [c for c in ("titulo", "descricao", "criterio") if not campos[c]]
        if falta:
            raise projetos.BacklogInvalido(f"{projetos.BACKLOG}: o item {campos['id']} não tem {', '.join(falta)}")
        if campos["id"] in ids:
            raise projetos.BacklogInvalido(f"{projetos.BACKLOG}: o id {campos['id']} se repete")
        ids.add(campos["id"])
        # Sem o campo, a ordem: depende do anterior (um por vez, como antes do depende_de). A releitura avisa quando essa
        # dependência implícita muda (avisos_implicitos): inserir um item no meio troca o anterior sem ninguém pedir.
        implicito = "depende_de" not in i
        deps, grupos = projetos._deps(i.get("depende_de", [out[-1]["id"]] if out else []), campos["id"])
        out.append({**campos, "titulo": campos["titulo"][:200], "depende_de": deps,
                    # {"qualquer_de": [...]} no depende_de: basta um deles ter entrado (o primeiro de dois caminhos).
                    **({"qualquer_de": grupos} if grupos else {}),
                    **({"depende_implicito": True} if implicito else {}),
                    # Fecha um marco: os gates rodam o comando inteiro, sem o cache dos testes.
                    **({"marco": True} if i.get("marco") is True else {}),
                    # A estimativa do plano: o teto de turnos do Coder do item (graph.teto_por_estimativa).
                    **({"turnos": i["turnos"]} if isinstance(i.get("turnos"), int) and not isinstance(i.get("turnos"), bool)
                       and 5 <= i["turnos"] <= 400 else {}),
                    # "revisao_humana": true segura cada job do item para uma pessoa aprovar no painel (graph.review).
                    **({"revisao_humana": True} if i.get("revisao_humana") is True else {}),
                    # A memória que o job do item pede (recursos.py): só vai para a máquina que comporta.
                    **({"memoria_mb": mb} if (mb := projetos._memoria(i, campos["id"])) else {}),
                    # "arquitetura": "fixa" (o que ele grava depende da máquina) ou "qualquer" (recursos.fixa_arquitetura).
                    **({"arquitetura": i["arquitetura"]} if i.get("arquitetura") in ("fixa", "qualquer") else {}),
                    # "escopo": os caminhos que o item muda (fnmatch); o diff fora deles volta ao Fixer sem o Revisor (worker revisao.py).
                    **({"escopo": esc} if (esc := projetos._escopo(i, campos["id"])) else {}),
                    # "modelo_revisor": o modelo do Revisor só neste item (um mais forte nos itens de marco visual).
                    **({"modelo_revisor": mr} if (mr := projetos._modelo_revisor(i, campos["id"])) else {}),
                    # "modelo": o modelo do Planner, do Coder e do Fixer só neste item (o do projeto fica para o resto).
                    **({"modelo": mi} if (mi := projetos._modelo_revisor(i, campos["id"], "modelo")) else {}),
                    # "modelo_forte": para onde o Fixer sobe depois de rodadas sem avanço (esteira nova escalar_modelo).
                    **({"modelo_forte": mf} if (mf := projetos._modelo_revisor(i, campos["id"], "modelo_forte")) else {}),
                    # "descobrir": true roda o passo discover antes do código (esteira nova descobrir; o marco já roda).
                    **({"descobrir": True} if i.get("descobrir") is True else {}),
                    # "auditoria": perguntas do item para o Auditor da prova, além do checklist (esteira nova criterio_auditado).
                    **({"auditoria": au} if (au := _auditoria(i, campos["id"])) else {}),
                    # "dividido_de": o item de que este saiu quando patinou (esteira nova dividir; projetos_divisao.py).
                    **({"dividido_de": str(i["dividido_de"])[:40]} if i.get("dividido_de") else {}),
                    # "smoke": a evidência barata do item antes da suíte (esteira nova smoke_antes, worker steps.smoke_do_item).
                    **({"smoke": sm} if (sm := projetos._smoke(i, campos["id"])) else {}),
                    # "recursos_necessarios" e "produz" (faltantes.py): o que o item precisa ter à mão antes de começar (a esteira
                    # pede o que falta ao gerente) e o que ele deixa no git além do pedido (o worker exige no PR).
                    **({"recursos_necessarios": rn} if (rn := _faltantes(faltantes.ler_recursos, i, campos["id"])) else {}),
                    **({"produz": pz} if (pz := _faltantes(faltantes.ler_produz, i, campos["id"])) else {}),
                    "status": "pendente", "job_id": None, "tentativas": []})
    validos = ids | set(conhecidos)
    for i in out:
        if fora := [d for d in [*i["depende_de"], *(d for g in i.get("qualquer_de", []) for d in g)] if d not in validos or d == i["id"]]:
            raise projetos.BacklogInvalido(f"{projetos.BACKLOG}: o item {i['id']} depende de {', '.join(fora)}, que não está no backlog")
    if ciclo := projetos._ciclo(out):
        raise projetos.BacklogInvalido(f"{projetos.BACKLOG}: dependências em ciclo ({' → '.join(ciclo)})")
    return out


MODELO = re.compile(r"^[A-Za-z0-9._:/-]{1,120}$")


def _faltantes(ler, item: dict, item_id: str):
    try:
        return ler(item, item_id)
    except faltantes.Invalido as e:
        raise projetos.BacklogInvalido(f"{projetos.BACKLOG}: {e}") from None


# Os passos em que o "modelo" do item vale no lugar do modelo do projeto (o Revisor tem o modelo_revisor).
PASSOS_DO_MODELO_DO_ITEM = ("plan", "code", "fix")


def _modelo_revisor(item: dict, item_id: str, campo: str = "modelo_revisor") -> str | None:
    v = item.get(campo)
    if v is None or v == "":
        return None
    if not isinstance(v, str) or not projetos.MODELO.match(v.strip()):
        raise projetos.BacklogInvalido(f"{projetos.BACKLOG}: o item {item_id}: {campo} é o nome de um modelo (ex. deepseek/deepseek-v4-pro)")
    return v.strip()


def modelo_do_item(projeto_id: object, item_id: object) -> str | None:
    """O "modelo" do item no backlog (Planner, Coder e Fixer); None é o modelo do projeto. Lido a cada passo."""
    if not projeto_id or not item_id:
        return None
    p = db.one("SELECT itens FROM projetos WHERE id = %s", int(projeto_id))
    it = next((i for i in (p or {}).get("itens") or [] if str(i.get("id")) == str(item_id)), None)
    return (it or {}).get("modelo") or None


def _escopo(item: dict, item_id: str) -> list[str] | None:
    v = item.get("escopo")
    if v is None or v == []:
        return None
    if not isinstance(v, list) or not all(isinstance(x, str) and x.strip() and len(x) <= 200 for x in v) or len(v) > 50:
        raise projetos.BacklogInvalido(f"{projetos.BACKLOG}: o item {item_id}: escopo é uma lista de caminhos (ex. [\"src/m2/*\", \"tests/test_m2*\"])")
    return [x.strip() for x in v]


SMOKE_CAMPOS = {"command", "env", "timeoutSeconds", "evidencia", "campo", "falha_se", "parado_s", "progresso"}


def _auditoria(item: dict, item_id: str) -> list[str] | None:
    """As perguntas do item para o Auditor da prova (grafo_auditoria): texto, até 8, cada uma com até 300 caracteres."""
    v = item.get("auditoria")
    if v is None:
        return None
    if not isinstance(v, list) or len(v) > 8 or not all(isinstance(q, str) and 0 < len(q.strip()) <= 300 for q in v):
        raise projetos.BacklogInvalido(f"{projetos.BACKLOG}: o item {item_id}: auditoria é uma lista de até 8 perguntas "
                                       "(texto de até 300 caracteres cada)")
    return [q.strip() for q in v] or None


def _smoke(item: dict, item_id: str) -> dict | None:
    """O "smoke" do item (esteira nova smoke_antes): o comando curto da evidência dele, por cima do smoke do vvbuilder.json.
    Aqui só a forma; o worker confere o resto (manifest.ler_smoke) e o erro vira o gate smoke."""
    v = item.get("smoke")
    if v is None:
        return None
    if not isinstance(v, dict) or set(v) - projetos.SMOKE_CAMPOS or len(json.dumps(v)) > 4000:
        raise projetos.BacklogInvalido(f"{projetos.BACKLOG}: o item {item_id}: smoke é um objeto com {', '.join(sorted(projetos.SMOKE_CAMPOS))} "
                              "(ex. {\"command\": [\"python3\", \"-m\", \"unittest\", \"tests.test_m7_jogo.ProvaTest\"]})")
    return v


def smoke_do_backlog(ticket: dict) -> dict | None:
    """O smoke do item no backlog da principal agora, para os gates (graph.extra_do_passo). O do ticket é o da criação do
    job: o 419 e o 420 do DW3 nasceram antes do smoke entrar no backlog (vvbuilder-DW3#65) e rodavam a suíte inteira com
    a smoke_antes ligada. Sem ler o backlog (GitHub fora, item que saiu do arquivo, smoke inválido), fica o do ticket."""
    item = str(ticket.get("item") or "")
    try:
        p = db.one("SELECT repo FROM projetos WHERE id = %s", int(ticket.get("projeto")))
        repo = db.one("SELECT id, name, kind, connection_id, full_name, default_branch FROM repos WHERE name = %s", (p or {}).get("repo"))
        if not item or not repo or not (repo.get("connection_id") or repo.get("kind") == "vvpost"):
            return ticket.get("smoke_item")
        itens = (json.loads(projetos.backlog_do_repo(repo)) or {}).get("itens") or []
        it = next((i for k, i in enumerate(itens) if isinstance(i, dict) and str(i.get("id") or k + 1).strip() == item), None)
        if it is None:
            return ticket.get("smoke_item")
        return projetos._smoke(it, item)
    except (projetos.BacklogInvalido, github.GitHubError, ValueError, TypeError, UnicodeDecodeError) as e:
        db.log("projetos", f"projeto #{ticket.get('projeto')}: o smoke do item {item} não foi relido do backlog (fica o da criação "
               f"do job): {e}", "warn")
        return ticket.get("smoke_item")


def _modelo_revisor_dos_itens(projeto_id: int, modelos: dict[str, str]) -> None:
    ruins = [k for k, v in modelos.items() if v and not projetos.MODELO.match(str(v).strip())]
    if ruins or len(modelos) > 200:
        raise HTTPException(422, f"modelo_revisor_itens: nome de modelo inválido nos itens {', '.join(ruins[:10])}")
    with db.pool.connection() as c, c.transaction():
        row = c.execute("SELECT itens FROM projetos WHERE id = %s FOR UPDATE", (projeto_id,)).fetchone()
        itens = list(row["itens"] or [])
        faltam = [k for k in modelos if not any(str(i.get("id")) == str(k) for i in itens)]
        if faltam:
            raise HTTPException(422, f"modelo_revisor_itens: itens que não estão no projeto: {', '.join(faltam[:10])}")
        for i in itens:
            if str(i.get("id")) in modelos:
                v = str(modelos[str(i["id"])] or "").strip()
                if v:
                    i["modelo_revisor"] = v
                else:
                    i.pop("modelo_revisor", None)
        c.execute("UPDATE projetos SET itens = %s WHERE id = %s", (db.j(itens), projeto_id))


def modelo_revisor(projeto_id: object, item_id: object) -> str | None:
    """O modelo do Revisor de um job do projeto agora: o do item no backlog, senão o do projeto (None é o modelo do
    projeto). Lido a cada revisão, para valer no job que já está rodando."""
    if not projeto_id:
        return None
    p = db.one("SELECT modelo_revisor, itens FROM projetos WHERE id = %s", int(projeto_id))
    if not p:
        return None
    it = next((i for i in p.get("itens") or [] if str(i.get("id")) == str(item_id)), None) if item_id else None
    return (it or {}).get("modelo_revisor") or p.get("modelo_revisor") or None


def _deps(valor: object, item_id: str) -> tuple[list[str], list[list[str]]]:
    """O depende_de do arquivo: os ids que todos precisam ter entrado e os grupos {"qualquer_de": [...]}, dos quais basta um."""
    erro = projetos.BacklogInvalido(f"{projetos.BACKLOG}: o depende_de do item {item_id} não é uma lista de ids (ou de {{\"qualquer_de\": [ids]}})")
    if not isinstance(valor, list):
        raise erro

    def id_(d: object) -> str:
        if isinstance(d, bool) or not isinstance(d, (str, int)) or not str(d).strip():
            raise erro
        return str(d).strip()

    todos, grupos = [], []
    for d in valor:
        if isinstance(d, dict):
            g = d.get("qualquer_de")
            if set(d) != {"qualquer_de"} or not isinstance(g, list) or not g:
                raise erro
            grupos.append(list(dict.fromkeys(id_(x) for x in g)))
        else:
            todos.append(id_(d))
    return list(dict.fromkeys(todos)), grupos


def avisos_implicitos(atuais: list[dict], novos: list[dict]) -> list[str]:
    """Os itens pendentes cuja dependência implícita (sem depende_de no arquivo: o item anterior) mudou nesta releitura."""
    velhos = {i["id"]: i for i in atuais if i["status"] == "pendente"}
    out = []
    for n in novos:
        v = velhos.get(n["id"])
        if v is not None and n.get("depende_implicito") and v.get("depende_de") != n["depende_de"]:
            antes, agora = ", ".join(v.get("depende_de") or []) or "nada", ", ".join(n["depende_de"]) or "nada"
            out.append(f"o item {n['id']} não tem depende_de no backlog e passou a depender de {agora} (antes: {antes}); "
                       "se não era isso, escreva o depende_de dele")
    return out


def _ciclo(itens: list[dict]) -> list[str]:
    """Um ciclo no depende_de (a lista de ids, fechando no primeiro), ou [] se não houver. Um grupo qualquer_de conta
    como aresta para cada um (mais rigoroso que o necessário, e simples de explicar)."""
    deps = {i["id"]: [d for d in [*i.get("depende_de", []), *(x for g in i.get("qualquer_de", []) for x in g)] if d != i["id"]] for i in itens}
    cor: dict[str, int] = {}

    def visita(n: str, caminho: list[str]) -> list[str]:
        cor[n] = 1
        for d in deps.get(n, []):
            if cor.get(d) == 1:
                return caminho[caminho.index(d):] + [d] if d in caminho else [n, d]
            if d in deps and not cor.get(d) and (c := visita(d, caminho + [d])):
                return c
        cor[n] = 2
        return []

    for n in deps:
        if not cor.get(n) and (c := visita(n, [n])):
            return c
    return []


# Os campos de configuração que o item rodando ou parado pega do arquivo relido: o modelo, o Revisor, o smoke e a auditoria
# lidos a cada passo (DW3, 05/11: o "modelo" do item 28 entrou na main com o 423 rodando e não valia até o item sair).
# O título, a descrição e o critério também: o item recortado na principal enquanto roda (o 28 do DW3 no #69) passa a
# valer para o job dele na próxima releitura, e a divisão automática parte do critério de agora (grafo_dividir).
CAMPOS_VIVOS = ("modelo", "modelo_revisor", "modelo_forte", "smoke", "auditoria", "titulo", "descricao", "criterio")


def _com_campos_vivos(item: dict, novo: dict | None) -> dict:
    if novo is None or item["status"] not in ("rodando", "parado"):
        return item
    out = {k: v for k, v in item.items() if k not in CAMPOS_VIVOS}
    return {**out, **{k: novo[k] for k in CAMPOS_VIVOS if k in novo}}


def juntar(atuais: list[dict], novos: list[dict], max_itens: int, fixos_st: tuple[str, ...] | None = None) -> list[dict]:
    """O backlog depois de um item: os feitos e o que está rodando ficam como estão (o rodando e o parado com os
    CAMPOS_VIVOS do arquivo); o resto vem do arquivo, na ordem dele. fixos_st: os status que ficam (padrão FIXOS; com o
    projeto parado ou com item que falhou, também o "falhou", que só uma pessoa devolve à fila)."""
    por_id = {n["id"]: n for n in novos}
    fixos = [_com_campos_vivos(i, por_id.get(i["id"])) for i in atuais if i["status"] in (fixos_st or projetos.FIXOS)]
    ids = {i["id"] for i in fixos}
    velhos = {i["id"]: i for i in atuais}
    resto = [{**n, "tentativas": velhos[n["id"]]["tentativas"]} if n["id"] in velhos else n for n in novos if n["id"] not in ids]
    return (fixos + resto)[:max(max_itens, len(fixos))]


# A vez no merge (graph.esperar_a_vez): o item que já conflitou VEZ_CONFLITOS vezes segura os merges dos vizinhos até
# entrar, por no máximo VEZ_MAX_S. O M3 do DW3 foi aprovado 3 vezes e conflitou 3 vezes no deliver, um vizinho entrando antes
# em cada uma. 0 desliga.
VEZ_CONFLITOS = int(os.environ.get("VVBUILDER_PROJETO_VEZ_CONFLITOS") or "2")
VEZ_MAX_S = 7200


# O conflito adiantado (VVBUILDER_ADIANTAR_CONFLITOS, 1; adiantar_conflitos no projeto vale acima): o item aprovado que
# conflitou abre o job de resolução no próximo tick, fora das vagas do paralelo, e o item que espera a vez no merge ensaia o
# merge com a principal a cada item que entra (graph.ensaiar_merge), para o conflito aparecer e ser resolvido antes da vez.
ADIANTAR_CONFLITOS = (os.environ.get("VVBUILDER_ADIANTAR_CONFLITOS") or "1") != "0"


def adiantar_conflitos(p: dict | None) -> bool:
    v = (p or {}).get("adiantar_conflitos")
    return projetos.ADIANTAR_CONFLITOS if v is None else bool(v)


def n_conflitos(item: dict) -> int:
    return sum(1 for t in item.get("tentativas") or [] if t.get("status") == "conflito")


def dono_da_vez(itens: list[dict]) -> dict | None:
    """O item que segura a vez no merge: o que mais conflitou (de VEZ_CONFLITOS para cima) e ainda não entrou; no empate,
    o primeiro do backlog."""
    if projetos.VEZ_CONFLITOS <= 0:
        return None
    candidatos = [i for i in itens if i.get("status") not in ("feito", "falhou") and projetos.n_conflitos(i) >= projetos.VEZ_CONFLITOS]
    return max(candidatos, key=projetos.n_conflitos) if candidatos else None


def prontos(itens: list[dict]) -> list[dict]:
    """Os pendentes que podem começar: tudo de que dependem já entrou. Item antigo (sem depende_de) segue a ordem."""
    por_id = {i["id"]: i for i in itens}
    out = []
    for k, i in enumerate(itens):
        if i["status"] != "pendente":
            continue
        deps = i["depende_de"] if "depende_de" in i else ([itens[k - 1]["id"]] if k else [])
        # Dependência que saiu do backlog (cortada no máximo de itens) não segura ninguém; num grupo qualquer_de, basta um
        # feito (ou nenhum dele ainda no backlog).
        grupos_ok = all(any(por_id[d]["status"] == "feito" for d in g if d in por_id) or not any(d in por_id for d in g)
                        for g in i.get("qualquer_de", []))
        if all(por_id[d]["status"] == "feito" for d in deps if d in por_id) and grupos_ok and not projetos.espera_entrega(i, itens):
            out.append(i)
    # O que já conflitou vai primeiro: o PR dele já foi aprovado, e cada volta para a fila é mais chance de outro entrar antes.
    return sorted(out, key=lambda i: -projetos.n_conflitos(i))


def espera_entrega(item: dict, itens: list[dict]) -> bool:
    """O item cuja última tentativa terminou sem nada a fazer espera outro item entrar antes de rodar de novo: rodar já
    daria a mesma resposta."""
    ultima = (item.get("tentativas") or [None])[-1]
    if not ultima or ultima.get("status") != "nada_a_fazer":
        return False
    return sum(1 for i in itens if i["status"] == "feito") <= int(ultima.get("feitos") or 0)


def backlog_do_repo(repo: dict) -> str:
    if repo.get("kind") == "vvpost":
        # O repositório do workspace do VVPost: a principal fica no orquestrador (principal_vvpost.py), sem GitHub.
        from . import principal_vvpost
        return principal_vvpost.ler(repo, projetos.BACKLOG)
    token = github.installation_token(repo["connection_id"], repo["full_name"])
    r = github.call("GET", f"/repos/{repo['full_name']}/contents/{projetos.BACKLOG}?ref={repo['default_branch']}", token)
    return base64.b64decode(r.get("content") or "").decode()
