"""Drenagem de um worker: esvaziar a máquina para atualizar sem esperar um momento sem task (com projeto rodando, esse
momento não chega).

POST /api/workers/{nome}/drenar marca o worker: o claim dele passa a voltar vazio (vale também para worker antigo, que não
conhece a drenagem), os passos que ele já tem terminam normalmente e a resposta do heartbeat leva "drenar": true (o worker
novo para de pedir e grava DRENADO na pasta de dados quando fica sem passo). GET /api/workers/{nome}/drenagem diz quantos
passos ainda rodam lá e "pronto": true quando nenhum: é o que o script de troca espera antes de recriar o contêiner.

A drenagem vale para o processo que estava no ar quando ela foi pedida (o "boot" do heartbeat): o worker novo, recriado
com a imagem nova, volta a pegar task sozinho. DELETE desfaz antes disso.

Com {"pausar": true} a troca não espera os passos: o heartbeat leva "pausar": true, o worker para cada passo que roda
(o agente com a sessão guardada) e o devolve por POST /api/worker/tasks/<id>/pausar, que o põe de volta na fila sem
gastar tentativa e com a sessão em _retomar_sessao. O "pronto" chega em segundos, e o worker novo continua o passo de
onde parou (o passo sem agente recomeça).

Com {"expira_s": N} a drenagem vence sozinha em N segundos. É a rede do script que troca só o orquestrador: o worker
continua o mesmo processo (o mesmo boot), e um DELETE que cai no reinício do orquestrador deixaria o worker parado.

Com {"fixa": true} a drenagem é da máquina, não do processo: vale para o worker recriado com outra imagem e não sai com
a drenagem com prazo nem com o DELETE do script de troca (que só desfaz a parte de prazo e pausa). Só o
DELETE /api/workers/{nome}/drenar?fixa=true a tira. É a da máquina parada de propósito (no DW3, a cota do provedor
acabou, e a troca de imagem trazia o worker de volta pegando passos).

O worker drenado continua vivo (manda heartbeat), e o job fica na máquina que pegou o primeiro passo enquanto ela vive:
sem mais nada, o próximo passo de um job dele esperaria a drenagem acabar. No DW3, o job 430 esperou 1h45 pelo código,
com o plano feito no operador drenado e o PC parado. Por isso a drenagem solta a afinidade (sql_solta): a fixa na hora,
a do processo depois de SOLTA_MIN minutos (a troca de imagem comum termina antes disso e o job fica onde está o disco).
O passo vai para outra máquina, que refaz a pasta pelo checkpoint (leases.py).
"""

from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import db

router = APIRouter()

# A tabela "drenagem" está no esquema base (db.py), porque o claim a consulta.


def sql_drenando(worker_param: str = "%s") -> str:
    """Verdadeiro quando o worker (o processo de agora) está drenando."""
    return (f"EXISTS (SELECT 1 FROM drenagem d JOIN workers wd ON wd.name = d.name WHERE d.name = {worker_param}"
            " AND (d.fixa OR (d.boot IS NOT DISTINCT FROM wd.info->>'boot' AND (d.ate IS NULL OR d.ate > now()))))")


SOLTA_MIN = 10


def sql_solta(worker_col: str) -> str:
    """Verdadeiro quando o job preso ao worker pode ir para outra máquina: drenagem fixa, ou a do processo há SOLTA_MIN min."""
    return (f"EXISTS (SELECT 1 FROM drenagem d JOIN workers wd ON wd.name = d.name WHERE d.name = {worker_col}"
            " AND (d.fixa OR (d.boot IS NOT DISTINCT FROM wd.info->>'boot' AND (d.ate IS NULL OR d.ate > now())"
            f" AND d.desde <= now() - make_interval(mins => {SOLTA_MIN}))))")


def drenando(name: str) -> bool:
    return bool(db.one(f"SELECT {sql_drenando()} AS d", name)["d"])


def pausando(name: str) -> bool:
    return bool(db.one(f"SELECT {sql_drenando()} AND (SELECT pausar FROM drenagem WHERE name = %s) AS p", name, name)["p"])


def estado(name: str) -> dict:
    passos = [r["step"] for r in db.q("SELECT step FROM tasks WHERE status = 'running' AND worker = %s ORDER BY id", name)]
    rodando = len(passos)
    d = drenando(name)
    ate = db.one("""SELECT d.ate, d.fixa, d.boot, d.autor, d.desde, w.info->>'boot' AS boot_atual
                    FROM drenagem d LEFT JOIN workers w ON w.name = d.name WHERE d.name = %s""", name)
    fixa = bool(ate and ate["fixa"])
    # O boot da drenagem e o do processo de agora: a drenagem sem "fixa" vale só enquanto os dois são iguais (o worker
    # recriado volta a pegar passos). Para conferir por que um passo foi pego (DW3, 05/11), sem SQL.
    linha = {"boot": ate["boot"], "boot_atual": ate["boot_atual"], "autor": ate["autor"],
             "desde": ate["desde"].isoformat() if ate.get("desde") else None} if ate else None
    return {"worker": name, "drenar": d, "pausar": d and pausando(name), "rodando": rodando, "passos": passos,
            "pronto": d and rodando == 0,
            "fixa": fixa, "expira_em": ate["ate"].isoformat() if d and not fixa and ate and ate["ate"] else None,
            "linha": linha}


