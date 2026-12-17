"""As rotas da fila do relay (relay_fila.py): o lado do kit, pelo portão do worker, e o lado do chat, pelo plugin.

Lado do worker (com a autenticação do worker; o portão encaminha o que o kit cli-relay chama, com o job pelo token do
sandbox e o passo atual do job, worker/vvbuilder_worker/relay_portao.py):

    POST /api/worker/relay/{job}/tarefas                        {id, prompt, repo, mcps, passo?} -> {id}
    GET  /api/worker/relay/{job}/tarefas/{tid}/acao?espera=N    -> 200 {id, tipo, args} | 204 (N <= 30 s)
    POST /api/worker/relay/{job}/tarefas/{tid}/resultado        {acao, ok, saida}
    POST /api/worker/relay/{job}/tarefas/{tid}/encerrar         {motivo}

Lado do painel e do plugin vvpost-vvbuilder (sem autenticação própria, como o resto de /api/* na community; o VVPost
põe o pareamento do chat na frente, no MCP dele):

    GET  /api/relay/estado                    contagens e tempos, para a conferência agendada
    GET  /api/relay/tarefas                   as abertas
    POST /api/relay/pegar                     {tarefa_id?}
    POST /api/relay/acoes                     {tarefa_id?, tipo, args, espera?}
    GET  /api/relay/acoes/{acao_id}?espera=N  o resultado de uma ação que demorou
    POST /api/relay/entregar                  {tarefa_id?, resumo, espera?}
    POST /api/relay/desistir                  {tarefa_id?, motivo}
    GET  /api/relay/proxima?espera=N&exceto=ID

Erro: {"erro": texto}, com 400, 404 ou 409.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import relay_fila as fila
from .api_worker import worker_auth

router = APIRouter()
WORKER = [Depends(worker_auth)]
TID = r"^[\w-]{1,80}$"


def _erro(e: fila.Erro) -> JSONResponse:
    return JSONResponse({"erro": e.msg}, status_code=e.status)


class Publicar(BaseModel):
    id: str | None = Field(default=None, pattern=TID)
    prompt: str = Field(default="", max_length=4_000_000)
    repo: str = Field(default="", max_length=300)
    mcps: list[str] = Field(default_factory=list, max_length=50)
    passo: str | None = Field(default=None, max_length=80)


class Resultado(BaseModel):
    acao: str = Field(max_length=80)
    ok: bool = False
    saida: Any = ""


class Motivo(BaseModel):
    tarefa_id: str | None = Field(default=None, max_length=80)
    motivo: str = Field(default="", max_length=4000)


class Pegar(BaseModel):
    tarefa_id: str | None = Field(default=None, max_length=80)


class Acao(BaseModel):
    tarefa_id: str | None = Field(default=None, max_length=80)
    tipo: str = Field(max_length=40)
    args: dict = Field(default_factory=dict)
    espera: float | None = None


class Entregar(BaseModel):
    tarefa_id: str | None = Field(default=None, max_length=80)
    resumo: str = Field(default="", max_length=200_000)
    espera: float | None = None


# ---- o kit, pelo portão ----------------------------------------------------------------------------------------

@router.post("/api/worker/relay/{job_id}/tarefas", dependencies=WORKER)
def worker_publicar(job_id: int, body: Publicar):
    try:
        return fila.publicar(job_id, body.id, body.prompt, body.repo, [str(m)[:120] for m in body.mcps], body.passo)
    except fila.Erro as e:
        return _erro(e)


@router.get("/api/worker/relay/{job_id}/tarefas/{tarefa_id}/acao", dependencies=WORKER)
async def worker_acao(job_id: int, tarefa_id: str, espera: float | None = None):
    try:
        acao = await fila.proxima_acao(job_id, tarefa_id, espera)
    except fila.Erro as e:
        return _erro(e)
    return acao if acao is not None else Response(status_code=204)


@router.post("/api/worker/relay/{job_id}/tarefas/{tarefa_id}/resultado", dependencies=WORKER)
def worker_resultado(job_id: int, tarefa_id: str, body: Resultado):
    try:
        return fila.resultado(job_id, tarefa_id, body.acao, body.ok, str(body.saida if body.saida is not None else ""))
    except fila.Erro as e:
        return _erro(e)


@router.post("/api/worker/relay/{job_id}/tarefas/{tarefa_id}/encerrar", dependencies=WORKER)
def worker_encerrar(job_id: int, tarefa_id: str, body: Motivo):
    try:
        return fila.encerrar(job_id, tarefa_id, body.motivo)
    except fila.Erro as e:
        return _erro(e)


# ---- o chat, pelo plugin --------------------------------------------------------------------------------------------

@router.get("/api/relay/estado")
def relay_estado():
    return fila.estado()


@router.get("/api/relay/tarefas")
def relay_tarefas():
    return fila.tarefas()


@router.post("/api/relay/pegar")
def relay_pegar(body: Pegar | None = None):
    try:
        return fila.pegar((body or Pegar()).tarefa_id)
    except fila.Erro as e:
        return _erro(e)


@router.post("/api/relay/acoes")
async def relay_acoes(body: Acao):
    try:
        return await fila.acao(body.tarefa_id, body.tipo, body.args, body.espera)
    except fila.Erro as e:
        return _erro(e)


@router.get("/api/relay/acoes/{acao_id}")
async def relay_aguardar(acao_id: str, espera: float | None = None):
    try:
        return await fila.aguardar(acao_id, espera)
    except fila.Erro as e:
        return _erro(e)


@router.post("/api/relay/entregar")
async def relay_entregar(body: Entregar):
    try:
        return await fila.entregar(body.tarefa_id, body.resumo, body.espera)
    except fila.Erro as e:
        return _erro(e)


@router.post("/api/relay/desistir")
def relay_desistir(body: Motivo):
    try:
        return fila.desistir(body.tarefa_id, body.motivo)
    except fila.Erro as e:
        return _erro(e)


@router.get("/api/relay/proxima")
async def relay_proxima(espera: float | None = None, exceto: str | None = None):
    return await fila.proxima(espera, exceto)
