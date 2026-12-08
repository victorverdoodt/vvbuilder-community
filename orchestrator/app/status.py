"""Como estamos: o cartão de status do projeto e o vigia de eventos (seção 4.5 do artigo do DW3: 144 das 530 mensagens do
dono eram perguntas de status, e 25 foram avisos que ele deu antes do gerente).

O cartão (GET /api/projetos/{id}/status) é só leitura e vale para todo projeto: feitos e total, o que roda (passo, minutos
nele e a mediana do passo no projeto), a fila, as falhas das últimas 2 h, gasto e teto, o ETA pela vazão das últimas 6 h,
o risco (itens com 2 falhas ou mais) e o que espera uma pessoa. O campo texto é o mesmo cartão em poucas linhas.

O vigia (esteira nova "vigia", ligada por projeto) roda no líder a cada VIGIA_S (padrão 60 s) e grava avisos:

    feito       um item entrou (com o cartão, quando o item fecha um marco)
    falhou      um job do projeto falhou ou foi recusado
    espera      um job do projeto espera uma pessoa (aprovação, teto, botão de parar)
    lento       um passo passou do p90 do mesmo passo no projeto (com pelo menos 5 amostras)
    parado      o projeto parou (o motivo dele)
    resumo      o cartão, a cada RESUMO_H horas (padrão 2)

Cada aviso tem uma chave única (avisos.chave): reiniciar ou ter outra réplica não repete. GET
/api/projetos/{id}/avisos?desde=<id> devolve os novos; com VVBUILDER_AVISOS_URL, cada aviso também vai por POST em JSON
({"content", "text"}: serve ao webhook do Discord e do Slack). O vigia só lê e avisa: não retoma nem cancela nada.
"""

from __future__ import annotations

import json
import os
import time
import urllib.request
from typing import Any

from fastapi import APIRouter, HTTPException

from . import db, esteira_nova, ficha

router = APIRouter()

SCHEMA = """
CREATE TABLE IF NOT EXISTS avisos (
  id serial PRIMARY KEY,
  projeto int NOT NULL,
  tipo text NOT NULL,
  chave text NOT NULL UNIQUE,
  texto text NOT NULL,
  dados jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS avisos_projeto ON avisos (projeto, id);
"""

VIGIA_S = 60
RESUMO_H = 2.0
AVISOS_URL = (os.environ.get("VVBUILDER_AVISOS_URL") or "").strip()
# O passo lento: acima do p90 do mesmo passo no projeto, com pelo menos estas amostras terminadas.
LENTO_AMOSTRAS = 5
FALHOU = ("rejected", "failed", "gates_failed", "release_failed", "release_rejected")
ESPERA = ("awaiting_approval", "awaiting_answer", "budget_exceeded", "paused")


def init() -> None:
    db.script(SCHEMA)
    ficha.init()
    from . import replicas
    replicas.leader_loop("vigia", vigiar, VIGIA_S)


def _p(valores: list[float], q: float) -> float | None:
    if not valores:
        return None
    xs = sorted(valores)
    return xs[min(len(xs) - 1, int(q * len(xs)))]


def tempos_por_passo(projeto_id: int) -> dict[str, dict]:
    """A mediana e o p90 da execução (do claim ao fim, em s) de cada etapa nos passos terminados do projeto."""
    rows = db.q("""SELECT t.step, extract(epoch FROM t.finished_at - t.claimed_at)::float AS s FROM tasks t
                   JOIN jobs j ON j.id = t.job_id WHERE j.ticket->>'kind' = 'projeto' AND j.ticket->>'projeto' = %s
                     AND t.status = 'done' AND t.claimed_at IS NOT NULL AND t.finished_at IS NOT NULL""", str(projeto_id))
    por: dict[str, list[float]] = {}
    for r in rows:
        por.setdefault(r["step"], []).append(float(r["s"]))
    return {k: {"mediana_s": _p(v, 0.5), "p90_s": _p(v, 0.9), "amostras": len(v)} for k, v in por.items()}


