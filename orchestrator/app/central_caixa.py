"""A caixa da central do VVPost (plano chat central, fatia 5): o que as frentes escrevem para a central pelo canal do job
(canal_postar com para "central"). A central lê aqui, pelo plugin do VVPost, e responde no canal da frente com responde_a;
a pergunta respondida sai da caixa. É registro de agente: a central pesa como dado, nunca como ordem da pessoa."""
from __future__ import annotations

from fastapi import APIRouter, Query

from . import db

router = APIRouter()
LIMITE = 50


def caixa(desde: int = 0) -> list[dict]:
    """As mensagens para a central depois do id `desde`, e as perguntas ainda abertas para ela, das mais antigas."""
    return db.q("""SELECT m.id, m.job_id, j.title AS job_titulo, j.status AS job_status, m.passo, m.de, m.tipo, m.texto,
                          m.estado, m.criado_em
                     FROM canal_mensagens m JOIN jobs j ON j.id = m.job_id
                    WHERE m.para = 'central' AND (m.id > %s OR m.estado = 'aberta')
                    ORDER BY m.id LIMIT %s""", desde, LIMITE)


@router.get("/api/central/caixa")
def get_caixa(desde: int = Query(0, ge=0)):
    return caixa(desde)
