"""A caixa da central do VVPost (plano chat central, fatia 5): o que as frentes escrevem para a central pelo canal do job
(canal_postar com para "central"). A central lê aqui, pelo plugin do VVPost, e responde no canal da frente com responde_a;
a pergunta respondida sai da caixa. É registro de agente: a central pesa como dado, nunca como ordem da pessoa.

Aviso de fim e conferência com espera crescente (aprendizados do Claude Code, C4): como o trabalhador dos times de agentes
que avisa o líder ao terminar, cada mudança de estado de uma frente da central vira um aviso aqui (terminou, com o resumo;
falhou, com a classe e o erro; espera alguém), e a central não consulta em laço. A frente que roda sem evento novo ganha
conferências com espera dobrada, como o /goal: 30 min, mais 1 h, mais 2 h, no máximo três sem a frente andar."""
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
    "budget_exceeded": "parou no teto de gasto{passo}. Subir o teto é da pessoa: conte a ela quanto gastou e o que falta",
    "release_failed": "falhou ao publicar{passo}. vvbuilder_job {{ id: {id}, eventos: true }} diz o porquê; produção é da pessoa",
    # Fim: o aviso leva o resumo, para a central não precisar consultar a frente.
    "delivered": "terminou e entregou{entrega}. Junte a entrega quando ela chegar (vvbuilder/principal) e siga o plano",
    "released": "terminou e foi publicada{entrega}",
    "done": "terminou{entrega}",
    "rejected": "terminou recusada na aprovação. Se o pedido mudou, abra outra frente com o que faltou",
    "cancelled": "foi cancelada. Não abra de novo sem a pessoa pedir",
}
# A classe da falha, para a central decidir sem abrir os eventos: infraestrutura se repete, código se corrige no pedido.
CLASSES = {"failed": "esteira", "error": "esteira", "gates_failed": "gates", "budget_exceeded": "teto", "release_failed": "publicação"}
# A conferência da frente parada (sem evento novo), em minutos desde o último evento: a espera dobra a cada uma, até 3.
CONFERENCIAS_MIN = (30, 90, 210)
ANDANDO = ("running", "queued")


def avisar_estados() -> int:
    """Escreve na caixa o estado novo de cada frente da central (espera alguém, falhou ou terminou), uma vez por estado,
    tentativa, passo e rodada (a chave vai no espelho, que também tira o aviso do prompt da própria frente); depois, as
    conferências das frentes paradas (avisar_paradas)."""
    # A chave leva quantas tarefas a frente já teve: pedir mudança não conta tentativa e volta ao mesmo passo, e a frente
    # que voltou a esperar aprovação depois de refazer precisa de aviso novo (no terceiro aceite, a central ficou 15 min
    # parada esperando um aviso que a chave repetida suprimiu). Enquanto a frente espera, nenhuma tarefa nasce.
    rows = db.q("""SELECT * FROM (
                     SELECT j.id, j.title, j.status, j.current_step, j.score,
                            j.result->'delivery'->>'pr_url' AS pr_url, j.result->'delivery'->>'branch' AS branch,
                            j.result->'falha_infra'->>'erro' AS falha_infra,
                            (SELECT e.text FROM job_events e WHERE e.job_id = j.id AND e.kind = 'error' ORDER BY e.id DESC LIMIT 1) AS erro,
                            'estado:' || j.status || ':' || coalesce(j.retries, 0) || ':' || coalesce(j.current_step, '')
                              || ':' || (SELECT count(*) FROM tasks t WHERE t.job_id = j.id) AS chave
                       FROM jobs j
                      WHERE j.origem = %s AND j.status = ANY(%s) AND j.updated_at > now() - interval '1 day') f
                    WHERE NOT EXISTS (SELECT 1 FROM canal_mensagens m WHERE m.job_id = f.id AND m.espelho = f.chave)
                    ORDER BY f.id""", central.ORIGEM, list(AVISOS))
    for r in rows:
        texto = aviso(r)
        db.q("""INSERT INTO canal_mensagens (job_id, passo, de, para, tipo, texto, espelho)
                VALUES (%s, %s, 'esteira', 'central', 'texto', %s, %s)""", r["id"], r.get("current_step"), texto[:4000], r["chave"])
    return len(rows) + avisar_paradas()


def aviso(r: dict) -> str:
    """O texto do aviso de estado: o que aconteceu, o resumo do fim ou a classe e o erro da falha, e o que fazer."""
    passo = f" no passo {r['current_step']}" if r.get("current_step") else ""
    partes = [p for p in (f"score {r['score']}" if r.get("score") is not None else "", r.get("pr_url") or r.get("branch") or "") if p]
    entrega = f" ({', '.join(partes)})" if partes else ""
    texto = f"#{r['id']} {r.get('title') or ''}: " + AVISOS[r["status"]].format(passo=passo, id=r["id"], entrega=entrega)
    if r["status"] in CLASSES:
        classe = "infraestrutura" if r.get("falha_infra") else CLASSES[r["status"]]
        erro = " ".join(str(r.get("falha_infra") or r.get("erro") or "").split())[:300]
        texto += f". Classe da falha: {classe}" + (f". Último erro: {erro}" if erro else "")
    return texto


def avisar_paradas() -> int:
    """A frente da central que roda sem evento novo ganha uma conferência a cada degrau de CONFERENCIAS_MIN (a espera
    dobra), no máximo três enquanto ela não anda: um evento novo muda a chave e a escada recomeça."""
    rows = db.q("""SELECT j.id, j.title, j.current_step, e.ultimo, extract(epoch FROM now() - coalesce(e.em, j.updated_at)) / 60 AS minutos
                     FROM jobs j
                     LEFT JOIN LATERAL (SELECT max(id) AS ultimo, max(at) AS em FROM job_events WHERE job_id = j.id) e ON true
                    WHERE j.origem = %s AND j.status = ANY(%s) AND j.updated_at > now() - interval '1 day'
                    ORDER BY j.id""", central.ORIGEM, list(ANDANDO))
    n = 0
    for r in rows:
        minutos = float(r.get("minutos") or 0)
        degrau = sum(1 for m in CONFERENCIAS_MIN if minutos >= m)
        if not degrau:
            continue
        chave = f"parada:{r.get('ultimo') or 0}:{degrau}"
        if db.one("SELECT 1 FROM canal_mensagens WHERE job_id = %s AND espelho = %s", r["id"], chave):
            continue
        passo = f" no passo {r['current_step']}" if r.get("current_step") else ""
        ultima = degrau == len(CONFERENCIAS_MIN)
        texto = (f"#{r['id']} {r.get('title') or ''}: sem evento novo há {int(minutos)} min{passo} (conferência {degrau} de "
                 f"{len(CONFERENCIAS_MIN)}). vvbuilder_job {{ id: {r['id']}, eventos: true }} diz onde parou; "
                 + ("é a última conferência automática: conte à pessoa e espere ela." if ultima else
                    "não consulte de novo antes do próximo aviso."))
        db.q("""INSERT INTO canal_mensagens (job_id, passo, de, para, tipo, texto, espelho)
                VALUES (%s, %s, 'esteira', 'central', 'texto', %s, %s)""", r["id"], r.get("current_step"), texto[:4000], chave)
        n += 1
    return n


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
