"""O Revisor do plano (esteira nova plano_revisado), em sombra: um par de olhos sem a conversa do Planner confere o plano
antes do Coder.

Do elephant-goldfish do Google (avaliado em 08/11): quem escreve tem o contexto todo, e quem revisa começa sem ele, só
com o documento e o código que ele cita. O Revisor do código já é assim; o plano não tinha esse olhar, só a tabela dos
testes do critério (grafo_criterio.py). Este passo é um "plan" numa sessão nova (prompts/prontidao.md) que confere:

    zero decisões         o plano não deixa escolha de desenho para o Coder
    arquivos que existem  o que o plano cita existe no repositório (o que ele cria não conta)
    simples               o plano não constrói o que já existe nem o que a issue não pede

Em sombra: o veredito e os achados ficam em jobs.result.plano_revisao e nos eventos, e o plano segue igual para o Coder.
A falha só vira evento. O passo roda entre o plano e o Coder, na pasta do job, e o Coder espera por ele: em paralelo,
os dois mexeriam na mesma pasta (o passo de plano do worker volta a árvore à ponta da branch no fim, e o que o Revisor
escrevesse sai com isso). O tempo dele entra na conta junto com o custo.

O modelo erra caminho e inventa ausência: cada "arquivo inexistente" é conferido contra o índice do código do repositório
(codigo.py, o último commit indexado), e o que existe lá é um falso positivo, gravado em conferencia. GET
/api/esteira/plano-revisao mostra, por veredito, os jobs, a entrega, as rodadas de correção e o custo do passo, a fração
de "refazer" e a taxa de falsos positivos. Prever (refazer com mais rodadas que pronto) é a condição para continuar; para
valer, é a escada de sempre: o Planner refaz com os achados num braço contra a sombra, julgado por entrega, rodadas e
custo (com o passo).
"""

from __future__ import annotations

import json
import re

from fastapi import APIRouter

from . import db, esteira_nova, graph

router = APIRouter()
NOME = "plano_revisado"
CHAVE = "plano_revisao"
_JSON = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S)


def ler(texto: str) -> dict | None:
    """O último bloco JSON com o veredito (ou a resposta inteira, se for só o JSON)."""
    for bruto in [*reversed(_JSON.findall(str(texto or ""))), str(texto or "").strip()]:
        try:
            d = json.loads(bruto)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("veredito") in ("pronto", "refazer"):
            listas = {k: [str(x)[:300] for x in (d.get(k) or []) if str(x).strip()][:20]
                      for k in ("decisoes_abertas", "arquivos_inexistentes", "simplificar")}
            veredito = "refazer" if listas["decisoes_abertas"] or listas["arquivos_inexistentes"] else d["veredito"]
            return {"veredito": veredito, **listas, "resumo": str(d.get("resumo") or "")[:300]}
    return None


_CAMINHO = re.compile(r"[\w.\-]+(?:/[\w.\-]+)*\.\w+|[\w.\-]+(?:/[\w.\-]+)+")


def conferir(repo: str, itens: list[str]) -> dict:
    """Os "arquivos inexistentes" do Revisor contra o índice do código: os que existem são falsos positivos."""
    if not itens:
        return {}
    from . import codigo
    commit, _ = codigo.commit_da_busca(repo, None)
    if not commit:
        return {"sem_indice": True}
    out: dict[str, list[str]] = {"existem": [], "nao_existem": [], "sem_caminho": []}
    for item in itens:
        m = _CAMINHO.search(item.replace("`", ""))
        if not m:
            out["sem_caminho"].append(item)
            continue
        cam = m.group(0).lstrip("./")
        achou = db.one("""SELECT 1 FROM code_files WHERE repo = %s AND commit = %s AND (path = %s OR path LIKE %s) LIMIT 1""",
                       repo, commit, cam, f"%/{cam}")
        out["existem" if achou else "nao_existem"].append(cam)
    return {**out, "commit": commit}


