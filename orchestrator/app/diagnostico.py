"""Duas visões prontas, só leitura, para saber o estado de um projeto sem abrir o banco e os logs:

    GET /api/jobs/{id}/diagnostico       por que o job está parado (motivos) e o tempo de cada passo, com a espera na
                                         fila separada da execução e os grupos dos gates
    GET /api/projetos/{id}/diagnostico   por que cada item que não terminou está parado, e o job dele

Os motivos têm um código (para um script) e um texto (para quem lê):

    rodando         um passo roda numa máquina
    fila            o passo espera uma vaga (quantos estão na frente)
    maquina         o job fica na máquina que tem o checkout dele, e ela está ocupada ou fora do ar
    sem_worker      nenhum worker no ar
    drenagem        os workers no ar estão esvaziando para atualizar
    disco           os workers no ar estão sem folga de disco
    vez             o deliver espera a vez da fila de merge (o item com mais conflitos entra antes)
    aprovacao       espera a aprovação humana
    pergunta        o Planner perguntou e espera resposta
    dependencia     o item espera outros itens entrarem
    espera_entrega  o Planner não viu o que fazer: espera outro item entrar
    vaga_projeto    o item pode começar, mas o projeto já roda o máximo de itens juntos
    segurado        o job do item parou no teto (Retomar libera)
    projeto         o projeto não está executando (parado, planejando, concluído)
    terminou        o job ou o item terminou
"""

from __future__ import annotations

from typing import Any

from . import db, drenagem, leases, projetos

def _m(codigo: str, texto: str, **extra: Any) -> dict:
    return {"codigo": codigo, "texto": texto, **extra}


def _workers() -> list[dict]:
    rows = db.q(f"""SELECT name, info, last_seen > now() - make_interval(secs => {leases.LEASE_S}) AS vivo FROM workers""")
    out = []
    for w in rows:
        if not w["vivo"]:
            continue
        disco = ((w["info"] or {}).get("carga") or {}).get("disco") or {}
        out.append({"nome": w["name"], "drenando": drenagem.drenando(w["name"]), "disco_pouco": bool(disco.get("pouco")),
                    "livre_gb": disco.get("livre_gb")})
    return out


def _na_fila(job: dict, t: dict) -> list[dict]:
    vivos = _workers()
    if not vivos:
        return [_m("sem_worker", "nenhum worker no ar")]
    if job.get("worker") and job["worker"] not in {w["nome"] for w in vivos}:
        return [_m("maquina", f"o job está na máquina {job['worker']}, fora do ar; outra pega quando o lease dela vencer")]
    aptos = [w for w in vivos if not w["drenando"] and not w["disco_pouco"]]
    motivos = []
    if not aptos:
        if any(w["drenando"] for w in vivos):
            motivos.append(_m("drenagem", "os workers no ar estão esvaziando para atualizar: " + ", ".join(w["nome"] for w in vivos if w["drenando"])))
        if any(w["disco_pouco"] for w in vivos):
            motivos.append(_m("disco", "sem folga de disco em " + ", ".join(f"{w['nome']} ({w['livre_gb']} GB livres)" for w in vivos if w["disco_pouco"])))
        return motivos
    frente = na_frente(t["id"])
    rodando = db.one("SELECT count(*) AS n FROM tasks WHERE status = 'running'")["n"]
    if job.get("worker") and job["worker"] in {w["nome"] for w in aptos}:
        motivos.append(_m("maquina", f"o job fica na máquina {job['worker']} (o checkout dele está lá)", worker=job["worker"]))
    motivos.append(_m("fila", f"{t['key']} espera vaga há {int(t['espera_s'] or 0)} s: {frente} passo(s) na frente, {rodando} rodando",
                      passo=t["key"], na_frente=frente, espera_s=int(t["espera_s"] or 0)))
    return motivos


def na_frente(task_id: int) -> int:
    """Quantos passos na fila saem antes deste, na mesma ordem do claim (api_worker.ORDEM, com a fila justa)."""
    from .api_worker import ORDEM
    r = db.one(f"""SELECT pos FROM (SELECT t.id, row_number() OVER (ORDER BY {ORDEM}) - 1 AS pos
                                    FROM tasks t JOIN jobs j ON j.id = t.job_id WHERE t.status = 'queued') f WHERE f.id = %s""",
               task_id)
    return int(r["pos"]) if r else 0


def tempos(job_id: int) -> list[dict]:
    """Cada passo do job: a espera na fila (da criação ao claim) e a execução (do claim ao fim, ou até agora)."""
    rows = db.q("""SELECT key, step, status, worker,
                          extract(epoch FROM coalesce(claimed_at, now()) - created_at) AS fila_s,
                          CASE WHEN claimed_at IS NULL THEN NULL ELSE extract(epoch FROM coalesce(finished_at, now()) - claimed_at) END AS execucao_s,
                          result->'gates'->'tests'->'grupos' AS grupos
                   FROM tasks WHERE job_id = %s ORDER BY id""", job_id)
    out = []
    for r in rows:
        item = {"passo": r["key"], "etapa": r["step"], "status": r["status"], "worker": r["worker"],
                "fila_s": round(float(r["fila_s"]), 1) if r["fila_s"] is not None else None,
                "execucao_s": round(float(r["execucao_s"]), 1) if r["execucao_s"] is not None else None}
        if isinstance(r["grupos"], dict) and r["grupos"]:
            item["grupos"] = {n: {"segundos": g.get("segundos"), "ok": g.get("ok"), **({"reaproveitado": g["reaproveitado"]} if g.get("reaproveitado") else {})}
                              for n, g in r["grupos"].items() if isinstance(g, dict)}
        out.append(item)
    return out


