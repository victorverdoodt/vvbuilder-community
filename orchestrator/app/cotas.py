"""A cota do provedor que acabou: o worker para a CLI na hora (agents.VigiaCota) e diz "provedor: <cli> (<modelo>) recusou:
cota esgotada (...)", ou segue no modelo de reserva (o resultado do passo traz modelo_reserva). O provedor e a hora ficam
aqui, para o painel e o /api/espera mostrarem "cota esgotada em <provedor>" por COTA_AVISO_H horas depois da última
recusa (pedido do DW3: as mortes por -9 eram o OpenCode Go sem cota, repetindo em silêncio)."""

import os
import re

from . import db, limites

COTA_AVISO_H = 6.0
RECUSA = re.compile(r"provedor: (\S+)(?: \(([^)]+)\))? recusou: cota esgotada(?: \((.*)\))?", re.S)


def provedor(agente: str, modelo: str | None) -> str:
    """De quem é a cota: no OpenCode, o provedor do modelo (opencode-go/..., deepseek/...); nas outras CLIs, a CLI."""
    return modelo.split("/", 1)[0] if modelo and "/" in modelo else agente


def do_erro(erro: str | None) -> tuple[str, str | None, str] | None:
    """(provedor, modelo, trecho) do erro do passo quando é a cota que acabou; None nos outros erros."""
    m = RECUSA.search(str(erro or ""))
    if not m:
        return None
    return provedor(m.group(1), m.group(2)), m.group(2), (m.group(3) or "").strip()[:200]


def registrar(prov: str, modelo: str | None, trecho: str, job_id: int | None, em: str | None = None) -> None:
    """em: a hora do teste da chave no worker (sem ela, agora). O mesmo teste de novo no heartbeat não muda nada. A hora
    em que o provedor disse que volta (limites.volta) fica em "volta": a marca vale até ela, e não por COTA_AVISO_H."""
    try:
        volta = limites.volta(prov)
        r = db.one("""INSERT INTO cotas (provedor, modelo, erro, job_id, volta, em) VALUES (%s, %s, %s, %s, %s, coalesce(%s::timestamptz, now()))
                      ON CONFLICT (provedor) DO UPDATE SET modelo = coalesce(EXCLUDED.modelo, cotas.modelo), erro = EXCLUDED.erro,
                      job_id = coalesce(EXCLUDED.job_id, cotas.job_id), em = EXCLUDED.em, volta = EXCLUDED.volta
                      WHERE cotas.em < EXCLUDED.em RETURNING provedor""", prov, modelo, trecho, job_id, volta, em)
        if not r:
            return
        db.log("cotas", f"cota esgotada em {prov}" + (f" ({modelo})" if modelo else "") + (f", job #{job_id}" if job_id else "")
               + (f": {trecho}" if trecho else "") + (f"; o provedor diz que volta às {volta:%H:%M} UTC de {volta:%d/%m}" if volta else ""),
               "warn")
    except Exception as e:  # noqa: BLE001 - o aviso nunca derruba o passo
        db.log("cotas", f"cota de {prov} não registrada: {e}", "warn")


def definir_volta(prov: str, volta) -> None:
    """A hora em que o provedor volta, lida depois da recusa (o heartbeat chega depois do passo)."""
    try:
        db.q("UPDATE cotas SET volta = %s WHERE provedor = %s AND volta IS NULL", volta, prov)
    except Exception:  # noqa: BLE001
        pass


def do_passo(job_id: int, erro: str | None) -> None:
    """O passo falhou: registra quando foi a cota."""
    if c := do_erro(erro):
        registrar(*c, job_id)


def ativas() -> list[dict]:
    """As cotas recusadas que valem agora, a mais nova primeiro: até a hora em que o provedor disse que volta (volta) ou,
    sem ela, por COTA_AVISO_H horas."""
    return db.q("""SELECT provedor, modelo, erro, job_id, em, volta FROM cotas
                   WHERE CASE WHEN volta IS NOT NULL THEN volta > now() ELSE em > now() - make_interval(secs => %s) END
                   ORDER BY em DESC""", COTA_AVISO_H * 3600)


def liberar(prov: str, by: str) -> bool:
    """Quem recarregou o saldo diz que a cota voltou: o passo em esperar_cota roda de novo no próximo olhar, sem esperar o
    teste da chave (DW3, 05/11: a DEEPSEEK_API_KEY do env do worker não era testada e a marca ficava até COTA_AVISO_H).
    Se a cota não voltou, o passo bate nela de novo e a marca volta."""
    if not db.q("DELETE FROM cotas WHERE provedor = %s RETURNING provedor", prov):
        return False
    db.log("cotas", f"cota de {prov} liberada por {by}: os passos que esperavam rodam de novo", "info")
    return True


# A chave do painel -> de quem é a cota (o mesmo nome que provedor() dá ao modelo).
PROVEDOR_DA_CHAVE = {"OPENCODE_API_KEY": "opencode-go", "DEEPSEEK_API_KEY": "deepseek", "OPENAI_API_KEY": "openai",
                     "CODEX_API_KEY": "codex", "ANTHROPIC_API_KEY": "anthropic", "GEMINI_API_KEY": "google",
                     "GOOGLE_GENERATIVE_AI_API_KEY": "google", "OPENROUTER_API_KEY": "openrouter",
                     "NVIDIA_API_KEY": "nvidia"}


def dos_testes(chaves: dict) -> None:
    """O teste das chaves no worker (heartbeat): cota esgotada registra sem um passo bater nela; a chave que voltou a
    responder tira a cota registrada antes do teste."""
    for var, t in (chaves or {}).items():
        prov = PROVEDOR_DA_CHAVE.get(var)
        if not prov or not isinstance(t, dict) or not t.get("em"):
            continue
        if t.get("cota"):
            registrar(prov, None, str(t.get("erro") or "")[:200], None, t["em"])
        elif t.get("ok") is True:
            try:
                db.q("DELETE FROM cotas WHERE provedor = %s AND em < %s::timestamptz", prov, t["em"])
            except Exception:  # noqa: BLE001
                pass
