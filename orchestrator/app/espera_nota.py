"""A pausa de um job só, aguardando a nota do gerente: os agentes daquele job param de gastar enquanto quem acompanha mede,
e o job volta sozinho quando a nota entra.

DW3, 05/11: o fix-22 do 423 rodou vazio esperando o mapa do gerente e custou US$ 0,18 (9 turnos). O botão de parar
(budget.py) para todos os agentes ou um cliente inteiro, a drenagem é por worker (pararia o 424 junto), e segurar
(notas_gerente.py) só segura o merge.

    POST   /api/jobs/{id}/esperar-nota   {"by", "agora"}   o passo de agente do job que já roda para (volta do começo na
                                                            retomada) e o próximo não sai: o job fica "paused" com o
                                                            motivo. Com "agora": false, o passo em curso termina e só o
                                                            próximo espera. (DW3, 05/11: a primeira pausa do 423, sem
                                                            "agora", deixou o fix-24 rodar mais uns 20 min.)
    DELETE /api/jobs/{id}/esperar-nota                      solta sem nota
    a nota nova do job (POST /api/jobs/{id}/nota)           solta e retoma: o passo seguinte já leva a nota

O que fica parado é só passo de agente (os gates e o resto seguem: eles não gastam com modelo). A espera fica em
jobs.result.esperar_nota, e budget.effective a lê como mais um motivo de "paused".

A espera que a própria esteira pede (o diagnóstico do teto, teto.py) traz a nota que ela mesma escreveria ("auto"): se
ninguém responder em PRAZO_S, essa nota entra sozinha (vencidas, de TICK_S em TICK_S) e o job anda. DW3, 08/11: o 471
ficou parado das 04:45 até a tarde esperando uma nota que ninguém escreveu, e a entrega vale tudo. A espera que uma
pessoa pede não vence: quem pediu é quem escreve.
"""

from __future__ import annotations

import time
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import db

router = APIRouter()
CHAVE = "esperar_nota"
PRAZO_S = 1200.0  # sem resposta ao diagnóstico, a nota da esteira entra
TICK_S = 60.0
BRASILIA = ZoneInfo("America/Sao_Paulo")  # o fuso em que o painel é lido


def motivo(job_id: int) -> str | None:
    """O texto de "paused" quando o job espera a nota; None quando não espera."""
    row = db.one("SELECT result->'esperar_nota' AS e FROM jobs WHERE id = %s", job_id)
    e = (row or {}).get("e")
    if not isinstance(e, dict):
        return None
    vence = (f"; sem nota até {datetime.fromtimestamp(float(e['desde']) + PRAZO_S, BRASILIA):%H:%M} (Brasília), a "
             "esteira escreve a dela") if e.get("auto") and e.get("desde") else ""
    return f"o job, aguardando a nota do gerente (pedido de {e.get('by') or 'painel'}{vence})"


def soltar(job_id: int, por: str) -> bool:
    """Tira a espera e, se o job ficou parado por ela, o retoma. Devolve se havia espera."""
    row = db.one("SELECT status, result ? 'esperar_nota' AS espera FROM jobs WHERE id = %s", job_id)
    if not row or not row["espera"]:
        return False
    db.q("UPDATE jobs SET result = result - 'esperar_nota', updated_at = now() WHERE id = %s", job_id)
    db.event(job_id, "info", f"Espera pela nota do gerente encerrada ({por}).")
    if row["status"] == "paused":
        from . import budget

        if not budget.effective(job_id)["paused"]:
            budget.resume(job_id)
    return True


class Esperar(BaseModel):
    by: str = Field(default="painel", max_length=120)
    agora: bool = True
    auto: str | None = Field(default=None, max_length=2000)  # a nota que entra sozinha depois de PRAZO_S sem resposta


@router.post("/api/jobs/{job_id}/esperar-nota")
def esperar(job_id: int, body: Esperar):
    job = db.one("SELECT status FROM jobs WHERE id = %s", job_id)
    if not job:
        raise HTTPException(404)
    autor = (body.by.strip() or "painel")[:120]
    db.merge_result(job_id, {CHAVE: {"by": autor, "desde": time.time()} | ({"auto": body.auto} if body.auto else {})})
    parados = []
    if body.agora:
        from . import budget

        parados = db.q("""UPDATE tasks SET status = 'cancelled', error = %s, finished_at = now()
                          WHERE job_id = %s AND status IN ('queued', 'running') AND step = ANY(%s) RETURNING key, worker""",
                       f"aguardando a nota do gerente ({autor})", job_id, list(budget.AGENT_STEPS))
        if parados:
            budget._stop(job_id, "paused", f"{parados[0]['key']}: parado por {autor}, aguardando a nota do gerente. "
                                           "O job volta quando a nota entrar.", parados[0]["key"])
    db.event(job_id, "info", f"{autor} pôs o job para aguardar a nota do gerente: " +
             ("o passo de agente em curso parou" if parados else "o próximo passo de agente espera a nota"))
    return {"ok": True, "parados": [p["key"] for p in parados]}


@router.delete("/api/jobs/{job_id}/esperar-nota")
def liberar(job_id: int, by: str = "painel"):
    if not db.one("SELECT 1 FROM jobs WHERE id = %s", job_id):
        raise HTTPException(404)
    return {"ok": True, "soltou": soltar(job_id, f"liberado por {by[:120]}")}


def vencidas() -> list[int]:
    """Os jobs cuja espera pedida pela esteira passou do prazo sem nota: a nota dela entra e o job anda. A espera do teto
    gravada antes do "auto" (sem "desde") conta da última mudança do job e leva a nota genérica do teto."""
    from . import notas_gerente, teto

    feitos = []
    for r in db.q("""SELECT id, result->'esperar_nota' AS e, extract(epoch FROM updated_at) AS mudou FROM jobs
                     WHERE status IN ('paused', 'running', 'queued')
                     AND (result->'esperar_nota' ? 'auto' OR result->'esperar_nota'->>'by' LIKE 'o teto de %%')
                     ORDER BY id"""):
        e = r["e"]
        if float(e.get("desde") or r["mudou"]) > time.time() - PRAZO_S:
            continue
        texto = e.get("auto") or f"Nota automática da esteira: ninguém respondeu ao diagnóstico do teto. {teto.AUTO['codigo']}"
        try:
            notas_gerente.adicionar(r["id"], texto, f"esteira (sem resposta em {int(PRAZO_S // 60)} min)")
            feitos.append(r["id"])
        except Exception as ex:  # noqa: BLE001
            db.log("espera_nota", f"job #{r['id']}: a nota automática não entrou ({ex})", "warn")
    return feitos


def init() -> None:
    from . import replicas

    replicas.leader_loop("espera_nota", vencidas, TICK_S)
