"""O trem de merge de um projeto (projetos.py): em vez de cada item entrar sozinho e rodar a suíte inteira, os PRs
aprovados esperam na fila e entram em lote, com a suíte pesada uma vez por lote.

Desligado por padrão; liga por projeto (`trem: true` no POST ou no PATCH de /api/projetos), ou pelo núcleo quando o
conectoma do projeto mostra o merge pesando (nucleo_merge.py), e volta sozinho se não aliviar. Com ele:

    gates do item   os grupos `"lote": true` do vvbuilder.json não rodam nos gates do item (worker trem.adiar_lote); os
                    outros grupos rodam como sempre, com o cache.
    deliver         o PR aprovado abre e não entra (graph.deliver): o item fica "no_trem" e a vaga do paralelo é liberada.
    lote            o tick do projeto (conduzir) forma o lote quando há `trem_lote` PRs na fila (4 por padrão), quando o
                    mais antigo espera `trem_espera_s` (600 s por padrão) ou quando nenhum item roda (ninguém mais vem).
    integração      um job "trem" pede ao worker os gates sobre a principal com os PRs do lote na ordem (worker
                    trem.integrar), com todos os grupos. O PR que não junta na principal sai do lote e vira o
                    conflito de sempre; o que só conflita com um PR antes no lote espera o próximo lote.
    passou          os PRs entram na principal na ordem testada, e os itens ficam feitos.
    falhou          a falha se confirma uma vez (o mesmo lote, a mesma base): passou na segunda, era teste instável e o
                    lote entra. Confirmada, a busca binária nos prefixos do lote (sobre a mesma base) acha o primeiro PR que quebra: os de antes
                    dele entram, ele volta ao item com a falha (um job no lugar, como o de conflito, com os grupos de lote
                    nos gates) e os de depois esperam o próximo lote.

O job do trem só roda os gates (sem agente nem gasto de modelo). Se a principal mudou durante o trem (outro merge), o
lote é testado de novo sobre a principal nova (até REFAZER vezes) antes de entrar. O orquestrador que reinicia no meio
retoma o job: os passos que já terminaram não rodam de novo, e o PR que já entrou conta como entrado.
"""

from __future__ import annotations

import time

from . import db, github, replicas

LOTE = 4
ESPERA_S = 600
# Quantas vezes o lote é testado de novo quando a principal muda durante o trem.
REFAZER = 2
# Quanto do texto dos gates que falharam vai para o item que quebrou o lote.
SAIDA_MAX = 1500


def ligado(projeto_id: object) -> bool:
    """O trem vale no projeto: o dono ligou (a coluna trem) ou o núcleo ligou pelo peso do merge (nucleo_merge.py)."""
    if not projeto_id:
        return False
    from . import nucleo_merge
    return bool((db.one("SELECT trem FROM projetos WHERE id = %s", projeto_id) or {}).get("trem")) or nucleo_merge.ligado(projeto_id)


def do_job(ticket: dict) -> bool:
    """O item deste job entrega para o trem (o deliver não junta o PR)."""
    return ticket.get("kind") == "projeto" and ticket.get("fase") != "planejamento" and ligado(ticket.get("projeto"))


def gates_sem_lote(ticket: dict) -> bool:
    """Nos gates do item com o trem, os grupos de lote ficam para o lote; no job que conserta o PR que quebrou o lote
    eles rodam, para o Fixer ver a falha."""
    return do_job(ticket) and not (ticket.get("resolver_conflito") or {}).get("trem")


# ------------------------------------------------------------------ o job do trem

