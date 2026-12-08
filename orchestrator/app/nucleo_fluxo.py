"""O histórico do núcleo, desenhado: cada mudança de degrau (a automática e a da pessoa) vira uma linha, com a estimativa
de quanto ela ganha, e cada linha se desenha como um fluxo, da evidência ao que aconteceu depois. É para a pessoa ver o
núcleo pensar, não para decidir: a meta continua sendo zero intervenção.

Cada linha tem a geração em que entrou. Uma geração é uma volta do núcleo que mudou alguma coisa (ou um pedido da
pessoa): ver as gerações lado a lado mostra quais padrões vão se consolidando (sombra → guarda → aplicado) e quais são
removidos (voltaram pela guarda, ou foram recusados).

    desfecho     de → para
    subiu        sombra → guarda      a evidência bastou; o padrão vale (na metade dos itens, na esteira nova)
    consolidou   guarda → aplicado    a guarda não viu regressão
    voltou       guarda/aplicado → sombra   rollback: o acerto caiu; o padrão só volta com evidência nova
    recusado     → recusado           a pessoa recusou
    reativado    recusado → sombra    a pessoa reativou
    proposto     sombra (proposto)    VVBUILDER_NUCLEO=sombra: o que o núcleo faria
    avaliado     → sombra             a primeira leitura da evidência, ou ela mudou

    GET /api/esteira/nucleo/historico?alvo=&limite=     as linhas, mais novas primeiro
    GET /api/esteira/nucleo/historico/{id}/fluxo        o fluxo da linha: nós, arestas e o mesmo em Mermaid
    GET /api/esteira/nucleo/geracoes?projeto=           cada padrão geração a geração, e o placar de cada geração
    GET /api/esteira/nucleo/projetos                    os projetos lado a lado: como cada um se organizou (os padrões
                                                        consolidados, em prova e removidos) e a eficiência de cada um
"""

from __future__ import annotations

import contextlib
from typing import Any, Iterator

from fastapi import APIRouter, HTTPException

from . import db

router = APIRouter()

_geracao: list[int] = []


@contextlib.contextmanager
def geracao() -> Iterator[None]:
    """Uma volta do núcleo: as linhas gravadas dentro dela dividem a mesma geração."""
    _geracao.append(0)
    try:
        yield
    finally:
        _geracao.pop()


def _proxima() -> int:
    r = db.one("SELECT coalesce(max((evidencia->>'_geracao')::int), 0) AS g FROM nucleo_historico")
    return int((r or {}).get("g") or 0) + 1


def desfecho(de: str | None, para: str, evidencia: dict | None = None) -> str:
    if para == "recusado":
        return "recusado"
    if de == "recusado":
        return "reativado"
    if para == "guarda" and de in (None, "sombra"):
        return "subiu"
    if para == "aplicado":
        return "consolidou"
    if para == "sombra" and de in ("guarda", "aplicado"):
        return "voltou"
    if (evidencia or {}).get("proposto"):
        return "proposto"
    return "avaliado"


def registrar(alvo: str, de: str | None, para: str, motivo: str, evidencia: dict, estimativa: dict, por: str) -> None:
    """Uma linha do histórico. A geração vai na evidência (_geracao): a da volta em curso, ou uma nova para o pedido."""
    if _geracao:
        if not _geracao[-1]:
            _geracao[-1] = _proxima()
        g = _geracao[-1]
    else:
        g = _proxima()
    db.q("""INSERT INTO nucleo_historico (alvo, de, para, motivo, evidencia, estimativa, por) VALUES (%s, %s, %s, %s, %s, %s, %s)""",
         alvo, de, para, motivo, db.j({**evidencia, "_geracao": g}), db.j(estimativa), por)


# ------------------------------------------------------------------ as estimativas (puras)

def _delta(x: Any, y: Any) -> float | None:
    return round((y - x) / x, 4) if isinstance(x, (int, float)) and isinstance(y, (int, float)) and x else None


def estimar_braco(base: dict, braco: dict) -> dict:
    """O que o braço ganha da base na campanha: tokens e custo por acerto, acerto e correções."""
    out: dict[str, Any] = {"fonte": "campanha"}
    for m in ("tokens_por_acerto", "custo_por_acerto", "taxa_acerto", "correcoes_media"):
        if base.get(m) is not None or braco.get(m) is not None:
            out[m] = {"base": base.get(m), "com": braco.get(m), "delta": _delta(base.get(m), braco.get(m))}
    return out


def estimar_receita(hoje: dict, receita: dict) -> dict:
    """O que a receita ganha da esteira de hoje no sintético, por tarefa: valor, acerto, US$ e horas."""
    out: dict[str, Any] = {"fonte": "sintetico"}
    for m in ("valor", "acertou", "usd", "horas"):
        x, y = hoje.get(m), receita.get(m)
        if x is not None and y is not None:
            out[m] = {"base": x, "com": y, "diferenca": round(y - x, 4)}
    return out


