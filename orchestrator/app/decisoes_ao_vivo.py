"""As decisões da esteira ao vivo: o grafo dos passos com os pontos de decisão pendurados, para ver a esteira escolher.

    GET /api/decisoes/grafo?dias=N&projeto=P o retrato (projeto ou repo filtram: cada projeto aprende a sua esteira): os passos, os pontos de cada um e as decisões mais novas
    GET /api/decisoes/grafo/stream?dias=N    o mesmo retrato em Server-Sent Events (evento "estado")

O terminal (scripts/decisoes.py) desenha este retrato. Cada ponto traz quantas decisões teve na janela, quantas a sombra
discordou da regra, a recompensa das fechadas e a decisão mais nova; o ponto que ainda não tem registro aparece com a
fase do plano em que entra. O aviso é o vvb_decisao (gatilho decisoes_notify, abaixo), que replicas.py escuta: a
decisão gravada ou fechada redesenha na hora.
"""

from __future__ import annotations

import asyncio
import json
import threading

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse

from . import db, decisoes, replicas

router = APIRouter()

TICK_S = 10.0
PING_S = 15.0
FEED = 14

# Os passos na ordem do grafo, e a fila do projeto antes deles.
PASSOS = [("fila", "Fila"), ("plan", "Plano"), ("code", "Código"), ("gates", "Gates"), ("fix", "Fixer"),
          ("critique", "Revisor"), ("review", "Revisão"), ("deliver", "Entrega")]
# Os pontos de decisão do plano (esteira-adaptativa): o passo em que cada um decide e a fase em que entra.
PONTOS = [
    {"id": "repetir", "no": "fila", "nome": "D1 repetir", "fase": 1},
    {"id": "fila", "no": "fila", "nome": "D4 ordem da fila", "fase": 2},
    {"id": "proximo", "no": "fila", "nome": "D6 próximo item", "fase": 5},
    {"id": "forma", "no": "plan", "nome": "D11 forma da esteira", "fase": 6},
    {"id": "modelo", "no": "code", "nome": "D3 modelo", "fase": 4},
    {"id": "esforco", "no": "code", "nome": "D7 esforço", "fase": 4},
    {"id": "prompt", "no": "code", "nome": "D12 prompt", "fase": 7},
    {"id": "contexto", "no": "code", "nome": "D13 contexto do passo", "fase": 1},
    {"id": "triagem", "no": "gates", "nome": "Triagem da falha", "fase": 1},
    {"id": "recursos", "no": "gates", "nome": "D4 CPUs", "fase": 2},
    {"id": "vagas", "no": "gates", "nome": "D4 vagas dos grupos pesados", "fase": 2},
    {"id": "falhar_cedo", "no": "gates", "nome": "Falhar cedo", "fase": 2},
    {"id": "tempo", "no": "gates", "nome": "D5 tempo limite", "fase": 3},
    {"id": "testes", "no": "gates", "nome": "D9 quais testes", "fase": 3},
    {"id": "cortar", "no": "fix", "nome": "D8 cortar o Fixer", "fase": 5},
    {"id": "dividir", "no": "fix", "nome": "D2 dividir", "fase": 5},
    {"id": "revisao", "no": "critique", "nome": "D10 aprovar", "fase": 4},
]

SCHEMA = """
-- A decisão foi gravada ou fechou: o grafo das decisões redesenha na hora (replicas.py escuta vvb_decisao).
CREATE OR REPLACE FUNCTION decisoes_notify() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' OR NEW.status IS DISTINCT FROM OLD.status THEN
    PERFORM pg_notify('vvb_decisao', NEW.ponto || ':' || NEW.id);
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS decisoes_notify ON decisoes;
CREATE TRIGGER decisoes_notify AFTER INSERT OR UPDATE ON decisoes FOR EACH ROW EXECUTE FUNCTION decisoes_notify();
"""