def criar(p: dict, fila: list[dict]) -> int:
    prs = [{"item": i["id"], **{k: i["trem"].get(k) for k in ("pr", "branch", "job_id")}} for i in fila]
    ticket = {"kind": "trem", "projeto": p["id"], "prs": prs, "external_id": f"trem-{p['id']}-{int(time.time())}"}
    lista = ", ".join(f"#{x['pr']} (item {x['item']})" for x in prs)
    job = db.one("""INSERT INTO jobs (title, issue, repo, agent, max_fixes, require_approval, status, ticket)
                    VALUES (%s, %s, %s, 'trem', 0, false, 'running', %s) RETURNING id""",
                 f"[projeto #{p['id']}] Trem de merge: {len(prs)} PR(s)"[:200],
                 f"Integração dos PRs {lista} sobre a principal, com a suíte inteira uma vez.", p["repo"], db.j(ticket))
    assert job is not None
    db.event(job["id"], "info", f"Trem de merge do projeto #{p['id']}: {lista}.")
    db.log("projetos", f"projeto #{p['id']}: trem de merge no job #{job['id']} com {lista}")
    resume(job["id"])
    return job["id"]


def resume(job_id: int) -> None:
    """Conduz (ou retoma, depois de um reinício) o job do trem numa thread desta réplica."""
    if not replicas.spawn(job_id, run, job_id, name=f"trem-{job_id}"):
        db.log("projetos", f"trem #{job_id}: outra réplica já conduz")


def _integrar(job: dict, prs: list[int], base: str | None, n: int) -> dict:
    from .graph import dispatch
    r = dispatch(job, f"trem-{n}", "gates", {"iteration": 1, "integrar": {"prs": prs, "base": base}})
    integ = r.get("integrar") or {}
    if not integ.get("base"):
        raise RuntimeError(f"trem-{n}: o worker não devolveu a integração (worker antigo?)")
    return {**r, "integrar": integ}


def falhas(r: dict) -> list[str]:
    return [k for k, v in (r.get("gates") or {}).items() if isinstance(v, dict) and not v.get("ok")]


def saida(r: dict) -> str:
    partes = [f"{k}: {str(v.get('output') or '')[-SAIDA_MAX:]}" for k, v in (r.get("gates") or {}).items()
              if isinstance(v, dict) and not v.get("ok")]
    return "\n\n".join(partes)[-SAIDA_MAX:]


def culpado(job: dict, incluidos: list[int], base: str, falha: dict, n: int) -> tuple[int, int, dict]:
    """A busca binária nos prefixos: o lote inteiro falhou, a principal sozinha passa (se não passa, o primeiro PR leva
    a culpa). Devolve (índice do PR que quebrou, próximo n, o resultado dos gates que falharam com ele)."""
    lo, hi = 0, len(incluidos)
    while hi - lo > 1:
        meio = (lo + hi) // 2
        n += 1
        r = _integrar(job, incluidos[:meio], base, n)
        ok = bool(r.get("ok")) and r["integrar"].get("incluidos") == incluidos[:meio]
        db.event(job["id"], "info", f"trem-{n}: os {meio} primeiro(s) PR(s) " + ("passaram" if ok else f"falharam ({', '.join(falhas(r)) or 'a integração mudou'})"),
                 f"trem-{n}")
        if ok:
            lo = meio
        else:
            hi, falha = meio, r
    return hi - 1, n, falha


def principal_agora(repo: dict) -> str | None:
    try:
        token = github.installation_token(repo["connection_id"], repo["full_name"])
        return (github.call("GET", f"/repos/{repo['full_name']}/branches/{repo['default_branch']}", token) or {}).get("commit", {}).get("sha")
    except github.GitHubError:
        return None