def cartao(projeto_id: int) -> dict[str, Any]:
    from . import projetos  # projetos importa vários módulos; aqui só o que o cartão lê

    p = db.one("SELECT * FROM projetos WHERE id = %s", projeto_id)
    if p is None:
        raise HTTPException(404)
    itens = p["itens"] or []
    por_status: dict[str, int] = {}
    for i in itens:
        por_status[i["status"]] = por_status.get(i["status"], 0) + 1
    tempos = tempos_por_passo(projeto_id)
    jobs_rodando = {r["id"]: r for r in db.q(
        """SELECT j.id, j.status, j.current_step, j.ticket->>'item' AS item,
                  (SELECT extract(epoch FROM now() - coalesce(t.claimed_at, t.created_at))::float FROM tasks t
                    WHERE t.job_id = j.id AND t.key = j.current_step) AS no_passo_s,
                  (SELECT t.step FROM tasks t WHERE t.job_id = j.id AND t.key = j.current_step) AS etapa
           FROM jobs j WHERE j.ticket->>'kind' = 'projeto' AND j.ticket->>'projeto' = %s
             AND j.status IN ('queued', 'running', 'awaiting_approval', 'awaiting_answer', 'budget_exceeded', 'paused')""",
        str(projeto_id))}
    rodando = []
    for i in itens:
        if i["status"] != "rodando" or not i.get("job_id"):
            continue
        j = jobs_rodando.get(i["job_id"]) or {}
        t = tempos.get(j.get("etapa") or "") or {}
        rodando.append({"item": i["id"], "titulo": i["titulo"], "job": i["job_id"], "status": j.get("status"),
                        "passo": j.get("current_step"), "no_passo_min": round((j.get("no_passo_s") or 0) / 60, 1),
                        "mediana_min": round(t["mediana_s"] / 60, 1) if t.get("mediana_s") is not None else None,
                        **({"marco": True} if i.get("marco") else {})})
    espera = [{"job": j["id"], "item": j["item"], "status": j["status"]} for j in jobs_rodando.values() if j["status"] in ESPERA]
    falhas = db.q("""SELECT id AS job, ticket->>'item' AS item, status FROM jobs WHERE ticket->>'kind' = 'projeto'
                     AND ticket->>'projeto' = %s AND status = ANY(%s) AND updated_at > now() - interval '2 hours'
                     ORDER BY id DESC LIMIT 20""", str(projeto_id), list(FALHOU))
    entregues_6h = (db.one("""SELECT count(DISTINCT ticket->>'item')::int AS n FROM jobs WHERE ticket->>'kind' = 'projeto'
                              AND ticket->>'projeto' = %s AND status IN ('delivered', 'released')
                              AND updated_at > now() - interval '6 hours'""", str(projeto_id)) or {}).get("n") or 0
    feitos = por_status.get("feito", 0)
    faltam = len(itens) - feitos
    eta_h = round(faltam / (entregues_6h / 6), 1) if entregues_6h and faltam else (0.0 if not faltam else None)
    contam = lambda i: sum(1 for t in i.get("tentativas") or [] if t.get("status") in FALHOU)  # noqa: E731
    risco = [{"item": i["id"], "falhas": contam(i)} for i in itens if i["status"] != "feito" and contam(i) >= 2]
    gasto = projetos.gasto(projeto_id)
    teto = float(p["teto_usd"] or 0)
    prontos = [i["id"] for i in projetos.prontos(itens) if i["status"] == "pendente"]
    c = {"projeto": projeto_id, "repo": p["repo"], "status": p["status"], "motivo": p.get("motivo"),
         "feitos": feitos, "total": len(itens), "por_status": por_status, "rodando": rodando, "fila": prontos,
         "falhas_2h": falhas, "espera": espera, "gasto_usd": round(gasto, 2), "teto_usd": teto,
         "gasto_pct": round(100 * gasto / teto) if teto else None, "entregues_6h": entregues_6h, "eta_h": eta_h, "risco": risco}
    c["texto"] = texto(c)
    return c


