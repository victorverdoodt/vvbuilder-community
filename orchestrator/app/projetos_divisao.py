"""A divisão do item que patina, no lado do projeto (esteira nova dividir; o passo e a detecção em grafo_dividir.py).

O passo dividir do job grava a proposta validada em result.divisao com o estado "pedida". O líder dos projetos, no tick
(o mesmo que salva a lista de itens, para não haver duas escritas disputando), aplica como o gerente fez à mão no DW3
(vvbuilder-DW3#69): o item fica com o primeiro pedaço (o título, a descrição e o critério novos; o id, o job, as
tentativas e quem depende dele ficam), e os outros pedaços entram logo depois dele como itens novos (28b, 28c), com o
depende_de da proposta e "dividido_de", que lhes dá o caderno e as notas do gerente do item. O backlog novo vai para a
principal por um PR do VVBuilder (projeto/backlog.json é arquivo do gerente), aberto sobre o backlog de agora: a
proposta que partiu de outro critério, ou com um id que já existe, não vale. O PR fica sempre aberto para uma pessoa,
que pode editá-lo: dividir muda o critério de pronto, e isso é decisão de quem dirige o projeto (DW3, 05/11: os PRs #71
e #73 entraram sozinhos, o segundo contra a nota "NÃO divida o 62"). Juntado o PR, o projeto segue o backlog da principal na mesma hora (a revisão seguinte já cobra o critério novo, não o antigo), e a
issue do job ganha o critério novo. Se algo falha, ou a pessoa fecha o PR, a divisão fica "falhou" ou "recusada" e o job
segue o caminho de sempre.
"""

from __future__ import annotations

import base64
import json
import time

from . import db, esteira_nova, github, projetos

# Os campos do item que os pedaços novos herdam (as perguntas da auditoria são do critério inteiro: ficam com o item).
HERDA = ("modelo", "modelo_revisor", "modelo_forte", "modelo_visao", "escopo", "revisao_humana", "memoria", "arquitetura",
         "descobrir", "smoke", "recursos_necessarios")
CAMPOS = ("titulo", "descricao", "criterio")


def dividir_backlog(texto: str, item_id: str, subitens: list[dict]) -> str:
    """O backlog.json com o item reduzido ao primeiro pedaço e os outros logo depois dele. O item seguinte que dependia do
    item pela ordem (sem depende_de) passa a depender dele explicitamente, para não esperar os pedaços novos. Os campos
    que o arquivo tem e o VVBuilder não conhece ficam."""
    data = json.loads(texto)
    itens = data["itens"]
    k = next(n for n, i in enumerate(itens) if str(i.get("id") or n + 1) == str(item_id))
    orig = itens[k]
    itens[k] = {**orig, **{c: subitens[0][c] for c in CAMPOS}}
    novos = [{"id": s["id"], **{c: s[c] for c in CAMPOS}, "depende_de": list(s["depende_de"]), "dividido_de": str(item_id),
              **{c: orig[c] for c in HERDA if c in orig}} for s in subitens[1:]]
    if k + 1 < len(itens) and "depende_de" not in itens[k + 1]:
        itens[k + 1]["depende_de"] = [str(item_id)]
    data["itens"] = itens[:k + 1] + novos + itens[k + 1:]
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def abrir_pr(repo: dict, texto: str, titulo: str, corpo: str, sha_do_arquivo: str) -> int:
    """O backlog novo num PR do VVBuilder para a principal (sem juntar). Devolve o número do PR."""
    nome = repo["full_name"]
    token = github.installation_token(repo["connection_id"], nome)
    base = github.call("GET", f"/repos/{nome}/git/ref/heads/{repo['default_branch']}", token)["object"]["sha"]
    branch = f"vvbuilder/dividir-{int(time.time())}"
    github.call("POST", f"/repos/{nome}/git/refs", token, {"ref": f"refs/heads/{branch}", "sha": base})
    github.call("PUT", f"/repos/{nome}/contents/{projetos.BACKLOG}", token,
                {"message": titulo, "branch": branch, "sha": sha_do_arquivo, "content": base64.b64encode(texto.encode()).decode()})
    return int(github.open_pull_request(repo["connection_id"], nome, branch, repo["default_branch"], titulo, corpo)["number"])


def _ler_arquivo(repo: dict) -> tuple[str, str]:
    token = github.installation_token(repo["connection_id"], repo["full_name"])
    r = github.call("GET", f"/repos/{repo['full_name']}/contents/{projetos.BACKLOG}?ref={repo['default_branch']}", token)
    return base64.b64decode(r.get("content") or "").decode(), r["sha"]