def run(job_id: int) -> None:
    from .graph import Cancelled, StepFailed

    job = db.one("SELECT id, title, issue, repo, agent, ticket FROM jobs WHERE id = %s", job_id)
    assert job is not None
    repo = db.one("SELECT connection_id, full_name, default_branch FROM repos WHERE name = %s", job["repo"])
    lote = job["ticket"].get("prs") or []
    por_pr = {int(x["pr"]): x for x in lote}
    try:
        res = _trem(job, repo, [int(x["pr"]) for x in lote])
    except Cancelled:
        return
    except (StepFailed, RuntimeError, github.GitHubError) as e:
        db.merge_result(job_id, {"trem": {"erro": str(e)[:500]}})
        db.event(job_id, "error", f"O trem não terminou: {e}. Os PRs seguem na fila para o próximo lote.")
        db.set_job(job_id, status="failed", current_step=None)
        return
    res["itens"] = {str(pr): x["item"] for pr, x in por_pr.items()}
    db.merge_result(job_id, {"trem": res})
    db.event(job_id, "info", f"Trem: entraram {_lista(res['entraram'])}; conflitaram {_lista([c['pr'] for c in res['conflitados']])}; "
             f"quebrou {_lista([res['culpado']['pr']] if res.get('culpado') else [])}; voltam para a fila {_lista(res['voltam'])}.")
    db.set_job(job_id, status="delivered", current_step=None)


def _lista(prs: list) -> str:
    return ", ".join(f"#{p}" for p in prs) or "nenhum"


def _trem(job: dict, repo: dict, prs: list[int]) -> dict:
    n, conflitados = 0, []
    for vez in range(REFAZER + 1):
        n += 1
        r = _integrar(job, prs, None, n)
        integ = r["integrar"]
        conflitados += [c for c in integ.get("conflitados") or [] if c.get("pr") not in {x.get("pr") for x in conflitados}]
        incluidos = [int(p) for p in integ.get("incluidos") or []]
        base = integ["base"]
        res: dict = {"base": base, "conflitados": conflitados, "entraram": [], "voltam": [], "culpado": None}
        if not incluidos:
            return res
        if not r.get("ok"):
            # A falha se confirma uma vez, com o mesmo lote sobre a mesma base, antes de culpar um PR: no DW3 (07/11,
            # job 442) o trem do PR #93 falhou num teste de outro item, sensível ao quadro, que passara com o mesmo
            # código uma hora antes, e a esteira abriu o job 443 para "consertar" um PR certo.
            n += 1
            r2 = _integrar(job, incluidos, base, n)
            if r2.get("ok") and r2["integrar"].get("incluidos") == incluidos:
                db.event(job["id"], "warn", f"trem-{n}: o lote passou na segunda vez ({', '.join(falhas(r))} falhou só na "
                         "primeira): teste instável, o lote entra sem culpar ninguém", f"trem-{n}")
                r = r2
        if r.get("ok"):
            entram, falhou = incluidos, None
        else:
            db.event(job["id"], "info", f"trem-{n}: o lote de {len(incluidos)} PR(s) falhou ({', '.join(falhas(r))}); procurando o "
                     "primeiro que quebra", f"trem-{n}")
            k, n, falha = culpado(job, incluidos, base, r, n)
            entram, falhou = incluidos[:k], {"pr": incluidos[k], "falhou": falhas(falha), "saida": saida(falha), "passo": f"trem-{n}"}
            res["voltam"] = incluidos[k + 1:]
        res["culpado"] = falhou
        agora = principal_agora(repo)
        if entram and agora and agora != base and vez < REFAZER:
            db.event(job["id"], "info", f"A {repo['default_branch']} mudou durante o trem ({base[:10]} → {agora[:10]}): o lote é "
                     "testado de novo sobre ela.")
            prs = [p for p in prs if p not in {c["pr"] for c in conflitados}]
            continue
        # O PR que conflitou só com um PR antes no lote (worker: junta limpo na principal) espera o próximo lote em vez
        # de virar conflito: se o outro entrou, o conflito aparece de verdade contra a principal no próximo; se não,
        # ele junta limpo (DW3, 07/11, trem 457: o #95 virou o job de conflito 460 contra o #93, que nem entrou).
        so_lote = [c for c in res["conflitados"] if c.get("com_lote")]
        if so_lote:
            res["conflitados"] = [c for c in res["conflitados"] if not c.get("com_lote")]
            res["voltam"] = [*res["voltam"], *[int(c["pr"]) for c in so_lote]]
            db.event(job["id"], "info", f"Trem: {_lista([c['pr'] for c in so_lote])} conflitou só com um PR antes no lote e "
                     "espera o próximo lote, sem virar conflito.")
        _juntar(job, repo, entram, res)
        return res
    raise AssertionError("inalcançável")


