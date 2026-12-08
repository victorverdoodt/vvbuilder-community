"""Nota do gerente: quem acompanha um job orienta o agente sem esperar a revisão barrar.

POST /api/jobs/{id}/nota (painel ou API, com o autor em "by") grava a nota e a registra nos eventos do job. Ela vai:

- no prompt do próximo passo de agente do job (plan, code, fix, analyze, critique: o payload da tarefa leva as notas);
- para o passo que já está rodando: a resposta do ping do log (/api/worker/tasks/{id}/events) leva as notas, o worker
  grava NOTAS-GERENTE.md (no caderno do item, ou na pasta do job) e a continuação do agente (por tempo ou por turnos)
  recebe as notas novas no prompt; o agente pode reler o arquivo entre turnos;
- para as tentativas seguintes do mesmo item de projeto: as notas de qualquer job do item valem para os próximos.

Com a esteira nova nota_viva, a nota chega à sessão viva do agente (worker nota_viva.py): na próxima volta de ferramenta,
ou na hora, com urgente. E o log do agente com sinal de que ele empacou ou mudou de rumo vira alerta (alertar).

Uma nota é texto de uma pessoa da equipe. Ela orienta o agente, mas não muda gates, revisão nem política.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import db, esteira_nova

router = APIRouter()

SCHEMA = """
CREATE TABLE IF NOT EXISTS notas_gerente (
  id serial PRIMARY KEY,
  job_id int NOT NULL,
  autor text NOT NULL,
  texto text NOT NULL,
  criado timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS notas_gerente_job ON notas_gerente (job_id);
ALTER TABLE notas_gerente ADD COLUMN IF NOT EXISTS urgente boolean NOT NULL DEFAULT false;
"""
MAX = 4000
NO_PROMPT = 20


def init() -> None:
    db.script(SCHEMA)


def adicionar(job_id: int, texto: str, autor: str, urgente: bool = False, canal_id: int | None = None) -> dict:
    texto, autor = texto.strip()[:MAX], (autor.strip() or "painel")[:120]
    nota = db.one("""INSERT INTO notas_gerente (job_id, autor, texto, urgente) VALUES (%s, %s, %s, %s)
                     RETURNING id, autor, texto, criado, urgente""", job_id, autor, texto, urgente)
    assert nota is not None
    no_canal(job_id, nota, canal_id)
    from . import falhar_cedo

    falhar_cedo.avaliar_nota(job_id, nota)  # em sombra: cortar a rodada de gates que já se sabe que falha
    from . import espera_nota

    espera_nota.soltar(job_id, f"nota nº {nota['id']}")  # o job que aguardava esta nota volta
    db.event(job_id, "info", f"Nota do gerente nº {nota['id']} ({autor}{', urgente' if urgente else ''}), {alcance(job_id)}: {texto}")
    return nota


def no_canal(job_id: int, nota: dict, canal_id: int | None) -> None:
    """Fase 5 do canal (canal.py): a nota fica no canal do job, de "gerente", e a aba Canal a mostra junto do resto. A
    que veio do próprio canal (a pessoa escreveu lá para todos) só ganha a marca. Sem o canal, a nota segue igual."""
    try:
        from . import canal
        if canal_id is not None:
            db.q("UPDATE canal_mensagens SET espelho = %s WHERE id = %s AND job_id = %s", f"nota:{nota['id']}", canal_id, job_id)
        else:
            de = "gerente" if nota["autor"] in ("painel", "gerente") else f"gerente:{nota['autor']}"[:60]
            canal.postar(job_id, None, de, "nota", nota["texto"], espelho=f"nota:{nota['id']}")
    except Exception as e:  # noqa: BLE001 - o canal só soma; a nota já está gravada
        db.log("notas", f"job #{job_id}: nota nº {nota['id']} não copiada para o canal: {e}", "warn")


def alcance(job_id: int) -> str:
    """A quem a nota vale, escrito no evento: o feed ao vivo mistura os eventos de todos os jobs, e a nota de um job lida
    ali parecia ir para todos os agentes (o Victor, com a nota nº 3 do job 313 do DW3)."""
    t = (db.one("SELECT ticket FROM jobs WHERE id = %s", job_id) or {}).get("ticket") or {}
    if t.get("kind") == "projeto" and t.get("item") is not None:
        return f"só para o job #{job_id} e os outros jobs do item {t['item']} do projeto {t.get('projeto')}"
    return f"só para o job #{job_id}"


def do_job(job_id: int) -> list[dict]:
    """As notas que valem para o job: as dele e, num item de projeto, as dos outros jobs do mesmo item e, no pedaço de um
    item dividido (esteira nova dividir), as do item de que ele saiu (as mais novas por último, até NO_PROMPT)."""
    rows = db.q("""SELECT n.id, n.job_id, n.autor, n.texto, n.urgente, to_char(n.criado AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"') AS criado
                   FROM notas_gerente n JOIN jobs j ON j.id = n.job_id, jobs a
                   WHERE a.id = %s AND (n.job_id = a.id OR (a.ticket->>'kind' = 'projeto' AND a.ticket->>'item' IS NOT NULL
                         AND j.ticket->>'projeto' = a.ticket->>'projeto' AND j.ticket->>'item' IN (a.ticket->>'item', a.ticket->>'caderno')))
                   ORDER BY n.id DESC LIMIT %s""", job_id, NO_PROMPT)
    return list(reversed(rows))


class Nota(BaseModel):
    texto: str = Field(min_length=1, max_length=MAX)
    by: str = Field(default="painel", max_length=120)
    # Com a esteira nova nota_viva: para a ferramenta em curso, em vez de esperar a próxima volta.
    urgente: bool = False


@router.post("/api/jobs/{job_id}/nota")
def nova(job_id: int, body: Nota):
    if not db.one("SELECT 1 FROM jobs WHERE id = %s", job_id):
        raise HTTPException(404)
    if not body.texto.strip():
        raise HTTPException(400, "A nota está vazia.")
    n = adicionar(job_id, body.texto, body.by, body.urgente)
    return {"ok": True, "id": n["id"]}


class Segurar(BaseModel):
    segurar: bool = True
    by: str = Field(default="painel", max_length=120)


@router.post("/api/jobs/{job_id}/segurar")
def segurar(job_id: int, body: Segurar):
    """Segura o job para revisão humana: aprovado pelo Revisor, ele espera uma pessoa aprovar ou pedir mudança no painel
    (sem o merge automático, inclusive num item de projeto). segurar: false devolve a aprovação automática. Vale até a
    revisão; depois dela, não muda o que já entrou."""
    job = db.one("SELECT status FROM jobs WHERE id = %s", job_id)
    if not job:
        raise HTTPException(404)
    autor = (body.by.strip() or "painel")[:120]
    db.q("UPDATE jobs SET require_approval = %s WHERE id = %s", body.segurar, job_id)
    db.event(job_id, "info", f"{autor} " + ("segurou o job para revisão humana: o PR só entra com uma aprovação no painel"
                                           if body.segurar else "liberou o job: volta a aprovação automática"))
    return {"ok": True, "segurado": body.segurar, "status": job["status"]}


@router.get("/api/jobs/{job_id}/notas")
def listar(job_id: int):
    return do_job(job_id)


# O agente que empacou ou mudou de rumo (DW3, 05/11: o fix-7 do 421 escreveu que desistia, e ninguém viu a tempo de
# mandar uma nota). Só o texto do agente: as linhas de ferramenta (→, ←), do worker e os comandos ficam de fora.
SINAL = re.compile(r"\b(bloqueio|bloquead[oa]|reverti|desisti|fora do escopo)\b", re.I)
NAO_AGENTE = ("→", "←", "$", "[", "sessão ", "aviso:", "erro:")


def alertar(task: dict, linhas: list[str]) -> str | None:
    """Esteira nova nota_viva: o primeiro sinal do passo vira evento e alerta do job (o "Precisa de você" lista, enquanto o
    job roda). Devolve o trecho, ou None."""
    for linha in linhas:
        t = linha.strip()
        if not t or t.startswith(NAO_AGENTE) or not (m := SINAL.search(t)):
            continue
        job = db.one("SELECT ticket, result->'alerta_agente' AS alerta FROM jobs WHERE id = %s", task["job_id"]) or {}
        if (job.get("alerta") or {}).get("passo") == task["key"] or not esteira_nova.ligada(job.get("ticket"), "nota_viva"):
            return None
        trecho = t[max(0, m.start() - 160):m.end() + 160]
        db.merge_result(task["job_id"], {"alerta_agente": {"passo": task["key"], "sinal": m.group(1).lower(), "trecho": trecho,
                                                           "em": datetime.now(timezone.utc).isoformat()}})
        db.event(task["job_id"], "warn", f"{task['key']}: o agente escreveu \"{m.group(1)}\" ({trecho}). Uma nota agora chega à "
                 "sessão dele (esteira nova nota_viva).", task["key"])
        return trecho
    return None