def sombra(job: dict, plano: str) -> dict | None:
    """Revisa o plano numa sessão nova, sem mudar nada do que segue. Devolve o que gravou (None fora da esteira nova)."""
    ticket = graph._ticket(job)
    if not plano.strip() or ticket.get("resolver_conflito") or not esteira_nova.ligada(ticket, NOME):
        return None
    try:
        r = graph.dispatch(job, "plan-revisao", "plan", {"prompt": graph.prompt(
            "prontidao", title=job["title"], issue=job["issue"], plano=str(plano)[-12000:])})
    except graph.StepFailed as e:
        db.event(job["id"], "warn", f"O Revisor do plano (sombra) não rodou ({e}); o plano segue igual.", "plan-revisao")
        return None
    out = ler(str(r.get("plan") or ""))
    if out is None:
        db.event(job["id"], "warn", "O Revisor do plano (sombra) não terminou com o JSON do veredito; o plano segue igual.", "plan-revisao")
        out = {"veredito": None}
    elif out["arquivos_inexistentes"]:
        try:
            out["conferencia"] = conferir(job.get("repo") or "", out["arquivos_inexistentes"])
        except Exception as e:  # noqa: BLE001 - a conferência é medida, não decide nada
            out["conferencia"] = {"erro": str(e)[:200]}
    db.merge_result(job["id"], {CHAVE: {**out, "sombra": True}})
    if out.get("veredito"):
        partes = [f"{len(out[k])} {k.replace('_', ' ')}" for k in ("decisoes_abertas", "arquivos_inexistentes", "simplificar") if out[k]]
        db.event(job["id"], "info", f"Revisor do plano (sombra): {out['veredito']}" + (f" ({', '.join(partes)})" if partes else "")
                 + (f". {out['resumo']}" if out["resumo"] else "") + ". O plano segue igual para o Coder.", "plan-revisao")
    return out


@router.get("/api/esteira/plano-revisao")
def resumo(dias: int = 30) -> dict:
    """Os jobs com o veredito da sombra, por veredito: quantos, quantos entregaram, as rodadas de correção e o custo do
    passo. "refazer" com mais rodadas que "pronto" é o sinal de que o Revisor do plano vê o que importa."""
    rows = db.q("""
        SELECT j.result->'plano_revisao'->>'veredito' AS veredito, count(*) AS jobs,
               count(*) FILTER (WHERE j.result ? 'delivery' AND NOT j.result ? 'errada') AS entregues,
               avg(greatest(jsonb_array_length(coalesce(j.result->'gate_history', '[]')) - 1, 0))::float AS rodadas,
               avg((SELECT sum(r.cost_usd) FROM agent_runs r WHERE r.job_id = j.id AND r.step = 'plan-revisao'))::float AS usd_passo,
               sum(jsonb_array_length(coalesce(j.result->'plano_revisao'->'conferencia'->'existem', '[]')))::int AS falsos,
               sum(jsonb_array_length(coalesce(j.result->'plano_revisao'->'conferencia'->'existem', '[]'))
                   + jsonb_array_length(coalesce(j.result->'plano_revisao'->'conferencia'->'nao_existem', '[]')))::int AS conferidos
        FROM jobs j WHERE j.result ? 'plano_revisao' AND j.created_at > now() - make_interval(days => %s)
          AND j.status NOT IN ('queued', 'running', 'awaiting_approval', 'awaiting_answer', 'paused')
        GROUP BY 1 ORDER BY 1""", dias)
    total = sum(r["jobs"] for r in rows if r["veredito"]) or 0
    refazer = sum(r["jobs"] for r in rows if r["veredito"] == "refazer")
    falsos, conferidos = sum(r["falsos"] or 0 for r in rows), sum(r["conferidos"] or 0 for r in rows)
    return {"dias": dias, "fracao_refazer": round(refazer / total, 4) if total else None,
            "falsos_positivos": round(falsos / conferidos, 4) if conferidos else None,
            "por_veredito": [{**r, "rodadas": round(r["rodadas"] or 0, 2), "usd_passo": round(r["usd_passo"] or 0, 4)} for r in rows]}
