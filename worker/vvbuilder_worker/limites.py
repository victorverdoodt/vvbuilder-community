"""Os limites de uso dos planos, lidos do provedor: quanto da janela já foi usado, quando ela volta e o saldo.

Uma leitura é o mesmo dicionário para qualquer provedor (o do portão: anthropic, openai, gemini, openrouter, deepseek,
opencode, nvidia):

    {"provedor", "janela", "usado" (0 a 100 ou None), "reset" (ISO UTC ou None), "saldo" (ou None), "moeda",
     "bloqueado" (o provedor recusa até o reset), "fonte" ("cabecalho", "429", "chave"), "em" (ISO UTC)}

As fontes, da mais rica para a mais pobre:
- os cabeçalhos de toda resposta que passa pelo portão (gateway.py). A assinatura do Claude manda as janelas de 5 h e
  de 7 dias (anthropic-ratelimit-unified-<janela>-utilization/-reset/-status); a do ChatGPT no Codex manda a primária e
  a secundária (x-codex-<primary|secondary>-used-percent/-window-minutes/-reset-at); o OpenRouter manda o limite
  diário dos modelos grátis (x-ratelimit-limit/-remaining/-reset);
- a resposta 429 de qualquer provedor: Retry-After, x-ratelimit-reset ou o texto do corpo ("retryDelay": "23s",
  "reset after 2h3m", "try again in 5m", "resets at <ISO>");
- o teste da chave no worker (agent_keys.py): o saldo da DeepSeek (/user/balance) e o crédito do OpenRouter
  (/api/v1/key).

O que nenhum provedor diz fica como antes: a cota descoberta pela recusa (agents.COTA) e a espera de cotas.py. As
leituras vão no heartbeat para o orquestrador (orchestrator/app/limites.py), que as usa no roteador, na espera da cota e
no painel. A ideia veio do t3code (MIT, T3 Tools Inc.), que lê os limites do Claude e do Codex no próprio adaptador.
"""

from __future__ import annotations

import email.utils
import json
import re
import threading
import time

# Leituras guardadas por (provedor, janela); a mais nova fica. As de mais de GUARDA_S saem do heartbeat.
GUARDA_S = 8 * 86400
_atual: dict[tuple[str, str], dict] = {}
_lock = threading.Lock()