def medida(com: list[float], sem: list[float]) -> dict:
    """O que a guarda mediu: o acerto com e sem, e quantos de cada lado."""
    mc = round(sum(com) / len(com), 4) if com else None
    ms = round(sum(sem) / len(sem), 4) if sem else None
    return {"fonte": "guarda", "acerto": {"base": ms, "com": mc, "diferenca": round(mc - ms, 4) if None not in (mc, ms) else None},
            "n_com": len(com), "n_sem": len(sem)}


# ------------------------------------------------------------------ o fluxo de uma linha (puro)

CRITERIO = {
    "campanha": "o braço vence a base: ≥6 combinações válidas, acerto até -5 pp, correções até +0,25 e menos tokens ou US$ por acerto",
    "sintetico": "a poda do Self-Harness: não perde valor nem acerto em nenhum tipo de tarefa e ganha em algum",
    "operacional": "não mexe no código do agente: sobe pelo estudo das intervenções e a guarda acompanha",
    "guarda": "volta se o acerto cair mais de 10 pp contra os sem; aplica depois de 30 itens sem regressão",
    "replay_e_sintetico": "a sombra do ponto ganha da regra no replay dos casos reais (mais valor, sem mais erradas) e acerta mais no sintético",
    "conectoma": "o merge pesa no conectoma real do projeto (passagens pelos nós do merge por item entregue), com itens em paralelo",
    "pessoa": "pedido da pessoa no cartão",
    "do_dono": "muda quem decide: fica com o dono",
    "pede_pessoa": "põe uma pessoa no caminho do item: nunca sobe sozinha",
    "sem_medida": "sem receita no sintético nem braço: falta medir",
}
PROXIMO = {
    "guarda": "a guarda acompanha: aplica após 30 itens sem regressão, volta se o acerto cair >10 pp",
    "aplicado": "vale em todos os itens, ainda acompanhado: volta se cair",
    "sombra": "mede sem mudar nada; só sobe com evidência nova",
    "recusado": "nunca sobe sozinho; só um pedido de reativar",
}


def _fonte(linha: dict) -> tuple[str, str]:
    ev, est = linha.get("evidencia") or {}, linha.get("estimativa") or {}
    if linha.get("por") == "pessoa":
        return "pessoa", "pedido da pessoa"
    if est.get("fonte") == "guarda":
        return "guarda", f"guarda: {est.get('n_com')} itens com, {est.get('n_sem')} sem"
    tipo = ev.get("tipo") or ("campanha" if ev.get("campanha") else "")
    if tipo == "campanha" or ev.get("campanha"):
        return "campanha", f"campanha {ev.get('campanha')} (braço {ev.get('braco')})"
    if tipo == "sintetico":
        return "sintetico", f"sintético {ev.get('mistura', '')}: receita {ev.get('receita')}"
    if tipo == "replay_e_sintetico":
        rp = ev.get("replay") or {}
        return tipo, f"replay de {rp.get('casos')} casos reais e sintético {(ev.get('sintetico') or {}).get('mistura', '')}"
    if tipo == "conectoma":
        m = ev.get("merge") or {}
        return tipo, f"conectoma do projeto: {m.get('por_entrega')} passagens de merge por item ({m.get('entregues')} entregues)"
    if tipo == "operacional":
        return "operacional", f"estudo do DW3: {ev.get('mensagens')} mensagens do dono"
    return tipo or "sem_medida", tipo or "sem evidência"


def _numeros(est: dict) -> str:
    partes = []
    for k, v in est.items():
        if not isinstance(v, dict):
            continue
        if v.get("delta") is not None:
            partes.append(f"{k} {v['delta']:+.0%}")
        elif v.get("diferenca") is not None:
            partes.append(f"{k} {v['diferenca']:+.3g}")
    return ", ".join(partes) or "sem número"