_ouvintes: set[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = set()
_lock = threading.Lock()


def init() -> None:
    db.script(SCHEMA)
    replicas.on("vvb_decisao", _acordar)


def _acordar(_payload: str) -> None:
    with _lock:
        ouvintes = list(_ouvintes)
    for loop, ev in ouvintes:
        try:
            loop.call_soon_threadsafe(ev.set)
        except RuntimeError:
            pass


def montar(resumo: dict, recentes: list[dict]) -> dict:
    """O retrato a partir do resumo por ponto (decisoes.resumo) e das decisões mais novas. Puro, para testar sem banco."""
    por_ponto = {p["ponto"]: p for p in resumo.get("pontos") or []}
    conhecidos = {p["id"] for p in PONTOS}
    # Ponto gravado que o mapa ainda não conhece entra na fila, para não sumir do desenho.
    extras = [{"id": k, "no": "fila", "nome": k, "fase": None} for k in por_ponto if k not in conhecidos]
    pontos = []
    for p in [*PONTOS, *extras]:
        r = por_ponto.get(p["id"]) or {}
        ultima = next((d for d in recentes if d["ponto"] == p["id"]), None)
        total = int(r.get("total") or 0)
        pontos.append({**p, "total": total, "discordou": int(r.get("discordou") or 0), "fechadas": int(r.get("fechadas") or 0),
                       "recompensa": r.get("recompensa"), "recompensa_quando_discordou": r.get("recompensa_quando_discordou"),
                       "situacao": "ativo" if total else ("registrando" if p["id"] in decisoes.PONTOS else "planejado"),
                       "ultima": _resumo_decisao(ultima) if ultima else None})
    return {"dias": resumo.get("dias"), "projeto": resumo.get("projeto"), "repo": resumo.get("repo"), "passos": [{"id": i, "nome": n} for i, n in PASSOS], "pontos": pontos,
            "feed": [_resumo_decisao(d) for d in recentes[:FEED]],
            "ultima_id": max((d["id"] for d in recentes), default=0)}


def _resumo_decisao(d: dict) -> dict:
    ctx = d.get("contexto") or {}
    return {"id": d["id"], "ponto": d["ponto"], "projeto": d.get("projeto"), "repo": d.get("repo"), "job_id": d.get("job_id"), "task_key": d.get("task_key"), "item": d.get("item"),
            "escolha": d.get("escolha"), "regra": d.get("escolha_regra"), "sombra": d.get("escolha_modelo"),
            "politica": d.get("politica"), "status": d.get("status"), "recompensa": d.get("recompensa"),
            "classe": ctx.get("classe"), "sinais": ctx.get("sinais") or [], "criada": d.get("criada")}


def retrato(dias: int = 7, projeto: int | None = None, repo: str | None = None) -> dict:
    dias = max(1, min(dias, 365))
    return montar(decisoes.resumo(dias, None, projeto, repo), decisoes.recentes(200, None, projeto, repo))


@router.get("/api/decisoes/grafo")
def grafo(dias: int = 7, projeto: int | None = None, repo: str | None = None):
    return retrato(dias, projeto, repo)


@router.get("/api/decisoes/grafo/stream")
async def stream(request: Request, dias: int = 7, projeto: int | None = None, repo: str | None = None):
    async def gerar():
        loop, acordou = asyncio.get_running_loop(), asyncio.Event()
        with _lock:
            _ouvintes.add((loop, acordou))
        try:
            yield "retry: 3000\n\n"
            anterior, ping = None, loop.time()
            while not await request.is_disconnected():
                acordou.clear()
                texto = json.dumps(await run_in_threadpool(retrato, dias, projeto, repo), default=str, ensure_ascii=False)
                if texto != anterior:
                    anterior, ping = texto, loop.time()
                    yield f"event: estado\ndata: {texto}\n\n"
                if loop.time() - ping > PING_S:
                    ping = loop.time()
                    yield ": ping\n\n"
                try:
                    await asyncio.wait_for(acordou.wait(), TICK_S)
                    await asyncio.sleep(0.15)
                except asyncio.TimeoutError:
                    pass
        finally:
            with _lock:
                _ouvintes.discard((loop, acordou))

    return StreamingResponse(gerar(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