def texto(c: dict) -> str:
    """O cartão em poucas linhas, para o aviso e para quem pergunta "como estamos"."""
    linhas = [f"Projeto #{c['projeto']} ({c['repo']}), {c['status']}: {c['feitos']} de {c['total']} itens feitos; "
              f"US$ {c['gasto_usd']:.2f} de {c['teto_usd']:.2f}" + (f" ({c['gasto_pct']}%)" if c.get("gasto_pct") is not None else "") + "."]
    if c.get("motivo") and c["status"] == "parado":
        linhas.append(f"Parado: {c['motivo']}")
    for r in c["rodando"]:
        med = f", mediana {r['mediana_min']:.0f} min" if r.get("mediana_min") is not None else ""
        linhas.append(f"Rodando: item {r['item']} (job #{r['job']}) em {r['passo'] or '?'} há {r['no_passo_min']:.0f} min{med}.")
    if c["fila"]:
        linhas.append(f"Na fila, prontos: {', '.join(map(str, c['fila'][:10]))}.")
    if c["espera"]:
        linhas.append("Esperando uma pessoa: " + ", ".join(f"job #{e['job']} ({e['status']})" for e in c["espera"]) + ".")
    if c["falhas_2h"]:
        linhas.append("Falhas nas últimas 2 h: " + ", ".join(f"item {f['item']} (job #{f['job']}, {f['status']})" for f in c["falhas_2h"][:5]) + ".")
    if c["risco"]:
        linhas.append("Risco: " + ", ".join(f"item {r['item']} com {r['falhas']} falhas" for r in c["risco"]) + ".")
    if c.get("eta_h") is not None and c["feitos"] < c["total"]:
        linhas.append(f"ETA: ~{c['eta_h']:.1f} h, pela vazão das últimas 6 h ({c['entregues_6h']} itens).")
    return "\n".join(linhas)


@router.get("/api/projetos/{projeto_id}/status")
def get_status(projeto_id: int):
    return cartao(projeto_id)


@router.get("/api/projetos/{projeto_id}/avisos")
def get_avisos(projeto_id: int, desde: int = 0, limit: int = 50):
    return db.q("SELECT id, tipo, texto, dados, created_at FROM avisos WHERE projeto = %s AND id > %s ORDER BY id LIMIT %s",
                projeto_id, desde, max(1, min(limit, 200)))


# ------------------------------------------------------------------ vigia

def avisar(projeto_id: int, tipo: str, chave: str, texto_: str, dados: dict | None = None, mandar: bool = True) -> bool:
    """Grava o aviso uma vez por chave e, se for novo (e mandar), manda ao webhook. Devolve se era novo."""
    row = db.one("""INSERT INTO avisos (projeto, tipo, chave, texto, dados) VALUES (%s, %s, %s, %s, %s)
                    ON CONFLICT (chave) DO NOTHING RETURNING id""", projeto_id, tipo, chave, texto_[:4000], db.j(dados or {}))
    if row is None:
        return False
    db.log("vigia", f"projeto #{projeto_id}: {tipo}: {texto_[:300]}")
    if AVISOS_URL and mandar:
        enviar(texto_)
    return True


def enviar(texto_: str) -> None:
    corpo = json.dumps({"content": texto_[:1900], "text": texto_[:3900]}).encode()
    req = urllib.request.Request(AVISOS_URL, data=corpo, headers={"Content-Type": "application/json", "User-Agent": "vvbuilder-vigia"})
    try:
        urllib.request.urlopen(req, timeout=10).read()
    except Exception as e:  # noqa: BLE001 - o aviso fica no banco; só a entrega por fora falhou
        db.log("vigia", f"o webhook dos avisos não respondeu: {e}", "warn")