class Pedido(BaseModel):
    by: str = Field(default="painel", max_length=120)
    pausar: bool = False
    expira_s: int | None = Field(default=None, ge=60, le=86400)
    fixa: bool = False


@router.post("/api/workers/{name}/drenar")
def drenar(name: str, body: Pedido | None = None):
    w = db.one("SELECT info->>'boot' AS boot FROM workers WHERE name = %s", name)
    if not w:
        raise HTTPException(404, "Worker desconhecido.")
    autor = ((body.by if body else "") or "painel").strip()[:120]
    pausar = bool(body and body.pausar)
    expira = body.expira_s if body else None
    fixa = bool(body and body.fixa)
    # A fixa que já havia fica: a drenagem com prazo do script de troca não a rebaixa.
    db.q("""INSERT INTO drenagem (name, boot, autor, pausar, ate, fixa)
            VALUES (%s, %s, %s, %s, CASE WHEN %s::int IS NULL THEN NULL ELSE now() + make_interval(secs => %s::int) END, %s)
            ON CONFLICT (name) DO UPDATE SET boot = EXCLUDED.boot, autor = EXCLUDED.autor, pausar = EXCLUDED.pausar,
              ate = EXCLUDED.ate, fixa = drenagem.fixa OR EXCLUDED.fixa, desde = now()""",
         name, w["boot"], autor, pausar, expira, expira, fixa)
    db.log("workers", f"{name} drenando{' (fixa: vale para o worker recriado)' if fixa else ''} ({autor}): não pega task nova; "
           + ("as que tem param e voltam para a fila, de onde pararam" if pausar else "as que tem terminam")
           + (f"; vence em {expira} s" if expira else ""))
    return estado(name)


class Pausa(BaseModel):
    worker: str = Field(max_length=200)
    sessao: str | None = Field(default=None, max_length=200)
    # Os arquivos que o passo já tinha mudado (worker rodada.py): se a volta for em outra máquina, a rodada conta com eles.
    arquivos: list[str] | None = Field(default=None, max_length=500)


def pausar_passo(task_id: int, body: Pausa) -> dict:
    """O worker parou o passo para ser atualizado: volta para a fila sem gastar tentativa (é a mesma máquina, ou outra pelo
    checkpoint), com a sessão do agente para continuar dela."""
    arquivos = json.dumps(sorted({a[:1000] for a in body.arquivos})) if body.arquivos else None
    t = db.one("""UPDATE tasks SET status = 'queued', claimed_at = NULL, heartbeat_at = NULL,
                  payload = CASE WHEN %s::text IS NULL THEN payload - '_retomar_sessao'
                                 ELSE payload || jsonb_build_object('_retomar_sessao', %s::text) END
                            || CASE WHEN %s::jsonb IS NULL THEN '{}'::jsonb ELSE jsonb_build_object('_rodada_pausada', %s::jsonb) END
                  WHERE id = %s AND status = 'running' AND worker = %s RETURNING job_id, key""",
               body.sessao, body.sessao, arquivos, arquivos, task_id, body.worker)
    if t is None:
        raise HTTPException(409, f"o passo não é mais de {body.worker}")
    db.event(t["job_id"], "info", f"{t['key']}: pausado para atualizar {body.worker}; volta para a fila "
             + (f"e continua da sessão {body.sessao}" if body.sessao else "e recomeça"), t["key"])
    return {"ok": True}


@router.delete("/api/workers/{name}/drenar")
def desfazer(name: str, fixa: bool = False):
    """Desfaz a drenagem. A fixa só sai com ?fixa=true: sem ele, a dela fica e só a parte de prazo e pausa sai."""
    if fixa:
        db.q("DELETE FROM drenagem WHERE name = %s", name)
        db.log("workers", f"{name}: drenagem fixa desfeita; volta a pegar task")
    else:
        db.q("DELETE FROM drenagem WHERE name = %s AND NOT fixa", name)
        db.q("UPDATE drenagem SET pausar = false, ate = NULL WHERE name = %s AND fixa", name)
    return estado(name)


@router.get("/api/workers/{name}/drenagem")
def consultar(name: str):
    if not db.one("SELECT 1 FROM workers WHERE name = %s", name):
        raise HTTPException(404, "Worker desconhecido.")
    return estado(name)