def trocar_no_projeto(p: dict, item: dict, novos: list[dict]) -> tuple[list[dict], list[dict]]:
    """A lista de itens do projeto depois da divisão, lida do backlog da principal já com ela (novos, de ler_backlog): o
    item com o título, a descrição e o critério de lá (o status, o job e as tentativas ficam) e os pedaços novos
    ("dividido_de" o item, que o projeto ainda não tem) pendentes logo depois dele. Devolve a lista e os pedaços: o que a
    pessoa mudou no PR antes de juntar é o que vale."""
    por_id = {n["id"]: n for n in novos}
    ja = {i["id"] for i in p["itens"]}
    pedacos = [n for n in novos if n.get("dividido_de") == str(item["id"]) and n["id"] not in ja]
    lista = []
    for i in p["itens"]:
        if i["id"] != item["id"]:
            lista.append(i)
            continue
        lista.append({**i, **{c: por_id[i["id"]][c] for c in CAMPOS if i["id"] in por_id}})
        lista += [{**n, "status": "pendente", "job_id": None, "tentativas": []} for n in pedacos]
    return lista, pedacos


def _issue(issue: str, item_id: str, subitens: list[dict]) -> str:
    primeiro = subitens[0]
    if not subitens[1:]:
        return (f"{issue}\n\n## O critério do item {item_id} foi reduzido\n\nAs rodadas de correção não convergiram, e o resto do "
                "critério já está em outros itens do backlog. Vale daqui em diante o critério abaixo, no lugar do de cima.\n\n"
                f"{primeiro['titulo']}\n\n{primeiro['descricao']}\n\nCritério de pronto: {primeiro['criterio']}\n")
    depois = "\n".join(f"- {s['id']}: {s['titulo']} (critério: {s['criterio']})" for s in subitens[1:])
    return (f"{issue}\n\n## O item {item_id} foi dividido: este job entrega só a primeira parte\n\n"
            "As rodadas de correção não convergiram com o critério inteiro, e a esteira dividiu o item. Vale daqui em diante "
            f"o critério abaixo, no lugar do critério de pronto de cima.\n\n{primeiro['titulo']}\n\n"
            f"{primeiro['descricao']}\n\nCritério de pronto: {primeiro['criterio']}\n\nFica para os próximos itens, que "
            f"dependem deste (não faça agora):\n{depois}\n")


def aplicar(p: dict) -> None:
    """Conduz as divisões dos jobs dos itens rodando do projeto (no tick, antes de olhar o fim de cada item): a pedida abre
    o PR (e junta, quando não precisa de uma pessoa); a que espera revisão aplica quando uma pessoa junta o PR."""
    # A mesma condição do passo (esteira_nova.ligada no grafo_dividir), com o que o núcleo subiu sozinho: no DW3 (07/11,
    # job 425) o núcleo ligou o dividir, o passo gastou o Planner e a proposta ficou "pedida" até ser abandonada, porque
    # aqui só valiam o ambiente e as flags do dono.
    for item in [i for i in p["itens"] if i["status"] == "rodando" and i.get("job_id")]:
        if "dividir" not in esteira_nova.ligadas(p["id"], item["id"]):
            continue
        job = db.one("SELECT id, issue, result FROM jobs WHERE id = %s", item["job_id"]) or {}
        d = (job.get("result") or {}).get("divisao") or {}
        if str(d.get("de")) != str(item["id"]) or d.get("estado") not in ("pedida", "em_revisao"):
            continue
        try:
            if d["estado"] == "pedida":
                if not db.one("""UPDATE jobs SET result = jsonb_set(result, '{divisao,estado}', '"aplicando"') WHERE id = %s
                                 AND result->'divisao'->>'estado' = 'pedida' RETURNING id""", job["id"]):
                    continue  # o passo desistiu de esperar
                d = _pedir(p, item, job, d)
            else:
                d = _revisada(p, item, job, d)
        except Exception as e:
            d = {**d, "estado": "falhou", "erro": str(e)[-500:]}
            db.log("projetos", f"projeto #{p['id']}: a divisão do item {item['id']} (job #{job['id']}) não foi aplicada: {e}", "warn")
        if d is not None:
            db.merge_result(job["id"], {"divisao": d})


def _repo(p: dict) -> dict:
    repo = db.one("SELECT kind, connection_id, full_name, default_branch FROM repos WHERE name = %s", p["repo"])
    if not repo:
        raise ValueError(f"o repositório {p['repo']} não está conectado")
    if repo.get("kind") == "vvpost":
        raise ValueError(f"a divisão do item espera uma pessoa num PR, e {p['repo']} é o workspace do VVPost: divida o item no backlog")
    return repo


