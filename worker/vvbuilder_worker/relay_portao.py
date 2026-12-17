"""A fila do relay pelo portão: o kit cli-relay (kits/cli-relay/acp_relay.py) roda no sandbox do job, que não alcança
o orquestrador. Ele fala com a rota /relay/<token do job>/ do portão (VVBUILDER_RELAY_URL, gateway.sandbox_env), e o
portão (gateway._canal, o mesmo caminho do canal) repassa a /api/worker/relay/<job>/ do orquestrador
(orchestrator/app/relay_api.py), com a autenticação do worker. Como no canal: o job vem do token, nunca do pedido, e a
publicação leva o passo atual do job (main._passo_do_job), não o que o kit disser.

As rotas que passam (ROTA), cada uma com o método dela:

    POST tarefas                          publica o passo
    GET  tarefas/<id>/acao?espera=N       a próxima ação do chat (até 30 s; 204 sem nenhuma)
    POST tarefas/<id>/resultado           o resultado da ação
    POST tarefas/<id>/encerrar            tira a tarefa da fila

O 204 passa como veio (sem corpo), e a espera do GET cabe no prazo do repasse (PRAZO_S).
"""

from __future__ import annotations

import json
import re
from typing import Callable

ROTA = re.compile(r"^(tarefas|tarefas/[\w-]{1,80}/(acao(\?espera=\d{1,3}(\.\d+)?)?|resultado|encerrar))$")
# O orquestrador espera no máximo 30 s por uma ação (relay_fila.ESPERA_MAX_S); o repasse dá folga para a resposta.
PRAZO_S = 75
JSON = "application/json"

# main.py liga: o pedido ao orquestrador (api_bruto) e o passo de cada job rodando nesta máquina.
_api: Callable[..., tuple[int, bytes, str]] | None = None
_passos: dict[int, str] = {}


def ligar(api_bruto: Callable[..., tuple[int, bytes, str]], passos: dict[int, str]) -> None:
    global _api, _passos
    _api, _passos = api_bruto, passos


def _erro(status: int, texto: str) -> tuple[int, bytes, str]:
    return status, json.dumps({"erro": texto}, ensure_ascii=False).encode(), JSON


def repasse(job: int, metodo: str, rota: str, corpo: bytes) -> tuple[int, bytes, str]:
    """(job, método, rota, corpo) -> (status, corpo, tipo), como o repasse do canal (gateway.canal)."""
    if _api is None:
        return _erro(503, "a fila do relay não está ligada neste worker")
    if metodo != ("GET" if "/acao" in rota else "POST"):
        return _erro(405, "método errado para esta rota do relay")
    if rota == "tarefas":
        try:
            pedido = json.loads(corpo or b"{}")
        except ValueError:
            return _erro(400, "corpo inválido")
        if not isinstance(pedido, dict):
            return _erro(400, "corpo inválido")
        corpo = json.dumps({**pedido, "passo": _passos.get(job)}).encode()
    return _api(metodo, f"/relay/{job}/{rota}", corpo if metodo == "POST" else None, JSON, timeout=PRAZO_S)
