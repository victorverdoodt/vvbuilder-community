"""A esteira num canal só: o que roda agora, as decisões de cada passo e o que o núcleo mudou, no mesmo Server-Sent
Events, para a página Esteira do painel abrir um canal em vez de dois streams e quatro GETs.

    GET /api/esteira/stream?job=N&projeto=P&dias=D&partes=agora,decisoes,nucleo

Eventos (cada um só quando muda; o primeiro de cada parte é o retrato inicial):

    agora      o retrato de ao_vivo.retrato(job): o grafo do job, os jobs, a frota e a auto-organização
    log        as linhas novas de job_events (as mesmas do /api/ao-vivo/stream)
    decisoes   o retrato de decisoes_ao_vivo.retrato(dias, projeto): os pontos de decisão de cada passo e o feed
    nucleo     as mudanças mais novas do núcleo (nucleo_historico), com o desfecho e a geração, para a linha do tempo
    erro       a parte que falhou e a mensagem; as outras partes e o stream seguem

Nada novo é gravado: os avisos são os que replicas.py já escuta (vvb_task e vvb_job acordam "agora", vvb_decisao acorda
"decisoes"). O histórico do núcleo não tem aviso: é conferido a cada TICK_LENTO_S, junto com as decisões. Os dois
streams antigos (/api/ao-vivo/stream e /api/decisoes/grafo/stream) continuam enquanto alguém os ler.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from typing import Any

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse

from . import ao_vivo, decisoes_ao_vivo, nucleo_fluxo, replicas

router = APIRouter()

TICK_S = 2.0
TICK_LENTO_S = 10.0
PING_S = 15.0
NUCLEO_LINHAS = 40
PARTES = ("agora", "decisoes", "nucleo")
# Qual parte cada aviso suja.
AVISOS = {"vvb_task": "agora", "vvb_job": "agora", "vvb_decisao": "decisoes"}
# O nó do grafo do job (grafo.py) onde cada mudança da esteira nova age, para a lente núcleo marcar a mudança no nó:
# o subpasso quando ele vira nó, senão o passo dele. A página usa o primeiro que o grafo desenhado tiver.
NO_DA_MUDANCA = {
    "mapa_fluxo": ("fluxo", "plan"), "descobrir": ("discover", "plan"), "memoria_itens": ("memoria", "plan"),
    "criterio_no_plano": ("criterio", "plan"), "smoke_antes": ("smoke", "gates"), "gate_uma_passada": ("uma_passada", "gates"),
    "visual_fechada": ("visual", "critique"), "verificar_bloqueantes": ("verificado", "critique"),
    "criterio_auditado": ("auditoria", "critique"), "teto_revisor": ("critique",), "fix_exige_diff": ("fix",),
    "explorador": ("explorador", "fix"), "escalar_modelo": ("escalar", "fix"), "dividir": ("dividir",),
    "documentar": ("documentar", "deliver"), "especificar": ("spec", "code"),
}

class Ouvinte:
    """Um stream aberto: o loop dele, o aviso que o acorda e as partes sujas desde a última volta."""

    def __init__(self, loop: asyncio.AbstractEventLoop):
        self.loop, self.acordou, self.sujas = loop, asyncio.Event(), set()

    def sujar(self, parte: str) -> None:
        self.sujas.add(parte)
        self.acordou.set()


_ouvintes: set[Ouvinte] = set()
_lock = threading.Lock()
# O retrato de cada parte, por filtro, vale CACHE_S para todos os streams abertos: N abas olhando a mesma esteira fazem
# uma consulta por volta, não N. O aviso que suja a parte apaga o dela.
CACHE_S = 1.5
_cache: dict[tuple, tuple[float, Any]] = {}
_cache_lock = threading.Lock()


def init() -> None:
    for canal, parte in AVISOS.items():
        replicas.on(canal, lambda _p, parte=parte: _acordar(parte))


def _acordar(parte: str) -> None:
    with _cache_lock:
        for k in [k for k in _cache if k[0] == parte]:
            _cache.pop(k, None)
    with _lock:
        ouvintes = list(_ouvintes)
    for o in ouvintes:
        try:
            o.loop.call_soon_threadsafe(o.sujar, parte)
        except RuntimeError:
            pass


def escolher_partes(texto: str | None) -> list[str]:
    """As partes pedidas, na ordem de PARTES; vazio ou desconhecido vira todas."""
    pedidas = {p.strip() for p in (texto or "").split(",") if p.strip()}
    escolhidas = [p for p in PARTES if p in pedidas]
    return escolhidas or list(PARTES)


def nucleo(projeto: int | None = None, limite: int = NUCLEO_LINHAS) -> dict:
    """As mudanças mais novas do núcleo, com o desfecho e a geração (as mesmas do GET /api/esteira/nucleo/historico)."""
    try:
        linhas = nucleo_fluxo._linhas(None, limite, str(projeto) if projeto is not None else None)
    except Exception:  # noqa: BLE001 - sem a tabela (nucleo.init não rodou), sem histórico
        linhas = []
    for r in linhas:
        r["desfecho"] = nucleo_fluxo.desfecho(r["de"], r["para"], r["evidencia"])
        r["geracao"] = (r["evidencia"] or {}).get("_geracao")
        r.pop("evidencia", None)
        r.pop("estimativa", None)
        r["nos"] = nos_do_alvo(r["alvo"])
    return {"linhas": linhas, "ultima_id": max((r["id"] for r in linhas), default=0)}


def nos_do_alvo(alvo: str) -> list[str]:
    """Os nós do grafo onde o alvo do núcleo age (esteira:<mudança>@P e decisao:<ponto>); os outros alvos não têm nó."""
    tipo, _, resto = alvo.partition(":")
    nome = resto.rsplit("@", 1)[0]
    if tipo == "esteira":
        return list(NO_DA_MUDANCA.get(nome, ()))
    if tipo == "decisao":
        return [p["no"] for p in decisoes_ao_vivo.PONTOS if p["id"] == nome]
    return []


def retrato(parte: str, job: int | None, projeto: int | None, dias: int) -> Any:
    chave = (parte, job, projeto, dias)
    with _cache_lock:
        guardado = _cache.get(chave)
    if guardado and time.monotonic() - guardado[0] < CACHE_S:
        return guardado[1]
    dados = _retrato(parte, job, projeto, dias)
    with _cache_lock:
        _cache[chave] = (time.monotonic(), dados)
    return dados


def _retrato(parte: str, job: int | None, projeto: int | None, dias: int) -> Any:
    if parte == "agora":
        return ao_vivo.retrato(job)
    if parte == "decisoes":
        return decisoes_ao_vivo.retrato(dias, projeto)
    return nucleo(projeto)


def _sse(evento: str, texto: str) -> str:
    return f"event: {evento}\ndata: {texto}\n\n"


@router.get("/api/esteira/stream")
async def stream(request: Request, job: int | None = None, projeto: int | None = None, dias: int = 7,
                 partes: str | None = None, depois: int | None = None):
    escolhidas = escolher_partes(partes)
    dias = max(1, min(dias, 365))
    if "agora" in escolhidas:
        await run_in_threadpool(retrato, "agora", job, projeto, dias)  # 404 antes de abrir o stream

    async def gerar():
        loop = asyncio.get_running_loop()
        eu = Ouvinte(loop)
        acordou, sujas = eu.acordou, eu.sujas
        sujas.update(escolhidas)
        with _lock:
            _ouvintes.add(eu)
        try:
            yield "retry: 3000\n\n"
            cursor = depois if depois is not None else max(0, await run_in_threadpool(ao_vivo.ultimo_evento) - ao_vivo.LOG_MAX)
            anteriores: dict[str, str] = {}
            ping = lento = loop.time()
            while not await request.is_disconnected():
                agora = loop.time()
                if agora - lento >= TICK_LENTO_S:
                    lento = agora
                    sujas.update({"decisoes", "nucleo"})
                sujas.add("agora")  # o relógio do passo e o log andam a cada TICK_S
                vez = [p for p in escolhidas if p in sujas]
                sujas.clear()
                acordou.clear()
                seguido = None
                for parte in vez:
                    # Uma parte que falha não derruba as outras nem o stream: vira o evento "erro" e a volta segue.
                    try:
                        dados = await run_in_threadpool(retrato, parte, job, projeto, dias)
                    except Exception as e:  # noqa: BLE001
                        texto = json.dumps({"parte": parte, "erro": str(e)[:300]}, ensure_ascii=False)
                        if texto != anteriores.get(f"erro:{parte}"):
                            anteriores[f"erro:{parte}"] = texto
                            yield _sse("erro", texto)
                        continue
                    anteriores.pop(f"erro:{parte}", None)
                    if parte == "agora":
                        seguido = ((dados.get("fluxo") or {}).get("job") or {}).get("id")
                    texto = json.dumps(dados, default=str, ensure_ascii=False)
                    if texto != anteriores.get(parte):
                        anteriores[parte], ping = texto, loop.time()
                        yield _sse(parte, texto)
                if "agora" in escolhidas:
                    linhas = await run_in_threadpool(ao_vivo.eventos, cursor, seguido)
                    if linhas:
                        cursor, ping = linhas[-1]["id"], loop.time()
                        yield _sse("log", json.dumps(linhas, default=str, ensure_ascii=False))
                if loop.time() - ping > PING_S:
                    ping = loop.time()
                    yield ": ping\n\n"
                try:
                    await asyncio.wait_for(acordou.wait(), TICK_S)
                    await asyncio.sleep(0.15)  # junta os avisos que chegam juntos
                except asyncio.TimeoutError:
                    pass
        finally:
            with _lock:
                _ouvintes.discard(eu)

    return StreamingResponse(gerar(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