def fluxo(linha: dict, depois: dict | None = None) -> dict:
    """O fluxo de uma linha do histórico: evidência → critério → decisão → estimativa → próximo, e o que aconteceu depois
    (a próxima linha do mesmo alvo), com o caminho tomado marcado."""
    tipo, fonte = _fonte(linha)
    des = desfecho(linha.get("de"), linha["para"], linha.get("evidencia"))
    nos = [
        {"id": "fonte", "tipo": "fonte", "rotulo": fonte},
        {"id": "criterio", "tipo": "criterio", "rotulo": CRITERIO.get(tipo, tipo)},
        {"id": "decisao", "tipo": des, "rotulo": f"{linha.get('de') or 'novo'} → {linha['para']}: {linha.get('motivo', '')}"},
        {"id": "estimativa", "tipo": "estimativa", "rotulo": _numeros(linha.get("estimativa") or {})},
        {"id": "proximo", "tipo": "proximo", "rotulo": PROXIMO.get(linha["para"], "")},
    ]
    arestas = [{"de": a, "para": b, "tomada": True} for a, b in
               (("fonte", "criterio"), ("criterio", "decisao"), ("decisao", "estimativa"), ("estimativa", "proximo"))]
    if linha["para"] in ("guarda", "aplicado"):
        tomou = desfecho(depois.get("de"), depois["para"], depois.get("evidencia")) if depois else None
        for ramo, rot in (("consolidou", "aplicado"), ("voltou", "rollback para sombra")):
            if linha["para"] == "aplicado" and ramo == "consolidou":
                continue
            nos.append({"id": ramo, "tipo": ramo, "rotulo": rot + (f" (geração {(depois.get('evidencia') or {}).get('_geracao')})"
                                                                 if tomou == ramo else "")})
            arestas.append({"de": "proximo", "para": ramo, "tomada": tomou == ramo})
    return {"linha": linha["id"] if "id" in linha else None, "alvo": linha["alvo"], "desfecho": des, "nos": nos,
            "arestas": arestas, "mermaid": mermaid(nos, arestas)}


def mermaid(nos: list[dict], arestas: list[dict]) -> str:
    def rot(s: str) -> str:
        return s.replace('"', "'").replace("\n", " ")[:160]
    linhas = ["flowchart LR"] + [f'  {n["id"]}["{rot(n["rotulo"])}"]' for n in nos]
    linhas += [f'  {a["de"]} {"-->" if a["tomada"] else "-.->"} {a["para"]}' for a in arestas]
    return "\n".join(linhas)


def geracoes(linhas: list[dict]) -> dict:
    """Cada padrão geração a geração (o degrau depois de cada uma) e o placar de cada geração: quantos subiram,
    consolidaram, voltaram ou foram recusados."""
    linhas = sorted(linhas, key=lambda r: r["id"])
    gs = sorted({int((r.get("evidencia") or {}).get("_geracao") or 0) for r in linhas})
    padroes: dict[str, dict] = {}
    placar = {g: {"geracao": g, "subiu": 0, "consolidou": 0, "voltou": 0, "recusado": 0, "reativado": 0, "proposto": 0,
                  "avaliado": 0} for g in gs}
    for r in linhas:
        g = int((r.get("evidencia") or {}).get("_geracao") or 0)
        des = desfecho(r.get("de"), r["para"], r.get("evidencia"))
        placar[g][des] += 1
        p = padroes.setdefault(r["alvo"], {"alvo": r["alvo"], "passos": [], "voltas": 0, "consolidacoes": 0})
        p["passos"].append({"geracao": g, "degrau": r["para"], "desfecho": des, "linha": r["id"]})
        p["voltas"] += des == "voltou"
        p["consolidacoes"] += des == "consolidou"
    for p in padroes.values():
        p["degrau"] = p["passos"][-1]["degrau"]
        p["tendencia"] = ("consolidado" if p["degrau"] == "aplicado" else "removido" if p["degrau"] == "recusado"
                          or (p["degrau"] == "sombra" and p["voltas"]) else "em_prova" if p["degrau"] == "guarda" else "em_sombra")
    return {"geracoes": gs, "placar": [placar[g] for g in gs],
            "padroes": sorted(padroes.values(), key=lambda p: (p["tendencia"], p["alvo"]))}


# ------------------------------------------------------------------ as rotas

def _linhas(alvo: str | None = None, limite: int = 500, projeto: str | None = None) -> list[dict]:
    sufixo = f"%@{projeto}" if projeto else None
    return db.q("""SELECT id, alvo, de, para, motivo, evidencia, estimativa, por, em FROM nucleo_historico
                   WHERE (%s::text IS NULL OR alvo = %s) AND (%s::text IS NULL OR alvo LIKE %s)
                   ORDER BY id DESC LIMIT %s""", alvo, alvo, sufixo, sufixo, limite)


@router.get("/api/esteira/nucleo/historico")
def api_historico(alvo: str | None = None, limite: int = 200) -> dict:
    linhas = _linhas(alvo, max(1, min(limite, 2000)))
    for r in linhas:
        r["desfecho"] = desfecho(r["de"], r["para"], r["evidencia"])
        r["geracao"] = (r["evidencia"] or {}).get("_geracao")
    return {"linhas": linhas}


