"""A API do benchmark para scripts de fora (o SWE-bench no PC: scripts/swebench), com um token de serviço.

O painel fica atrás do login (oauth2-proxy com Keycloak e 2FA) e a porta mTLS só serve os workers, então um script
noutra máquina não chegava ao /api/benchmarks. Este prefixo, /api/servico, passa pelo proxy sem login (a regra fica no
operador, vvinfra) e exige aqui, em todo pedido, o Bearer do token de serviço: o HMAC da VVBUILDER_SECRET_KEY com um
rótulo fixo (sem variável nova; quem tem o segredo da instalação tira o token com `python3 -m app.servico`). Sem a
chave, responde 503.
Só o benchmark: importar o conjunto do SWE-bench, criar e ler a rodada, as predições, a nota e o export.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import sys

from fastapi import APIRouter, Depends, HTTPException, Request

from . import benchmark, benchmark_swe

ROTULO = b"vvbuilder-servico-benchmark-v1"


def token() -> str:
    """O token de serviço desta instalação ("" sem a VVBUILDER_SECRET_KEY)."""
    chave = os.environ.get("VVBUILDER_SECRET_KEY", "")
    return hmac.new(chave.encode(), ROTULO, hashlib.sha256).hexdigest() if len(chave) >= 16 else ""


def exigir_token(request: Request) -> None:
    esperado = token()
    if not esperado:
        raise HTTPException(503, "a API de serviço está desligada (sem a VVBUILDER_SECRET_KEY)")
    dado = request.headers.get("authorization", "")
    if not dado.lower().startswith("bearer ") or not hmac.compare_digest(dado[7:].strip().encode(), esperado.encode()):
        raise HTTPException(401, "token de serviço inválido")


router = APIRouter(prefix="/api/servico", dependencies=[Depends(exigir_token)])


@router.post("/benchmarks/swe/instancias")
def importar(body: benchmark_swe.ImportarInput):
    return benchmark_swe.importar(body)


@router.post("/benchmarks", status_code=201)
def criar(body: benchmark.RodadaInput):
    return benchmark.create(body)


@router.get("/benchmarks/{run_id}")
def rodada(run_id: int):
    return benchmark.run_view(run_id)


@router.get("/benchmarks/{run_id}/predicoes")
def predicoes(run_id: int, agent: str | None = None, model: str | None = None):
    return benchmark_swe.predicoes(run_id, agent, model)


@router.post("/benchmarks/{run_id}/avaliacao")
def avaliacao(run_id: int, body: benchmark_swe.AvaliacaoInput):
    return benchmark.post_avaliacao(run_id, body)


@router.get("/benchmarks/{run_id}/export")
def exportar(run_id: int):
    return benchmark_swe.exportar(run_id)


if __name__ == "__main__":  # no contêiner do orquestrador: python3 -m app.servico (imprime o token, para o .env de quem chama)
    t = token()
    if not t:
        sys.exit("sem a VVBUILDER_SECRET_KEY")
    print(t)