def _pedir(p: dict, item: dict, job: dict, d: dict) -> dict:
    """Abre o PR da divisão sobre o backlog da principal de agora e o deixa para uma pessoa (nunca junta)."""
    repo = _repo(p)
    texto, sha = _ler_arquivo(repo)
    subitens = d["subitens"]
    atual = next((i for i in json.loads(texto).get("itens") or [] if str(i.get("id")) == str(item["id"])), None)
    if atual is None:
        raise ValueError(f"o item {item['id']} não está mais no backlog da principal")
    if d.get("criterio_base") and str(atual.get("criterio") or "").strip() != str(d["criterio_base"]).strip():
        # A proposta partiu de outro critério (DW3, 05/11: o 423 recortou o critério de antes do #69).
        raise ValueError(f"o critério do item {item['id']} mudou na principal depois da proposta")
    fixos = [i["id"] for i in p["itens"] if i["status"] in projetos.FIXOS]
    no_arquivo = {str(i.get("id")) for i in json.loads(texto).get("itens") or []}
    if colide := [s["id"] for s in subitens[1:] if s["id"] in no_arquivo or any(i["id"] == s["id"] for i in p["itens"])]:
        raise ValueError(f"os ids {', '.join(colide)} já estão no backlog")
    novo = dividir_backlog(texto, item["id"], subitens)
    projetos.ler_backlog(novo, projetos.LER_ATE, fixos)  # o backlog novo vale (sem ciclo nem id que falta) antes do PR
    ids = ", ".join(s["id"] for s in subitens)
    cobertas = d.get("cobertas") or {}
    titulo = f"Dividir o item {item['id']} em {ids} (patinando)" if subitens[1:] else f"Reduzir o critério do item {item['id']} (patinando)"
    corpo = (f"O job #{job['id']} patinou no item {item['id']}: {d.get('motivo') or ''}.\n\nA esteira (esteira nova `dividir`) propõe "
             "dividir o item em pedaços entregáveis, com dependência; o job segue com o primeiro.\n\n"
             + "\n".join(f"- **{s['id']}** {s['titulo']}" + (f" (depois de {', '.join(s['depende_de'])})" if s["depende_de"] else "")
                         + f": {s['criterio']}" for s in subitens)
             + ("\n\nFrases que outros itens já cobrem: " + ", ".join(f"{n} → {i}" for n, i in cobertas.items()) if cobertas else "")
             + "\n\nDividir muda o critério de pronto: junte este PR para valer (pode editar antes) ou feche para recusar. "
             f"O job #{job['id']} espera. A esteira nunca junta este PR sozinha.")
    pr = abrir_pr(repo, novo, titulo, corpo, sha)
    db.log("projetos", f"projeto #{p['id']}: a divisão do item {item['id']} ({ids}) espera uma pessoa no PR #{pr}", "warn")
    return {**d, "estado": "em_revisao", "pr": pr}


def _revisada(p: dict, item: dict, job: dict, d: dict) -> dict | None:
    """O PR da divisão que espera uma pessoa: juntado, aplica (com o que estiver na principal); fechado, recusada."""
    repo = _repo(p)
    pr = github.pull_request(repo["connection_id"], repo["full_name"], int(d["pr"]))
    if pr.get("merged") or pr.get("merged_at"):
        if not db.one("""UPDATE jobs SET result = jsonb_set(result, '{divisao,estado}', '"aplicando"') WHERE id = %s
                         AND result->'divisao'->>'estado' = 'em_revisao' RETURNING id""", job["id"]):
            return None
        return _aplicar_no_projeto(p, item, job, d, repo)
    if pr.get("state") == "closed":
        db.log("projetos", f"projeto #{p['id']}: o PR #{d['pr']} da divisão do item {item['id']} foi fechado sem juntar", "warn")
        return {**d, "estado": "recusada"}
    return None  # segue esperando


def _aplicar_no_projeto(p: dict, item: dict, job: dict, d: dict, repo: dict) -> dict:
    """O projeto e a issue do job seguem o backlog da principal, já com a divisão juntada."""
    texto, _ = _ler_arquivo(repo)
    novos = projetos.ler_backlog(texto, projetos.LER_ATE, [i["id"] for i in p["itens"] if i["status"] in projetos.FIXOS])
    antes = len(p["itens"])
    p["itens"], pedacos = trocar_no_projeto(p, item, novos)
    if len(p["itens"]) > p["max_itens"]:
        p["max_itens"] = len(p["itens"])
        db.q("UPDATE projetos SET max_itens = %s WHERE id = %s", p["max_itens"], p["id"])
    projetos._salvar(p)
    projetos._relido[p["id"]] = time.monotonic()
    agora = next(i for i in p["itens"] if i["id"] == item["id"])
    subitens = [{"id": i["id"], **{c: i[c] for c in CAMPOS}, "depende_de": list(i.get("depende_de") or [])} for i in [agora, *pedacos]]
    db.q("UPDATE jobs SET issue = %s, updated_at = now() WHERE id = %s", _issue(job.get("issue") or "", item["id"], subitens), job["id"])
    db.log("projetos", f"projeto #{p['id']}: o item {item['id']} patinou ({d.get('motivo') or ''}) e foi dividido em "
           f"{', '.join(s['id'] for s in subitens)} (PR #{d.get('pr')}); o job #{job['id']} segue com a primeira parte "
           f"({antes} → {len(p['itens'])} itens)", "warn")
    return {**d, "estado": "aplicada", "subitens": subitens}