_UNIFICADO = re.compile(r"^anthropic-ratelimit-unified-(?P<j>[a-z0-9_]+)-(?P<c>utilization|reset|status)$")
_CODEX = re.compile(r"^x-codex-(?P<j>primary|secondary)-(?P<c>used-percent|window-minutes|reset-at|reset-after-seconds)$")
# "2h3m4s", "1h 2m", "45s", "23.5s": a duração de um texto de espera.
_DURACAO = r"(?:(\d+(?:\.\d+)?)\s*h(?:ours?)?\s*)?(?:(\d+(?:\.\d+)?)\s*m(?:in(?:utes?)?)?\s*)?(?:(\d+(?:\.\d+)?)\s*s(?:ec(?:onds?)?)?)?"
_ESPERA_TEXTO = re.compile(r"(?:reset(?:s)? (?:after|in)|try again in|retry (?:after|in)|cooling down for)\s+" + _DURACAO, re.I)
_RETRY_DELAY = re.compile(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"')
_RESET_ISO = re.compile(r"resets? (?:at|on) (\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)", re.I)


def _iso(epoch: float | None) -> str | None:
    if epoch is None or epoch <= 0:
        return None
    if epoch > 1e12:  # milissegundos (o OpenRouter)
        epoch /= 1000
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


def _num(v) -> float | None:
    try:
        n = float(str(v).strip())
    except (TypeError, ValueError):
        return None
    return n if n == n and abs(n) != float("inf") else None


def _leitura(provedor: str, janela: str, agora: float, fonte: str, usado: float | None = None, reset: float | None = None,
             saldo: float | None = None, moeda: str | None = None, bloqueado: bool = False) -> dict:
    return {"provedor": provedor, "janela": janela, "usado": None if usado is None else round(max(0.0, min(usado, 100.0)), 1),
            "reset": _iso(reset), "saldo": saldo, "moeda": moeda, "bloqueado": bool(bloqueado), "fonte": fonte,
            "em": _iso(agora)}


def _duracao(m: re.Match) -> float | None:
    h, mi, s = (float(x) if x else 0.0 for x in m.groups()[-3:])
    total = h * 3600 + mi * 60 + s
    return total or None


def espera_do_texto(texto: str) -> float | None:
    """Segundos até o provedor voltar, quando o texto do erro diz; None quando não diz."""
    if not texto:
        return None
    if m := _RETRY_DELAY.search(texto):
        return float(m.group(1)) or None
    if m := _ESPERA_TEXTO.search(texto):
        return _duracao(m)
    return None


def reset_do_texto(texto: str, agora: float | None = None) -> float | None:
    """O instante (epoch) em que o provedor volta, pelo texto do erro."""
    agora = time.time() if agora is None else agora
    if m := _RESET_ISO.search(texto or ""):
        try:
            iso = m.group(1).replace("Z", "+00:00")
            from datetime import datetime

            return datetime.fromisoformat(iso if ("+" in iso[10:] or "-" in iso[10:]) else iso + "+00:00").timestamp()
        except ValueError:
            pass
    espera = espera_do_texto(texto)
    return agora + espera if espera else None


def _retry_after(valor: str | None, agora: float) -> float | None:
    if not valor:
        return None
    if (n := _num(valor)) is not None:
        return agora + n if n > 0 else None
    try:
        return email.utils.parsedate_to_datetime(valor).timestamp()
    except (TypeError, ValueError):
        return None


def dos_cabecalhos(provedor: str, status: int, cabecalhos, corpo: str = "", agora: float | None = None) -> list[dict]:
    """As leituras de uma resposta do provedor. cabecalhos: pares (nome, valor) ou dict."""
    agora = time.time() if agora is None else agora
    pares = list(cabecalhos.items() if hasattr(cabecalhos, "items") else cabecalhos or [])
    h = {str(k).lower(): str(v) for k, v in pares}
    leituras: list[dict] = []

    unificado: dict[str, dict] = {}
    codex: dict[str, dict] = {}
    for nome, valor in h.items():
        if (m := _UNIFICADO.match(nome)) and m.group("j") not in ("overage", "fallback"):
            unificado.setdefault(m.group("j"), {})[m.group("c")] = valor
        elif m := _CODEX.match(nome):
            codex.setdefault(m.group("j"), {})[m.group("c")] = valor
    for janela, c in unificado.items():
        uso = _num(c.get("utilization"))
        if uso is None and "status" not in c:
            continue
        leituras.append(_leitura(provedor, janela, agora, "cabecalho", None if uso is None else uso * 100,
                                 _num(c.get("reset")), bloqueado=c.get("status") == "rejected"))
    for janela, c in codex.items():
        reset = _num(c.get("reset-at"))
        if reset is None and (depois := _num(c.get("reset-after-seconds"))) is not None:
            reset = agora + depois
        minutos = _num(c.get("window-minutes"))
        nome = f"{janela}-{int(minutos)}min" if minutos else janela
        uso = _num(c.get("used-percent"))
        leituras.append(_leitura(provedor, nome, agora, "cabecalho", uso, reset, bloqueado=uso is not None and uso >= 100))

    limite, resta = _num(h.get("x-ratelimit-limit")), _num(h.get("x-ratelimit-remaining"))
    if limite and resta is not None:
        leituras.append(_leitura(provedor, "pedidos", agora, "cabecalho", (limite - resta) / limite * 100,
                                 _num(h.get("x-ratelimit-reset")), bloqueado=resta <= 0))

    if status == 429 and not any(l["bloqueado"] for l in leituras):
        reset = _retry_after(h.get("retry-after"), agora) or _num(h.get("x-ratelimit-reset")) or reset_do_texto(corpo, agora)
        if reset and reset > 1e12:
            reset /= 1000
        leituras.append(_leitura(provedor, "429", agora, "429", 100.0, reset, bloqueado=True))
    return leituras


def do_saldo(provedor: str, corpo: bytes | str, agora: float | None = None) -> list[dict]:
    """O saldo do teste da chave: a DeepSeek (/user/balance) e o OpenRouter (/api/v1/key)."""
    agora = time.time() if agora is None else agora
    try:
        dado = json.loads(corpo or b"{}")
    except ValueError:
        return []
    if not isinstance(dado, dict):
        return []
    if provedor == "deepseek":
        infos = [i for i in dado.get("balance_infos") or [] if isinstance(i, dict)]
        if not infos and "is_available" not in dado:
            return []
        i = infos[0] if infos else {}
        return [_leitura(provedor, "saldo", agora, "chave", saldo=_num(i.get("total_balance")), moeda=i.get("currency"),
                         bloqueado=dado.get("is_available") is False)]
    if provedor == "openrouter":
        d = dado.get("data") if isinstance(dado.get("data"), dict) else {}
        limite, uso, resta = _num(d.get("limit")), _num(d.get("usage")), _num(d.get("limit_remaining"))
        if limite is None and uso is None:
            return []
        usado = (limite - resta) / limite * 100 if limite and resta is not None else (uso / limite * 100 if limite and uso is not None else None)
        return [_leitura(provedor, "credito", agora, "chave", usado, saldo=resta, moeda="USD",
                         bloqueado=resta is not None and resta <= 0)]
    return []


def registrar(leituras: list[dict]) -> None:
    with _lock:
        for l in leituras:
            _atual[(l["provedor"], l["janela"])] = l


def da_resposta(provedor: str, status: int, cabecalhos, corpo: str = "") -> None:
    """O portão (gateway.py) e o teste da chave chamam isto em cada resposta; a leitura nunca derruba o pedido."""
    try:
        registrar(dos_cabecalhos(provedor, status, cabecalhos, corpo))
    except Exception:  # noqa: BLE001
        pass


def para_heartbeat(agora: float | None = None) -> list[dict]:
    """As leituras dos últimos GUARDA_S, a mais nova primeiro (vão no heartbeat)."""
    agora = time.time() if agora is None else agora
    corte = _iso(agora - GUARDA_S) or ""
    with _lock:
        for k in [k for k, l in _atual.items() if (l.get("em") or "") < corte]:
            _atual.pop(k, None)
        return sorted(_atual.values(), key=lambda l: l.get("em") or "", reverse=True)[:50]
