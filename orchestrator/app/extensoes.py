"""Os pontos de extensão do motor: o que o VVBuilder de nuvem acrescenta ao community sem que o miolo o importe.

O motor (vvbuilder-community) roda sozinho: o worker do Compose se apresenta com o WORKER_TOKEN, a API sobe numa porta
só e não há painel web (a interface é o plugin do VVPost). A nuvem (o vvbuilder privado) traz o módulo `app.nuvem`,
que este arquivo carrega quando ele existe; ele registra aqui as máquinas pareadas pelo canal mTLS, a ponte do tenant,
o painel e o servidor de duas portas. Um ponto que ninguém registrou fica no padrão local, escrito abaixo.

    identidade(request)       quem chama a API dos workers: None é o worker do Compose (token); um nome é uma máquina
    conferir_nome(quem, nome) a máquina só fala por ela mesma
    entregas_pendentes(nome)  as pastas de job que outra máquina tem de receber (padrão: nenhuma)
    revogadas()               os nomes de máquina revogados, fora dos destinatários das chaves (padrão: nenhum)
    routers, iniciar, montar  rotas que entram antes das do motor, o que roda no lifespan, o que monta no app
    no_ar                     o que roda no lifespan depois do grafo pronto (pollers que começam jobs)
    servir()                  sobe o servidor (padrão: uvicorn numa porta, a 8090)

A entrega contínua (deploy, versão do app, análise de erro do ar) também é extensão: a do VVCloud (app.ext_vvcloud) é
a primeira. Sem nenhuma, o job termina na entrega (o PR juntado) e os campos de deploy do repositório são recusados.

    implantacao               release, after_release, production e promote do grafo; validar_repo(campos) e
                              chaves_do_app (o que o mobile_release aceita). None: sem deploy
    ao_push(repo, branch)     commit numa branch vigiada (hooks.py): True quando acordou algo
    retomar[kind](job_id)     o job sem grafo daquele tipo de ticket volta a andar (réplica nova, botão de parar)
    refazer(job_id, job)      o Retomar do painel para um job da extensão: True quando cuidou dele
    credencial_do_passo[step](client, payload)  o que o claim daquele passo leva a mais (ex.: o login de um cofre)
    validar_play(campos)      a opção play da etapa tag da esteira (ValueError com o motivo)
    decisao(job_id, d, quem)  antes de aprovar, recusar ou pedir mudança na revisão do código: HTTPException recusa
                              (ex.: a regra de aprovação por cliente do painel do cliente). quem: "operador" no painel
"""

from __future__ import annotations

import importlib
import os
import secrets
import sys
from typing import Any, Callable

from fastapi import HTTPException, Request

TOKEN = os.environ.get("WORKER_TOKEN", "")

routers: list[Any] = []
iniciar: list[Callable[[], None]] = []
no_ar: list[Callable[[], None]] = []
montar: list[Callable[[Any], None]] = []
carregadas: list[str] = []


def identidade_local(request: Request) -> str | None:
    """O worker do Compose, com o token compartilhado."""
    if TOKEN and secrets.compare_digest(request.headers.get("authorization", ""), f"Bearer {TOKEN}"):
        return None
    raise HTTPException(401)


def conferir_nome(quem: str | None, nome: str) -> None:
    if quem is not None and quem != nome:
        raise HTTPException(403, "O certificado é de outra máquina.")


identidade: Callable[[Request], str | None] = identidade_local
entregas_pendentes: Callable[[str], list[dict]] = lambda nome: []  # noqa: E731
revogadas: Callable[[], set[str]] = lambda: set()  # noqa: E731
servir: Callable[[], None] | None = None

implantacao: Any = None
ao_push: list[Callable[[dict, str], bool]] = []
retomar: dict[str, Callable[[int], None]] = {}
refazer: list[Callable[[int, dict], bool]] = []
credencial_do_passo: dict[str, Callable[[dict | None, dict], dict]] = {}
validar_play: Callable[[dict], None] | None = None
decisao: list[Callable[[int, dict, str], None]] = []

DE_DENTRO = ("app.nuvem", "app.ext_vvcloud")
_tentou = False


def carregar() -> list[str]:
    """Importa as extensões que estão na imagem (DE_DENTRO); cada uma se registra ao ser importada. Roda uma vez: quem
    lê um ponto em tempo de execução chama pronto(), que carrega antes."""
    global _tentou
    if _tentou:
        return carregadas
    _tentou = True
    for nome in DE_DENTRO:
        try:
            importlib.import_module(nome)
        except ModuleNotFoundError as e:
            if e.name != nome:
                raise
        else:
            carregadas.append(nome.removeprefix("app."))
    return carregadas


def pronto():
    """Este módulo, com as extensões já carregadas: os pontos lidos em tempo de execução passam por aqui."""
    carregar()
    return sys.modules[__name__]
