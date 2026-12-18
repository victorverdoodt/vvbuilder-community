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

A publicação leva também os kits desta máquina (kits_do_relay: cada ferramenta com o plugin que a traz), lidos aqui, no
worker, e nunca do que o kit mandou: o orquestrador confere as chamadas ao MCP kit pela regra da esteira por plugin
(relay_regras.kit_permitido) e manda ao chat as que a etapa pode usar.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
from typing import Callable

from . import kits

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


KITS_MAX = 200


def kits_do_relay(pasta: str | None = None) -> list[dict]:
    """As ferramentas de kit desta máquina (as que estão no PATH ou no caminho do manifesto), com o plugin de cada uma."""
    out = []
    for nome, e in sorted(kits.executaveis(pasta).items()):
        caminho = e.get("caminho")
        if not (os.path.isfile(caminho) and os.access(caminho, os.X_OK) if caminho else shutil.which(nome)):
            continue
        out.append({"ferramenta": nome, "plugin": e.get("plugin"), "kit": e["kit"], "uso": e["uso"][:400]})
    return out[:KITS_MAX]


_kits_lidos: tuple[float, list[dict]] = (0.0, [])


def kits_da_maquina(agora: float | None = None, log=None) -> list[dict]:
    """As ferramentas de kit da máquina (kits_do_relay), relidas a cada minuto: vão no heartbeat para o orquestrador
    montar as regras da esteira (GET /api/esteira/regras, os plugins instalados e o plugin:<id>/* de cada um)."""
    global _kits_lidos
    agora = time.monotonic() if agora is None else agora
    if _kits_lidos[0] and agora - _kits_lidos[0] < 60:
        return _kits_lidos[1]
    try:
        lidos = [{**k, "uso": k["uso"][:200]} for k in kits_do_relay()]
    except Exception as e:  # um manifesto quebrado não para o heartbeat
        if log:
            log(f"os kits da máquina não foram lidos para o heartbeat: {e}")
        lidos = _kits_lidos[1]
    _kits_lidos = (agora, lidos)
    return lidos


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
        corpo = json.dumps({**pedido, "passo": _passos.get(job), "kits": kits_do_relay()}).encode()
    return _api(metodo, f"/relay/{job}/{rota}", corpo if metodo == "POST" else None, JSON, timeout=PRAZO_S)