@router.get("/api/esteira/nucleo/historico/{hid}/fluxo")
def api_fluxo(hid: int) -> dict:
    linha = db.one("SELECT id, alvo, de, para, motivo, evidencia, estimativa, por, em FROM nucleo_historico WHERE id = %s", hid)
    if not linha:
        raise HTTPException(404, "linha do histórico não encontrada")
    depois = db.one("""SELECT id, alvo, de, para, motivo, evidencia, estimativa, por, em FROM nucleo_historico
                       WHERE alvo = %s AND id > %s ORDER BY id LIMIT 1""", linha["alvo"], hid)
    return fluxo(linha, depois)


@router.get("/api/esteira/nucleo/geracoes")
def api_geracoes(projeto: str | None = None, limite: int = 2000) -> dict:
    return geracoes(_linhas(None, max(1, min(limite, 5000)), projeto))


def organizacao(degraus: dict[str, str], dono: list[str]) -> dict:
    """Como o projeto se organizou: cada mudança da esteira nova com o degrau (ou "dono", a que ele ligou à mão)."""
    out: dict[str, list[str]] = {"aplicado": [], "guarda": [], "dono": sorted(dono), "recusado": [], "voltou": []}
    for nome, d in sorted(degraus.items()):
        if nome in dono:
            continue
        if d in ("aplicado", "guarda", "recusado"):
            out[d].append(nome)
        elif d == "voltou":
            out["voltou"].append(nome)
    return out


@router.get("/api/esteira/nucleo/projetos")
def api_projetos(dias: int = 30) -> dict:
    """Os projetos lado a lado: a organização da esteira nova de cada um, as gerações e a eficiência no período."""
    from . import condutancia as cd
    projs = db.q("SELECT id, repo, status, coalesce(mistura, 'dw3') AS mistura, coalesce(esteira_nova, '[]'::jsonb) AS esteira_nova FROM projetos ORDER BY id")
    rows = db.q("""SELECT alvo, degrau, evidencia FROM nucleo_degraus WHERE alvo LIKE 'esteira:%%@%%'""")
    por: dict[str, dict[str, str]] = {}
    for r in rows:
        nome, pid = r["alvo"][len("esteira:"):].rsplit("@", 1)
        por.setdefault(pid, {})[nome] = "voltou" if r["degrau"] == "sombra" and (r["evidencia"] or {}).get("voltou") else r["degrau"]
    jobs = db.q("""
        SELECT j.ticket->>'projeto' AS pid, j.status, j.retries, j.result ? 'delivery' AS delivered, j.result ? 'errada' AS errada,
               greatest(jsonb_array_length(coalesce(j.result->'gate_history', '[]')) - 1, 0) AS fixes,
               extract(epoch FROM (j.updated_at - j.created_at)) / 3600 AS horas,
               (SELECT sum(r.cost_usd) FROM agent_runs r WHERE r.job_id = j.id)::float AS usd
        FROM jobs j WHERE j.ticket->>'kind' = 'projeto' AND j.created_at > now() - make_interval(days => %s)""", dias)
    ef: dict[str, dict] = {}
    for j in jobs:
        e = ef.setdefault(str(j["pid"]), {"jobs": 0, "entregues": 0, "r": [], "fixes": 0, "usd": 0.0, "horas": 0.0})
        e["jobs"] += 1
        e["entregues"] += bool(j["delivered"])
        e["fixes"] += int(j["fixes"] or 0)
        e["usd"] += float(j["usd"] or 0)
        e["horas"] += float(j["horas"] or 0)
        x = cd.resultado(bool(j["delivered"]), j["status"], int(j["fixes"] or 0), int(j["retries"] or 0), bool(j.get("errada")))
        if x is not None:
            e["r"].append(x)
    out = []
    for p in projs:
        e = ef.get(str(p["id"]), {"jobs": 0, "entregues": 0, "r": [], "fixes": 0, "usd": 0.0, "horas": 0.0})
        n = max(1, e["entregues"])
        g = geracoes(_linhas(None, 2000, str(p["id"])))
        out.append({"projeto": p["id"], "repo": p["repo"], "status": p["status"], "mistura": p["mistura"],
                    "organizacao": organizacao(por.get(str(p["id"]), {}), list(p["esteira_nova"] or [])),
                    "geracoes": len(g["geracoes"]), "placar": g["placar"],
                    "eficiencia": {"jobs": e["jobs"], "entregues": e["entregues"],
                                   "acerto": round(sum(e["r"]) / len(e["r"]), 3) if e["r"] else None,
                                   "fixes_por_job": round(e["fixes"] / e["jobs"], 2) if e["jobs"] else None,
                                   "usd_por_entrega": round(e["usd"] / n, 3) if e["entregues"] else None,
                                   "horas_por_entrega": round(e["horas"] / n, 2) if e["entregues"] else None}})
    return {"dias": dias, "projetos": out}

