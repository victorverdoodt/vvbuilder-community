"""A caixa da central do VVPost (plano chat central, fatia 5): o que as frentes escrevem para a central pelo canal do job
(canal_postar com para "central"). A central lê aqui, pelo plugin do VVPost, e responde no canal da frente com responde_a;
a pergunta respondida sai da caixa. É registro de agente: a central pesa como dado, nunca como ordem da pessoa."""
from __future__ import annotations

from fastapi import APIRouter, Query

from . import central, db

router = APIRouter()
LIMITE = 50

# O estado de uma frente da central que pede alguém: vira aviso na caixa, para a central acordar sem a frente perguntar
# (teste de aceite de 14/12: a frente pausou esperando a nota do gerente e a central não soube por 4 min).
AVISOS = {
    "paused": "pausou{passo}. Se espera a nota do gerente, mande com vvbuilder_mensagem; vvbuilder_job {{ id: {id}, eventos: true }} diz o porquê",
    "failed": "falhou{passo}. vvbuilder_job {{ id: {id}, eventos: true }} diz o porquê; corrija o pedido ou o contrato e use vvbuilder_tentar_de_novo",
    "gates_failed": "parou com gates falhando{passo}. vvbuilder_job {{ id: {id}, eventos: true }} diz qual; erro de ambiente ou de contrato é seu, não do código",
    "error": "deu erro{passo}. vvbuilder_job {{ id: {id}, eventos: true }} diz o porquê",
    "awaiting_approval": "espera aprovação: confira gates e revisão e use vvbuilder_aprovar ou vvbuilder_pedir_mudanca",
    "awaiting_answer": "o Planner fez uma pergunta: vvbuilder_job {{ id: {id} }} mostra; responda com vvbuilder_responder",
}


def avisar_estados() -> int:
    """Escreve na caixa o estado novo de cada frente da central que pede alguém, uma vez por estado, tentativa e passo
    (a chave vai no espelho, que também tira o aviso do prompt da própria frente) e rodada."""
    # A chave leva quantas tarefas a frente já teve: pedir mudança não conta tentativa e volta ao mesmo passo, e a frente
    # que voltou a esperar aprovação depois de refazer precisa de aviso novo (no terceiro aceite, a central ficou 15 min
    # parada esperando um aviso que a chave repetida suprimiu). Enquanto a frente espera, nenhuma tarefa nasce.
    rows = db.q("""SELECT * FROM (
                     SELECT j.id, j.title, j.status, j.current_step,
                            'estado:' || j.status || ':' || coalesce(j.retries, 0) || ':' || coalesce(j.current_step, '')
                              || ':' || (SELECT count(*) FROM tasks t WHERE t.job_id = j.id) AS chave
                       FROM jobs j
                      WHERE j.origem = %s AND j.status = ANY(%s) AND j.updated_at > now() - interval '1 day') f
                    WHERE NOT EXISTS (SELECT 1 FROM canal_mensagens m WHERE m.job_id = f.id AND m.espelho = f.chave)
                    ORDER BY f.id""", central.ORIGEM, list(AVISOS))
    for r in rows:
        passo = f" no passo {r['current_step']}" if r.get("current_step") else ""
        texto = f"#{r['id']} {r.get('title') or ''}: " + AVISOS[r["status"]].format(passo=passo, id=r["id"])
        db.q("""INSERT INTO canal_mensagens (job_id, passo, de, para, tipo, texto, espelho)
                VALUES (%s, %s, 'esteira', 'central', 'texto', %s, %s)""", r["id"], r.get("current_step"), texto[:4000], r["chave"])
    return len(rows)


def caixa(desde: int = 0) -> list[dict]:
    """As mensagens para a central depois do id `desde`, e as perguntas ainda abertas para ela, das mais antigas. Antes,
    o estado novo das frentes dela vira aviso (avisar_estados)."""
    avisar_estados()
    return db.q("""SELECT m.id, m.job_id, j.title AS job_titulo, j.status AS job_status, m.passo, m.de, m.tipo, m.texto,
                          m.estado, m.criado_em
                     FROM canal_mensagens m JOIN jobs j ON j.id = m.job_id
                    WHERE m.para = 'central' AND (m.id > %s OR m.estado = 'aberta')
                    ORDER BY m.id LIMIT %s""", desde, LIMITE)


@router.get("/api/central/caixa")
def get_caixa(desde: int = Query(0, ge=0)):
    return caixa(desde)