def _juntar(job: dict, repo: dict, entram: list[int], res: dict) -> None:
    """Os PRs testados entram na ordem. O que o GitHub recusa por conflito vira conflito; o resto (5xx, PR fechado) e os
    de depois voltam para a fila."""
    for i, pr in enumerate(entram):
        try:
            github.merge_pull_request(repo["connection_id"], repo["full_name"], pr, f"{job['title'][:150]}: PR #{pr}")
        except github.GitHubError as e:
            if e.status in (405, 409):
                res["conflitados"].append({"pr": pr, "arquivos": [], "motivo": f"o GitHub não juntou: {str(e)[:200]}"})
                res["voltam"] = [*entram[i + 1:], *res["voltam"]]
            else:
                res["voltam"] = [*entram[i:], *res["voltam"]]
            db.event(job["id"], "error", f"O PR #{pr} não entrou na {repo['default_branch']}: {e}")
            return
        res["entraram"].append(pr)
        db.event(job["id"], "info", f"PR #{pr} juntado na {repo['default_branch']} pelo trem.")


# ------------------------------------------------------------------ no tick do projeto

def fila(p: dict) -> list[dict]:
    """Os itens com o PR esperando o trem, na ordem em que foram aprovados."""
    return sorted([i for i in p["itens"] if i["status"] == "no_trem" and i.get("trem")], key=lambda i: float(i["trem"].get("desde") or 0))


def _jobs(projeto_id: int, status: tuple[str, ...], limite: int = 20) -> list[dict]:
    return db.q("""SELECT id, status, result, extract(epoch FROM updated_at)::float AS em FROM jobs
                   WHERE ticket->>'kind' = 'trem' AND ticket->>'projeto' = %s AND status = ANY(%s) ORDER BY id DESC LIMIT %s""",
                str(projeto_id), list(status), limite) or []


def espera_apos_falha(p: dict) -> float:
    """Depois de lotes que falharam pela máquina, o próximo espera trem_espera_s, dobrando a cada falha seguida (até 2 h)."""
    seguidas, ultima = 0, 0.0
    for j in _jobs(p["id"], ("delivered", "failed", "cancelled")):
        if j["status"] == "delivered":
            break
        seguidas += 1
        ultima = max(ultima, float(j["em"] or 0))
    if not seguidas:
        return 0.0
    espera = int(p.get("trem_espera_s") or ESPERA_S) * 2 ** (min(seguidas, 8) - 1)
    return max(0.0, ultima + min(espera, 7200) - time.time())


def conduzir(p: dict) -> str | None:
    """Aplica os trens que terminaram e, sem trem rodando, forma o próximo lote. Devolve o motivo para parar o projeto."""
    from . import projetos
    if motivo := aplicar(p):
        return motivo
    f = fila(p)
    if not f or _jobs(p["id"], ("queued", "running"), 1):
        return None
    if espera_apos_falha(p) > 0:
        return None
    lote = int(p.get("trem_lote") or LOTE)
    espera = int(p.get("trem_espera_s") if p.get("trem_espera_s") is not None else ESPERA_S)
    # Ninguém mais vem: nenhum item roda nem pode começar (o próximo depende de um destes PRs entrar).
    ninguem = not any(i["status"] == "rodando" for i in p["itens"]) and not projetos.prontos(p["itens"])
    if len(f) >= lote or time.time() - float(f[0]["trem"].get("desde") or 0) >= espera or ninguem:
        criar(p, f[:lote])
    return None


