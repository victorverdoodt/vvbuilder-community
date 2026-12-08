"""O teto de turnos que se ajusta sozinho, por agente, modelo e passo.

O teto de turnos de um passo vem das regras (agent_max_turns) e, no Coder, da estimativa do plano com folga
(grafo_plano.teto_por_estimativa). Quando o agente passa dele, o worker continua a sessão até agents.CONTINUACOES vezes;
passou de novo, o passo falhava com "limite: N turnos" e o job parava como teto de gasto, esperando alguém retomar. No
benchmark de 07/11 (rodada 8), dois casos do MiniMax pararam assim com 23 e 38 turnos contra tetos de 21 e 36, sem
nenhum código errado: o Planner estimou pouco e o modelo precisa de mais turnos que a estimativa.

Agora, por modelo:

    fator    multiplica o teto que o passo teria; começa em 1, sobe FATOR_SOBE a cada passo que bate no teto e desce
             FATOR_DESCE a cada passo que termina dentro dele, entre 1 e FATOR_MAX
    retomada o passo que bate no teto de turnos (não o de custo) roda de novo, até RETOMADAS vezes, com o fator já maior,
             a partir do que ficou no repositório; só depois disso o job para como antes

O teto de custo (budget_usd, job_budget_usd) não muda: dinheiro continua parando o job.
"""

from __future__ import annotations

import math
import re

from . import db

FATOR_SOBE = 1.5
FATOR_DESCE = 0.97
FATOR_MAX = 4.0
RETOMADAS = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS teto_turnos (
  agente text NOT NULL,
  modelo text NOT NULL DEFAULT '',
  passo text NOT NULL,
  fator real NOT NULL DEFAULT 1,
  batidas int NOT NULL DEFAULT 0,
  dentro int NOT NULL DEFAULT 0,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (agente, modelo, passo)
);
"""

NOTA = ("A execução anterior deste passo parou no teto de turnos antes de terminar. O que ela já mudou está no "
        "repositório: confira o estado com `git status` e `git diff`, não refaça o que já está feito e termine o que falta.")


class TetoDeTurnos(Exception):
    """O passo bateu no teto de turnos (não no de custo) depois das continuações do worker."""

    def __init__(self, key: str, error: str):
        super().__init__(f"{key}: {error}")
        self.key, self.error = key, error


def init() -> None:
    db.script(SCHEMA)


def e_teto(error: str | None) -> bool:
    """O erro do worker é o teto de turnos ("limite: 23 turnos, acima do teto..." ou o do Claude Code)."""
    texto = error or ""
    return texto.startswith("limite:") and "turnos" in texto


def retomada(key: str) -> bool:
    """A chave é a de uma retomada pelo teto (code-t1): o passo que só coube com o teto maior não faz o fator descer."""
    return bool(re.search(r"-t\d+$", key))


def _passo(step: str) -> str:
    return step.split("-", 1)[0]


def fator(agente: str | None, modelo: str | None, step: str) -> float:
    try:
        r = db.one("SELECT fator FROM teto_turnos WHERE agente = %s AND modelo = %s AND passo = %s",
                   agente or "", modelo or "", _passo(step))
        return max(1.0, float(r["fator"])) if r and isinstance(r.get("fator"), (int, float)) else 1.0
    except Exception as e:  # o fator ajuda, mas nunca segura o passo
        db.log("teto_turnos", f"fator não lido ({e}); vale 1", "warn")
        return 1.0


def aplicar(limits: dict, agente: str | None, modelo: str | None, step: str) -> tuple[dict, float]:
    """Os limites com o teto de turnos multiplicado pelo fator aprendido, e o fator."""
    f = fator(agente, modelo, step)
    if f <= 1 or not isinstance(limits.get("max_turns"), int):
        return limits, f
    return {**limits, "max_turns": vezes(limits["max_turns"], f)}, f


def vezes(turnos: int, f: float) -> int:
    """Um teto de turnos multiplicado pelo fator."""
    return math.ceil(turnos * f) if f > 1 else turnos


def bateu(agente: str | None, modelo: str | None, step: str) -> float:
    """O passo bateu no teto: o fator sobe. Devolve o novo (1, se não deu para gravar)."""
    try:
        r = db.one("""INSERT INTO teto_turnos (agente, modelo, passo, fator, batidas) VALUES (%s, %s, %s, %s, 1)
                      ON CONFLICT (agente, modelo, passo) DO UPDATE
                      SET fator = LEAST(%s, teto_turnos.fator * %s), batidas = teto_turnos.batidas + 1, updated_at = now()
                      RETURNING fator""",
                   agente or "", modelo or "", _passo(step), min(FATOR_MAX, FATOR_SOBE), FATOR_MAX, FATOR_SOBE)
        return float(r["fator"])
    except Exception as e:
        db.log("teto_turnos", f"fator não gravado ({e})", "warn")
        return 1.0


def dentro(agente: str | None, modelo: str | None, step: str) -> None:
    """O passo terminou dentro do teto: o fator desce devagar, sem passar de 1."""
    try:
        db.q("""UPDATE teto_turnos SET fator = GREATEST(1, fator * %s), dentro = dentro + 1, updated_at = now()
                WHERE agente = %s AND modelo = %s AND passo = %s AND fator > 1""",
             FATOR_DESCE, agente or "", modelo or "", _passo(step))
    except Exception as e:
        db.log("teto_turnos", f"fator não gravado ({e})", "warn")


def estado() -> list[dict]:
    return db.q("SELECT agente, modelo, passo, round(fator::numeric, 2)::float AS fator, batidas, dentro, updated_at "
                "FROM teto_turnos ORDER BY updated_at DESC")
