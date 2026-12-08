"""O passo do OpenCode só vai para o worker que tem acesso ao provedor do modelo.

O OpenCode fala com vários provedores, e cada worker tem as chaves que tem: no benchmark de 07/11 (rodada 7), os passos
com nvidia/... foram pegos pelo worker do PC, que não tinha a NVIDIA_API_KEY, e cada caso morreu em 5 s com "recusou o
modelo" (o da VM tinha a chave). O roteador já evitava isso no agente "auto" (roteador.CHAVE_DO_PROVEDOR); o agente
com modelo fixo (benchmark, projeto, Revisor das regras) não passava por ele.

O worker manda no heartbeat, por CLI, o nome das chaves presentes (nunca o valor), se tem login e a lista do
`opencode models` (agents.capability). Um worker serve o modelo "provedor/..." quando

    tem a chave do provedor, ou
    o `opencode models` dele lista o modelo, ou
    não mandou a lista e tem login (não dá para saber o provedor do login: confia, como antes)

Quem não serve não pega o passo enquanto houver outro worker vivo que sirva; o job preso a ele (afinidade) muda para
quem serve, como na drenagem (a pasta volta do checkpoint). Sem nenhum vivo que sirva, o passo segue como antes e falha
com a mensagem do provedor, que é o sinal certo. Modelo sem provedor conhecido, ou outra CLI, não muda nada.
"""

from __future__ import annotations

from . import leases, roteador


def _agente(task: str) -> str:
    return (f"(CASE WHEN {task}.step = 'critique' THEN COALESCE({task}.payload->'reviewer'->>'agent', {task}.payload->'job'->>'agent')"
            f" ELSE {task}.payload->'job'->>'agent' END)")


def _modelo(task: str) -> str:
    return (f"(CASE WHEN {task}.step = 'critique' THEN {task}.payload->'reviewer'->>'model'"
            f" ELSE {task}.payload->'job'->>'model' END)")


def _chave(modelo: str) -> str:
    casos = " ".join(f"WHEN '{p}' THEN '{k}'" for p, k in sorted(roteador.CHAVE_DO_PROVEDOR.items()))
    return f"(CASE split_part({modelo}, '/', 1) {casos} END)"


def _serve(worker: str, modelo: str, chave: str) -> str:
    """O worker em <worker> serve o modelo pelo OpenCode."""
    return (f"EXISTS (SELECT 1 FROM workers wv, jsonb_array_elements(COALESCE(wv.info->'capabilities', '[]'::jsonb)) cv"
            f" WHERE wv.name = {worker} AND cv->>'id' = 'opencode'"
            f" AND (COALESCE(cv->'keys', '[]'::jsonb) ? {chave}"
            f" OR (jsonb_typeof(cv->'models') = 'array' AND cv->'models' ? {modelo})"
            f" OR (jsonb_typeof(cv->'models') IS DISTINCT FROM 'array' AND COALESCE((cv->>'login')::boolean, false))))")


def _alguem_serve(modelo: str, chave: str) -> str:
    return (f"EXISTS (SELECT 1 FROM workers ws WHERE {leases.alive_sql('ws.name')}"
            f" AND {_serve('ws.name', modelo, chave)})")


def _relevante(task: str) -> tuple[str, str, str]:
    modelo = _modelo(task)
    chave = _chave(modelo)
    return f"COALESCE({_agente(task)} = 'opencode' AND {chave} IS NOT NULL, false)", modelo, chave


def sql_pode(task: str, worker_param: str = "%s") -> str:
    """Condição do claim: este worker serve o modelo do passo, ou o passo não depende de provedor, ou ninguém vivo serve."""
    rel, modelo, chave = _relevante(task)
    return f"(NOT {rel} OR {_serve(worker_param, modelo, chave)} OR NOT {_alguem_serve(modelo, chave)})"


def sql_solta(task: str, job: str) -> str:
    """Condição de afinidade: a máquina do job não serve o modelo do passo e outra viva serve (o passo muda de máquina)."""
    rel, modelo, chave = _relevante(task)
    return f"({rel} AND NOT {_serve(job + '.worker', modelo, chave)} AND {_alguem_serve(modelo, chave)})"
