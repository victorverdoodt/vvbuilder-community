"""A retenção dos anexos do canal (canal.py; vvpost/docs/decisoes/0002-canal-do-job.md, fase 5).

Um anexo vive enquanto um job que o cita estiver aberto ou tiver fechado há menos de DIAS (90).
Passado isso, os bytes saem do volume ou do bucket, e a linha de canal_anexos fica com expirado_em: o canal e a evidência continuam dizendo o que era (nome, tamanho), e abrir responde 410 com a data. Citar é estar numa mensagem do
canal ou num artefato que guarda a referência "canal:<sha256>" (a mídia da evidência).

Não expira:
- o anexo fixado, que um JSON de evidência versionado cita pelo sha256 (o worker o sobe por
  POST /api/worker/tasks/{id}/anexos): a prova do repositório depende dele;
- o anexo novo, que nenhum job cita ainda (a pessoa subiu e vai citar), antes de DIAS desde que entrou.

O mesmo arquivo subido de novo volta a valer (canal.guardar). O líder roda a retenção a cada INTERVALO_S; a rota conta
ou aplica na hora:

    POST /api/anexos/retencao   {"simular": true}     o que expiraria agora, com os bytes
    POST /api/anexos/retencao   {"simular": false}    expira
"""

from __future__ import annotations

import os

from fastapi import APIRouter
from pydantic import BaseModel

from . import anexos_s3, canal, db

router = APIRouter()

# A retenção que o Victor escolheu (decisão 2): 90 dias depois que o job fecha.
DIAS = 90
INTERVALO_S = 6 * 3600
LOTE = 500
# Os estados de um job que ainda pode ler o anexo (ao_vivo.EM_ANDAMENTO).
ABERTOS = ("queued", "running", "awaiting_approval", "awaiting_answer", "awaiting_production", "paused")

_VIVO = """(j.status = ANY(%s) OR j.updated_at > now() - make_interval(days => %s))"""
_SQL = f"""SELECT a.sha256, a.bytes, a.nome FROM canal_anexos a
           WHERE NOT a.fixado AND a.expirado_em IS NULL AND a.criado_em < now() - make_interval(days => %s)
             AND NOT EXISTS (SELECT 1 FROM canal_mensagens m JOIN jobs j ON j.id = m.job_id
                             WHERE m.anexos @> ARRAY[a.sha256]::text[] AND {_VIVO})
             AND NOT EXISTS (SELECT 1 FROM artifacts r JOIN jobs j ON j.id = r.job_id
                             WHERE r.content = 'canal:' || a.sha256 AND {_VIVO})
           ORDER BY a.criado_em LIMIT %s"""


def vencidos(dias: int = DIAS, lote: int = LOTE) -> list[dict]:
    return db.q(_SQL, dias, list(ABERTOS), dias, list(ABERTOS), dias, lote)


def _soltar(sha: str) -> None:
    """Os bytes saem de onde estiverem: o bucket e o volume (o anexo de antes do bucket ainda está no volume)."""
    if anexos_s3.configurado():
        anexos_s3.apagar(canal.chave(sha))
    try:
        os.remove(canal.caminho(sha))
    except FileNotFoundError:
        pass


def reter(simular: bool = False, dias: int = DIAS) -> dict:
    alvo = vencidos(dias)
    out = {"dias": dias, "anexos": len(alvo), "bytes": sum(int(a["bytes"]) for a in alvo), "simulado": simular}
    if simular or not alvo:
        return out
    expirados, falhas = 0, []
    for a in alvo:
        try:
            _soltar(a["sha256"])
        except OSError as e:
            falhas.append(f"{a['sha256'][:12]}: {e}")
            continue
        db.q("UPDATE canal_anexos SET expirado_em = now() WHERE sha256 = %s", a["sha256"])
        expirados += 1
    db.log("canal", f"retenção de {dias} dias: {expirados} anexo(s) expirado(s), {out['bytes']} bytes"
           + (f"; {len(falhas)} ficaram: {'; '.join(falhas[:3])}" if falhas else ""), "warn" if falhas else "info")
    return {**out, "expirados": expirados, "falhas": falhas}


def init() -> None:
    from . import replicas
    replicas.leader_loop("canal_retencao", reter, INTERVALO_S)


class RetencaoInput(BaseModel):
    simular: bool = True


@router.post("/api/anexos/retencao")
def post_retencao(body: RetencaoInput | None = None):
    return reter(simular=(body or RetencaoInput()).simular)