def terminados(projeto_id: int) -> list[dict]:
    """Os trens do projeto que terminaram e ainda não voltaram para os itens, do mais velho ao mais novo."""
    return list(reversed(db.q("""SELECT id, status, result FROM jobs WHERE ticket->>'kind' = 'trem' AND ticket->>'projeto' = %s
                                 AND status IN ('delivered', 'failed', 'cancelled') AND NOT (result ? 'trem_aplicado')
                                 ORDER BY id DESC LIMIT 20""", str(projeto_id)) or []))


def aplicar(p: dict) -> str | None:
    """O resultado de cada trem que terminou volta para os itens: os que entraram ficam feitos, o que conflitou vira o
    conflito de sempre, o que quebrou o lote é consertado no lugar, e os outros seguem na fila."""
    from . import projetos
    feitos, mudou, motivos = [], False, []
    for j in terminados(p["id"]):
        db.q("UPDATE jobs SET result = result || '{\"trem_aplicado\": true}'::jsonb WHERE id = %s", j["id"])
        res = (j.get("result") or {}).get("trem") or {}
        if j["status"] != "delivered":
            continue  # pela máquina: os PRs seguem na fila (espera_apos_falha espaça os próximos)
        por_pr = {int(i["trem"]["pr"]): i for i in p["itens"] if i["status"] == "no_trem" and (i.get("trem") or {}).get("pr")}
        for pr in res.get("entraram") or []:
            if it := por_pr.get(int(pr)):
                it["status"], it["trem"]["entrou"] = "feito", j["id"]
                projetos._entrega(it["job_id"], {"merged": True, "trem": j["id"]})
                db.event(it["job_id"], "info", f"PR #{pr} juntado na principal pelo trem de merge (job #{j['id']}).", "deliver")
                feitos.append(it["id"])
                mudou = True
        volta = [(c.get("pr"), {"status": "conflito"}) for c in res.get("conflitados") or []]
        if c := res.get("culpado"):
            volta.append((c.get("pr"), {"status": "trem", "falhou": c.get("falhou") or [], "saida": str(c.get("saida") or "")}))
        for pr, t in volta:
            it = por_pr.get(int(pr or 0))
            if not it or it["status"] != "no_trem":
                continue
            it["tentativas"].append({"job_id": it["trem"]["job_id"], "branch": it["trem"].get("branch"), "pr": int(pr), "trem": j["id"], **t})
            it["status"], it["job_id"] = "pendente", None
            it.pop("trem", None)
            mudou = True
            db.log("projetos", f"projeto #{p['id']}: o PR #{pr} do item {it['id']} " + ("conflitou no trem" if t["status"] == "conflito"
                   else f"quebrou o lote do trem ({', '.join(t.get('falhou') or [])})") + f" (job #{j['id']}): é consertado no lugar")
            voltas = sum(1 for x in it["tentativas"] if x.get("status") in ("conflito", "trem"))
            if voltas > projetos.CONFLITOS:
                it["status"] = "falhou"
                motivos.append(f"o item {it['id']} voltou do trem de merge {voltas} vezes (último trem: job #{j['id']})")
    if mudou:
        if feitos:
            projetos._reler(p, f"depois do trem ({', '.join(feitos)})")
        projetos._salvar(p)
    return "; ".join(motivos) or None


def estado(p: dict) -> dict:
    """O trem no painel e no GET do projeto: ligado, a fila e o lote que roda."""
    rodando = _jobs(p["id"], ("queued", "running"), 1)
    return {"ligado": bool(p.get("trem")), "lote": int(p.get("trem_lote") or LOTE),
            "espera_s": int(p.get("trem_espera_s") if p.get("trem_espera_s") is not None else ESPERA_S),
            "fila": [{"item": i["id"], "pr": i["trem"].get("pr"), "desde": i["trem"].get("desde")} for i in fila(p)],
            "rodando": rodando[0]["id"] if rodando else None}
