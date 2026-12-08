"""Fila de saída: os comentários que o VVBuilder deixa no ticket (issue do GitHub, PR, Jira, Linear, GitLab).

Cada mensagem é gravada antes e enviada depois, pelo líder, a cada SAIDAS_S segundos. A que falha volta com espera
crescente (5 s, dobrando até 5 min). As mensagens de um mesmo destino saem na ordem em que entraram: a confirmação vem
antes do resultado. Uma mensagem que falhou três vezes seguidas deixa as de trás passarem e aparece como problema no
painel até sair. Só é descartada quando o destino diz que nunca vai receber (404, 410, conversa trancada), e o
descarte fica registrado com o motivo.

Toda mensagem tem no máximo LIMITE_PALAVRAS palavras: o detalhe técnico fica no PR e no painel.
"""

from __future__ import annotations

import os
import re

from . import db

SAIDAS_S = 5.0
LIMITE_PALAVRAS = 100
FALHAS_PROBLEMA = 3
ESPERA_MIN_S, ESPERA_MAX_S = 5, 300
# Jira, Linear e GitLab: o comentário sai com a conta de uma pessoa (o token da conexão), então diz que é automático.
MARCA_TRACKER = "(mensagem automática do VVBuilder) "

SCHEMA = """
CREATE TABLE IF NOT EXISTS saidas (
  id bigserial PRIMARY KEY,
  job_id int REFERENCES jobs(id) ON DELETE CASCADE,
  destino jsonb NOT NULL,
  chave text NOT NULL,
  texto text NOT NULL,
  tentativas int NOT NULL DEFAULT 0,
  erro text,
  proxima timestamptz NOT NULL DEFAULT now(),
  enviada_em timestamptz,
  descartada_em timestamptz,
  motivo text,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS saidas_pendentes ON saidas (chave, id) WHERE enviada_em IS NULL AND descartada_em IS NULL;
"""


def init() -> None:
    db.script(SCHEMA)
    from . import replicas
    replicas.leader_loop("saidas", enviar_pendentes, SAIDAS_S)


def curto(texto: str, limite: int = LIMITE_PALAVRAS) -> str:
    """Corta em `limite` palavras, sem quebrar o link do fim quando ele cabe."""
    palavras = texto.split()
    if len(palavras) <= limite:
        return texto.strip()
    return " ".join(palavras[:limite]).rstrip(",;:") + "…"


def chave(destino: dict) -> str:
    if destino["kind"] == "github":
        return f"github:{destino['connection_id']}:{destino['repo'].lower()}#{destino['number']}"
    return f"tracker:{destino['source_id']}:{destino['external_id']}"


def enfileirar(job_id: int | None, destino: dict, texto: str) -> int | None:
    texto = curto(texto)
    if destino["kind"] == "tracker":
        texto = MARCA_TRACKER + texto
    row = db.one("INSERT INTO saidas (job_id, destino, chave, texto) VALUES (%s, %s, %s, %s) RETURNING id",
                 job_id, db.j(destino), chave(destino), texto)
    return row["id"] if row else None


def _mandar(destino: dict, texto: str) -> None:
    from . import github, trackers
    if destino["kind"] == "github":
        github.comment(int(destino["connection_id"]), destino["repo"], int(destino["number"]), texto)
    else:
        trackers.comment_on(int(destino["source_id"]), destino["external_id"], texto)


def _nunca_chega(e: Exception) -> str | None:
    """O motivo de descartar: o destino respondeu que não existe mais ou não aceita comentário. None = tentar de novo."""
    status = getattr(e, "status", None)
    texto = str(e)
    if status in (404, 410) or re.search(r"\b(404|410)\b", texto[:200]):
        return "o destino não existe mais (apagado, ou o app perdeu o acesso)"
    if status in (403, 422) and re.search(r"lock", texto, re.IGNORECASE):
        return "a conversa está trancada"
    return None


def enviar_pendentes() -> int:
    """Uma passada: por destino, na ordem; a primeira que falha segura as de trás até falhar FALHAS_PROBLEMA vezes."""
    rows = db.q("""SELECT id, job_id, destino, chave, texto, tentativas, proxima <= now() AS vez FROM saidas
                   WHERE enviada_em IS NULL AND descartada_em IS NULL ORDER BY chave, id LIMIT 500""")
    enviadas, bloqueada = 0, set()
    for r in rows:
        if r["chave"] in bloqueada:
            continue
        if not r["vez"]:
            if r["tentativas"] < FALHAS_PROBLEMA:
                bloqueada.add(r["chave"])
            continue
        try:
            _mandar(r["destino"], r["texto"])
        except Exception as e:
            motivo = _nunca_chega(e)
            if motivo:
                db.q("UPDATE saidas SET descartada_em = now(), motivo = %s, erro = %s WHERE id = %s", motivo, str(e)[:500], r["id"])
                if r["job_id"]:
                    db.event(r["job_id"], "info", f"Comentário no ticket descartado: {motivo}.")
                continue
            n = r["tentativas"] + 1
            espera = min(ESPERA_MIN_S * 2 ** (n - 1), ESPERA_MAX_S)
            db.q("UPDATE saidas SET tentativas = %s, erro = %s, proxima = now() + make_interval(secs => %s) WHERE id = %s",
                 n, str(e)[:500], espera, r["id"])
            if n == FALHAS_PROBLEMA:
                db.log("saidas", f"comentário {r['id']} (job #{r['job_id']}) falhou {n} vezes: {e}", "warn")
            if n < FALHAS_PROBLEMA:
                bloqueada.add(r["chave"])
            continue
        db.q("UPDATE saidas SET enviada_em = now(), erro = NULL WHERE id = %s", r["id"])
        enviadas += 1
    return enviadas


def problemas() -> list[dict]:
    """As mensagens que falharam FALHAS_PROBLEMA vezes ou mais e ainda não saíram (o bloco "Espera você" do painel)."""
    return db.q("""SELECT id, job_id, destino, texto, tentativas, erro, created_at FROM saidas
                   WHERE enviada_em IS NULL AND descartada_em IS NULL AND tentativas >= %s ORDER BY id""", FALHAS_PROBLEMA)


def retirar(saida_id: int, by: str) -> bool:
    row = db.one("""UPDATE saidas SET descartada_em = now(), motivo = %s WHERE id = %s AND enviada_em IS NULL AND descartada_em IS NULL
                    RETURNING id""", f"retirada por {by}", saida_id)
    return row is not None
