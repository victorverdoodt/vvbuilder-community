"""As rotas da fila do relay (relay_fila.py): o lado do kit, pelo portão do worker, e o lado do chat, pelo plugin.

Lado do worker (com a autenticação do worker; o portão encaminha o que o kit cli-relay chama, com o job pelo token do
sandbox e o passo atual do job, worker/vvbuilder_worker/relay_portao.py):

    POST /api/worker/relay/{job}/tarefas                        {id, prompt, repo, mcps, passo?, kits?} -> {id}
    GET  /api/worker/relay/{job}/tarefas/{tid}/acao?espera=N    -> 200 {id, tipo, args} | 204 (N <= 30 s)
    POST /api/worker/relay/{job}/tarefas/{tid}/resultado        {acao, ok, saida}
    POST /api/worker/relay/{job}/tarefas/{tid}/encerrar         {motivo}

Lado do painel e do plugin vvpost-vvbuilder (sem autenticação própria, como o resto de /api/* na community; o VVPost
põe o pareamento do chat na frente, no MCP dele):

    GET  /api/relay/estado                    contagens e tempos, para a conferência agendada; e o modo do relay
    GET  /api/relay/tarefas                   as abertas
    POST /api/relay/pegar                     {tarefa_id?} -> a tarefa, com token, papel, instrucoes_papel, acoes, formato_entrega
    GET  /api/relay/etapa?token=..            o que a etapa do token é
    POST /api/relay/acoes                     {token, tarefa_id?, tipo, args, espera?}
    GET  /api/relay/acoes/{acao_id}?token=..&espera=N  o resultado de uma ação que demorou
    POST /api/relay/entregar                  {token, tarefa_id?, resumo, resultado?, espera?}
    POST /api/relay/desistir                  {token, tarefa_id?, motivo}
    GET  /api/relay/proxima?espera=N&exceto=ID
    GET  /api/relay/vigia?espera=N&campainha=1  só se uma etapa espera, e qual: a vigia da campainha do VVPost, que não
                                                conta como uso (campainha=1: a campainha ligada conta como ativa no auto)
    POST /api/relay/modo                      {modo: auto | ligado | desligado}  (relay_modo.py)

O token da etapa (relay_fila.py) identifica a tarefa; sem ele ou inválido: 403 {erro, codigo: "RELAY_TOKEN"}. A ação que
o papel da etapa não pode pedir: 403 {erro, codigo: "RELAY_PAPEL", permitidas}. Cada pedido do lado do painel conta como
o relay em uso (relay_modo.visto: no modo auto, o relay fica ativo por RELAY_OCIOSO_S depois do último).

As respostas de acoes, aguardar, entregar e etapa trazem `resumo_md`, o resumo da execução da etapa em markdown preenchido
pelo servidor (relay_resumo.py), e o pegar e a etapa trazem `modelo_resposta`, que diz ao chat como mostrá-lo à pessoa.

Erro: {"erro": texto, codigo?}, com 400, 403, 404 ou 409.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import relay_fila as fila
from . import relay_modo
from .api_worker import worker_auth

router = APIRouter()
WORKER = [Depends(worker_auth)]
TID = r"^[\w-]{1,80}$"


def _visto() -> None:
    relay_modo.visto()


PAINEL = [Depends(_visto)]


def _erro(e: fila.Erro) -> JSONResponse:
    return JSONResponse(e.corpo(), status_code=e.status)


class Publicar(BaseModel):
    id: str | None = Field(default=None, pattern=TID)
    prompt: str = Field(default="", max_length=4_000_000)
    repo: str = Field(default="", max_length=300)
    mcps: list[str] = Field(default_factory=list, max_length=50)
    passo: str | None = Field(default=None, max_length=80)
    # As ferramentas de kit da máquina do passo, que o portão do worker põe (relay_portao.kits_do_relay).
    kits: list[dict] | None = Field(default=None, max_length=200)


class Resultado(BaseModel):
    acao: str = Field(max_length=80)
    ok: bool = False
    saida: Any = ""


class Motivo(BaseModel):
    tarefa_id: str | None = Field(default=None, max_length=80)
    motivo: str = Field(default="", max_length=4000)


class Desistir(Motivo):
    token: str | None = Field(default=None, max_length=200)


class Pegar(BaseModel):
    tarefa_id: str | None = Field(default=None, max_length=80)


class Acao(BaseModel):
    token: str | None = Field(default=None, max_length=200)
    tarefa_id: str | None = Field(default=None, max_length=80)
    tipo: str = Field(max_length=40)
    args: dict = Field(default_factory=dict)
    espera: float | None = None


class Entregar(BaseModel):
    token: str | None = Field(default=None, max_length=200)
    tarefa_id: str | None = Field(default=None, max_length=80)
    resumo: str = Field(default="", max_length=200_000)
    # O JSON do passo (critique, analyze: formato_entrega {resultado: "json"}), no lugar do que vier no resumo.
    resultado: dict | None = None
    espera: float | None = None


class Modo(BaseModel):
    modo: str = Field(pattern="^(auto|ligado|desligado)$")


# ---- o kit, pelo portão ----------------------------------------------------------------------------------------

def _kits(kits: list[dict] | None) -> list[dict] | None:
    """A lista do worker só com os campos e os tamanhos que a fila usa."""
    if kits is None:
        return None
    texto = lambda v, n: v[:n] if isinstance(v, str) else None  # noqa: E731
    return [{"ferramenta": texto(k.get("ferramenta"), 64), "plugin": texto(k.get("plugin"), 80), "kit": texto(k.get("kit"), 40),
             "uso": texto(k.get("uso"), 400) or ""} for k in kits if isinstance(k, dict) and texto(k.get("ferramenta"), 64)]


@router.post("/api/worker/relay/{job_id}/tarefas", dependencies=WORKER)
def worker_publicar(job_id: int, body: Publicar):
    try:
        return fila.publicar(job_id, body.id, body.prompt, body.repo, [str(m)[:120] for m in body.mcps], body.passo,
                             _kits(body.kits))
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

@router.get("/api/relay/estado", dependencies=PAINEL)
def relay_estado():
    return {**fila.estado(), **relay_modo.estado()}


@router.get("/api/relay/tarefas", dependencies=PAINEL)
def relay_tarefas():
    return fila.tarefas()


@router.post("/api/relay/pegar", dependencies=PAINEL)
def relay_pegar(body: Pegar | None = None):
    try:
        return fila.pegar((body or Pegar()).tarefa_id)
    except fila.Erro as e:
        return _erro(e)


@router.get("/api/relay/etapa", dependencies=PAINEL)
def relay_etapa(token: str | None = None):
    try:
        return fila.etapa(token)
    except fila.Erro as e:
        return _erro(e)


@router.post("/api/relay/acoes", dependencies=PAINEL)
async def relay_acoes(body: Acao):
    try:
        return await fila.acao(body.token, body.tarefa_id, body.tipo, body.args, body.espera)
    except fila.Erro as e:
        return _erro(e)


@router.get("/api/relay/acoes/{acao_id}", dependencies=PAINEL)
async def relay_aguardar(acao_id: str, token: str | None = None, espera: float | None = None):
    try:
        return await fila.aguardar(token, acao_id, espera)
    except fila.Erro as e:
        return _erro(e)


@router.post("/api/relay/entregar", dependencies=PAINEL)
async def relay_entregar(body: Entregar):
    try:
        return await fila.entregar(body.token, body.tarefa_id, body.resumo, body.resultado, body.espera)
    except fila.Erro as e:
        return _erro(e)


@router.post("/api/relay/desistir", dependencies=PAINEL)
def relay_desistir(body: Desistir):
    try:
        return fila.desistir(body.token, body.tarefa_id, body.motivo)
    except fila.Erro as e:
        return _erro(e)


@router.get("/api/relay/proxima", dependencies=PAINEL)
async def relay_proxima(espera: float | None = None, exceto: str | None = None):
    return await fila.proxima(espera, exceto)


@router.get("/api/relay/vigia")
async def relay_vigia(espera: float | None = None, campainha: bool = False):
    """Sem PAINEL: a vigia lê a cada poucos segundos e não pode deixar o relay ativo sozinha."""
    if campainha:
        relay_modo.campainha()
    return await fila.vigia(espera)


@router.post("/api/relay/modo", dependencies=PAINEL)
def relay_modo_gravar(body: Modo):
    """Grava a regra relay_modo (auto, ligado, desligado) e devolve o modo e se o relay está ativo."""
    return relay_modo.gravar(body.modo)
