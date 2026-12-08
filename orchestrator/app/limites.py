"""Os limites de uso dos planos que o worker lê do provedor (worker/vvbuilder_worker/limites.py): a janela de 5 h e a de
7 dias da assinatura do Claude, a primária e a secundária do ChatGPT no Codex, o limite diário do OpenRouter, o saldo da
DeepSeek e do OpenRouter e o reset que qualquer provedor diz numa resposta 429.

Três usos:
- a espera da cota (cotas.py, grafo_despacho.esperar_cota) termina na hora em que o provedor disse que volta, em vez de
  esperar o teste da chave ou as COTA_AVISO_H horas; com o reset conhecido, a espera vai até ele, mesmo além de
  COTA_ESPERA_MAX_S;
- o roteador (agente auto) deixa para o fim do nível o provedor com uma janela acima de ALTO por cento, antes de o
  provedor recusar;
- o painel (Uso e custo) e o GET /api/limites mostram cada janela, o uso, o reset e o saldo.

Provedor sem nada disso fica como antes: a cota descoberta pela recusa.
"""

from __future__ import annotations

from datetime import datetime, timezone

from . import db

# Acima disto (por cento de uma janela que ainda não voltou) o roteador deixa o provedor para o fim do nível.
ALTO = 90.0
# Um bloqueio que volta em menos que isto é o limite por minuto (o portão já segura, gateway.RITMO), não o plano.
CURTO_S = 600.0
# Uma recusa sem hora de volta vale por isto.
SEM_RESET_S = 3600.0
# Leituras mais velhas que isto saem da conta (a janela semanal é a maior).
GUARDA_S = 8 * 86400.0

# O provedor da cota (cotas.provedor: a CLI, ou o prefixo do modelo no OpenCode, ou o nome da chave) -> o do portão.
PORTAO = {"claude-code": "anthropic", "anthropic": "anthropic", "codex": "openai", "openai": "openai",
          "gemini": "gemini", "google": "gemini", "openrouter": "openrouter", "deepseek": "deepseek",
          "opencode-go": "opencode", "opencode": "opencode", "nvidia": "nvidia"}


def portao(prov: str | None) -> str:
    return PORTAO.get(prov or "", prov or "")


def _quando(v) -> datetime | None:
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    if not v:
        return None
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def gravar(maquina: str | None, leituras: list[dict] | None) -> int:
    """As leituras do heartbeat; a mais nova de cada (provedor, janela) fica, venha de que máquina vier."""
    n = 0
    for l in (leituras or [])[:100]:
        if not isinstance(l, dict) or not l.get("provedor") or not l.get("janela") or not (em := _quando(l.get("em"))):
            continue
        try:
            db.q("""INSERT INTO limites (provedor, janela, usado, reset, saldo, moeda, bloqueado, fonte, maquina, em)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (provedor, janela) DO UPDATE SET usado = EXCLUDED.usado, reset = EXCLUDED.reset,
                      saldo = EXCLUDED.saldo, moeda = EXCLUDED.moeda, bloqueado = EXCLUDED.bloqueado, fonte = EXCLUDED.fonte,
                      maquina = EXCLUDED.maquina, em = EXCLUDED.em
                    WHERE limites.em < EXCLUDED.em""",
                 str(l["provedor"])[:40], str(l["janela"])[:40], l.get("usado"), _quando(l.get("reset")), l.get("saldo"),
                 (str(l["moeda"])[:8] if l.get("moeda") else None), bool(l.get("bloqueado")), str(l.get("fonte") or "")[:20],
                 maquina, em)
            n += 1
        except Exception as e:  # noqa: BLE001 - a leitura nunca derruba o heartbeat
            db.log("limites", f"leitura de {l.get('provedor')} não gravada: {e}", "warn")
    return n


def atuais() -> list[dict]:
    try:
        return db.q("""SELECT provedor, janela, usado, reset, saldo, moeda, bloqueado, fonte, maquina, em FROM limites
                       WHERE em > now() - make_interval(secs => %s) ORDER BY provedor, janela""", GUARDA_S) or []
    except Exception:  # noqa: BLE001
        return []


def _vale(l: dict, agora: datetime) -> bool:
    """A leitura ainda diz algo agora: a janela não voltou (ou, sem reset, a recusa é recente)."""
    reset, em = _quando(l.get("reset")), _quando(l.get("em"))
    if reset is not None:
        return reset > agora and (em is None or (reset - em).total_seconds() >= CURTO_S)
    # Um 429 sem hora de volta é, quase sempre, o limite por minuto: não tira o provedor da frente.
    return bool(l.get("bloqueado")) and l.get("fonte") != "429" and em is not None and (agora - em).total_seconds() < SEM_RESET_S


def motivo(l: dict, agora: datetime | None = None) -> str | None:
    """Por que esta leitura tira o provedor da frente; None quando não tira."""
    agora = agora or datetime.now(timezone.utc)
    saldo = l.get("saldo")
    if saldo is not None and saldo <= 0 and l.get("bloqueado"):
        return f"{l['provedor']}: sem saldo"
    if not _vale(l, agora):
        return None
    usado = l.get("usado")
    reset = _quando(l.get("reset"))
    volta = f", volta às {reset:%H:%M} UTC" if reset else ""
    if l.get("bloqueado"):
        return f"{l['provedor']} ({l['janela']}): recusando{volta}"
    if usado is not None and usado >= ALTO:
        return f"{l['provedor']} ({l['janela']}): {usado:.0f}% usado{volta}"
    return None


def perto(leituras: list[dict] | None = None, agora: datetime | None = None) -> dict[str, str]:
    """Provedor do portão -> o motivo, para os que estão no limite ou perto dele agora."""
    out: dict[str, str] = {}
    for l in atuais() if leituras is None else leituras:
        if (m := motivo(l, agora)) and l["provedor"] not in out:
            out[l["provedor"]] = m
    return out


def volta(prov: str | None, leituras: list[dict] | None = None, agora: datetime | None = None) -> datetime | None:
    """Quando o provedor da cota (cotas.provedor) volta, se ele disse: o reset mais tarde das janelas esgotadas."""
    agora = agora or datetime.now(timezone.utc)
    g = portao(prov)
    resets = [_quando(l.get("reset")) for l in (atuais() if leituras is None else leituras)
              if l.get("provedor") == g and (l.get("bloqueado") or (l.get("usado") or 0) >= 100) and _vale(l, agora)]
    resets = [r for r in resets if r is not None]
    return max(resets) if resets else None


def espera_max(volta_em: datetime | None, padrao_s: float, agora: datetime | None = None) -> float:
    """Quanto a espera da cota pode durar: o padrão, ou até o reset conhecido e mais 15 minutos."""
    if volta_em is None:
        return padrao_s
    resta = (volta_em - (agora or datetime.now(timezone.utc))).total_seconds() + 900
    return max(padrao_s, resta) if padrao_s else 0.0


def para_painel() -> list[dict]:
    agora = datetime.now(timezone.utc)
    return [{**l, "motivo": motivo(l, agora), "vale": _vale(l, agora) or l.get("saldo") is not None} for l in atuais()]