def por_etapa(passos: list[dict]) -> dict:
    """A soma por etapa (plan, code, gates, critique, fix, deliver...)."""
    soma: dict[str, dict] = {}
    for p in passos:
        s = soma.setdefault(p["etapa"], {"passos": 0, "fila_s": 0.0, "execucao_s": 0.0})
        s["passos"] += 1
        s["fila_s"] = round(s["fila_s"] + (p["fila_s"] or 0), 1)
        s["execucao_s"] = round(s["execucao_s"] + (p["execucao_s"] or 0), 1)
    return soma


def motivos_do_job(job_id: int) -> list[dict]:
    job = db.one("SELECT id, status, worker, result FROM jobs WHERE id = %s", job_id)
    if job is None:
        return []
    res = job["result"] or {}
    if job["status"] in ("awaiting_approval",):
        return [_m("aprovacao", "espera a aprovação humana no painel")]
    if job["status"] == "awaiting_answer":
        return [_m("pergunta", "o Planner perguntou e espera resposta")]
    if job["status"] not in ("queued", "running"):
        return [_m("terminou", f"o job terminou ({job['status']})")]
    motivos = []
    if vez := res.get("esperando_vez"):
        motivos.append(_m("vez", f"o deliver espera a vez da fila de merge: o item {vez.get('item')} entra antes (desde {vez.get('desde')})",
                          item=vez.get("item")))
    for t in db.q("""SELECT id, key, step, status, worker, extract(epoch FROM now() - created_at) AS espera_s,
                            extract(epoch FROM now() - claimed_at) AS rodando_s FROM tasks
                     WHERE job_id = %s AND status IN ('queued', 'running') ORDER BY id""", job_id):
        if t["status"] == "running":
            motivos.append(_m("rodando", f"{t['key']} roda em {t['worker']} há {int(t['rodando_s'] or 0)} s", passo=t["key"], worker=t["worker"]))
        else:
            motivos += _na_fila(job, t)
    return motivos or [_m("rodando", "o orquestrador está entre um passo e o próximo")]


def job(job_id: int) -> dict | None:
    if not db.one("SELECT 1 FROM jobs WHERE id = %s", job_id):
        return None
    passos = tempos(job_id)
    return {"job": job_id, "motivos": motivos_do_job(job_id), "passos": passos, "por_etapa": por_etapa(passos)}


def _motivos_do_item(p: dict, item: dict) -> list[dict]:
    st = item["status"]
    if st in ("feito", "falhou"):
        return [_m("terminou", f"o item {'entrou' if st == 'feito' else 'falhou'}")]
    if st == "parado":
        return [_m("segurado", f"o job #{item.get('job_id')} parou no teto dele: o Retomar do job libera o item")]
    if st == "rodando" and item.get("job_id"):
        return motivos_do_job(int(item["job_id"]))
    if p["status"] != "executando":
        return [_m("projeto", f"o projeto está {p['status']}" + (f": {p['motivo']}" if p.get("motivo") else ""))]
    por_id = {i["id"]: i for i in p["itens"]}
    k = p["itens"].index(item)
    deps = item["depende_de"] if "depende_de" in item else ([p["itens"][k - 1]["id"]] if k else [])
    faltam = [d for d in deps if d in por_id and por_id[d]["status"] != "feito"]
    faltam += ["|".join(g) for g in item.get("qualquer_de", []) if any(d in por_id for d in g)
               and not any(por_id[d]["status"] == "feito" for d in g if d in por_id)]
    if faltam:
        return [_m("dependencia", f"espera {', '.join(faltam)} entrar", faltam=faltam)]
    if projetos.espera_entrega(item, p["itens"]):
        return [_m("espera_entrega", "o Planner não viu o que fazer na última tentativa: espera outro item entrar")]
    rodando = sum(1 for i in p["itens"] if i["status"] == "rodando")
    return [_m("vaga_projeto", f"pode começar: o projeto já roda {rodando} de {p.get('paralelo') or 1} item(ns) juntos")]


def projeto(projeto_id: int) -> dict | None:
    p = db.one("SELECT * FROM projetos WHERE id = %s", projeto_id)
    if p is None:
        return None
    dono = projetos.dono_da_vez(p["itens"])
    itens = [{"id": i["id"], "titulo": i.get("titulo"), "status": i["status"], "job_id": i.get("job_id"),
              "motivos": _motivos_do_item(p, i)} for i in p["itens"] if i["status"] not in ("feito", "falhou")]
    return {"projeto": projeto_id, "status": p["status"], "vez": dono["id"] if dono else None,
            "aviso_backlog": p.get("aviso_backlog"), "itens": itens}