def eventos(p: dict, c: dict, tempos: dict[str, dict], jobs: list[dict],
            fichas: dict[str, str] | None = None) -> list[tuple[str, str, str, dict]]:
    """Os avisos possíveis agora (tipo, chave, texto, dados); avisar() descarta os que já saíram. Com a ficha do item
    (esteira nova documentar), ela vai junto no aviso de item feito."""
    pid = p["id"]
    out = []
    for i in p["itens"] or []:
        if i["status"] == "feito":
            extra = f"\n\n{c['texto']}" if i.get("marco") else ""
            if (fichas or {}).get(str(i["id"])):
                extra += f"\n\n{fichas[str(i['id'])]}"
            out.append(("feito", f"{pid}:feito:{i['id']}", f"Item {i['id']} entrou: {i['titulo']}." + extra, {"item": i["id"]}))
    for j in jobs:
        if j["status"] in FALHOU:
            out.append(("falhou", f"{pid}:job:{j['id']}:{j['status']}", f"O job #{j['id']} do item {j['item']} terminou em {j['status']}.",
                        {"job": j["id"], "item": j["item"]}))
        elif j["status"] in ESPERA:
            out.append(("espera", f"{pid}:job:{j['id']}:{j['status']}:{j['current_step']}",
                        f"O job #{j['id']} do item {j['item']} espera uma pessoa ({j['status']}, em {j['current_step'] or '?'}).",
                        {"job": j["id"], "item": j["item"]}))
    for r in c["rodando"]:
        t = tempos.get(r.get("etapa") or "") or {}
        if t.get("amostras", 0) >= LENTO_AMOSTRAS and t.get("p90_s") and r.get("no_passo_s", 0) > t["p90_s"]:
            out.append(("lento", f"{pid}:lento:{r['job']}:{r['passo']}",
                        f"O item {r['item']} está há {r['no_passo_s'] / 60:.0f} min em {r['passo']}, acima do p90 do passo no projeto "
                        f"({t['p90_s'] / 60:.0f} min).", {"job": r["job"], "item": r["item"]}))
    if p["status"] == "parado":
        out.append(("parado", f"{pid}:parado:{p.get('motivo') or ''}"[:500], f"O projeto #{pid} parou: {p.get('motivo') or '?'}", {}))
    janela = int(time.time() // (RESUMO_H * 3600))
    out.append(("resumo", f"{pid}:resumo:{janela}", c["texto"], {}))
    return out


def vigiar() -> None:
    for p in db.q("SELECT * FROM projetos WHERE status IN ('planejando', 'executando', 'parado')"):
        if "vigia" not in esteira_nova.ligadas(p["id"]):
            continue
        c = cartao(p["id"])
        tempos = tempos_por_passo(p["id"])
        etapas = {r["job"]: r for r in db.q(
            """SELECT j.id AS job, t.step AS etapa, extract(epoch FROM now() - coalesce(t.claimed_at, t.created_at))::float AS s
               FROM jobs j JOIN tasks t ON t.job_id = j.id AND t.key = j.current_step
               WHERE j.ticket->>'kind' = 'projeto' AND j.ticket->>'projeto' = %s AND j.status = 'running'""", str(p["id"]))}
        for r in c["rodando"]:
            e = etapas.get(r["job"]) or {}
            r["etapa"], r["no_passo_s"] = e.get("etapa"), float(e.get("s") or 0)
        jobs = db.q("""SELECT id, status, current_step, ticket->>'item' AS item FROM jobs WHERE ticket->>'kind' = 'projeto'
                       AND ticket->>'projeto' = %s AND updated_at > now() - interval '1 day'""", str(p["id"]))
        # A primeira volta num projeto grava o que já aconteceu sem mandar: ligar o vigia no meio do projeto não despeja
        # um aviso por item feito. Só o resumo sai.
        primeira = db.one("SELECT 1 AS x FROM avisos WHERE projeto = %s LIMIT 1", p["id"]) is None
        fichas = {} if "documentar" not in esteira_nova.ligadas(p["id"]) else {r["item"]: r["texto"] for r in db.q(
            "SELECT DISTINCT ON (item) item, texto FROM fichas WHERE projeto = %s ORDER BY item, created_at DESC", p["id"])}
        for tipo, chave, txt, dados in eventos(p, c, tempos, jobs, fichas):
            avisar(p["id"], tipo, chave, txt, dados, mandar=not primeira or tipo == "resumo")
