"""Medidor do portão: os tokens que cada chamada a um modelo gastou, por job, lidos da própria resposta da API.

As CLIs de agente informam o uso delas (observe.py); um comando externo (externo.py, o juiz do ReviewBench, por exemplo)
não informa nada. Para ele, o portão guarda o começo e o fim de cada resposta do provedor e lê o "usage" que a API
devolve: no JSON da resposta, ou nos eventos do streaming (message_start e message_delta da Anthropic, o último pedaço
com "usage" das APIs no formato da OpenAI). Só os jobs ligados aqui são medidos.
"""

from __future__ import annotations

import json
import threading
import zlib

# O começo e o fim de cada resposta: o uso fica no começo (message_start) e no fim (message_delta, último pedaço).
PONTA = 1 << 20

_lock = threading.Lock()
_usage: dict[int, dict[str, dict[str, int]]] = {}


def ligar(job_id: int) -> None:
    with _lock:
        _usage.setdefault(job_id, {})


def ligado(job_id: int | None) -> bool:
    with _lock:
        return job_id in _usage


def uso(job_id: int) -> dict[str, dict[str, int]]:
    with _lock:
        return {m: dict(u) for m, u in (_usage.get(job_id) or {}).items()}


def desligar(job_id: int) -> dict[str, dict[str, int]]:
    with _lock:
        return _usage.pop(job_id, None) or {}


class Captura:
    """O que o portão guarda de uma resposta enquanto a repassa: o primeiro e o último MB."""

    def __init__(self) -> None:
        self.head = bytearray()
        self.tail = bytearray()
        self.cut = False

    def add(self, chunk: bytes) -> None:
        if len(self.head) < PONTA:
            room = PONTA - len(self.head)
            self.head += chunk[:room]
            chunk = chunk[room:]
        if chunk:
            self.tail += chunk
            if len(self.tail) > PONTA:
                del self.tail[: len(self.tail) - PONTA]
                self.cut = True

    def body(self) -> tuple[bytes, bool]:
        return bytes(self.head) + (b"\n" if self.cut else b"") + bytes(self.tail), self.cut


def registrar(job_id: int, captura: Captura, content_type: str = "", encoding: str = "") -> None:
    body, cut = captura.body()
    if encoding.lower() == "gzip" and not cut:
        try:
            body = zlib.decompress(body, 16 + zlib.MAX_WBITS)
        except zlib.error:
            return
    for model, u in ler(body.decode("utf-8", "replace"), content_type):
        with _lock:
            if job_id not in _usage:
                return
            total = _usage[job_id].setdefault(model, {"input": 0, "output": 0, "cache_read": 0, "cache_creation": 0, "calls": 0})
            for k in ("input", "output", "cache_read", "cache_creation"):
                total[k] += u.get(k, 0)
            total["calls"] += 1


def _int(v) -> int:
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


def _de(usage: dict) -> dict[str, int]:
    """O uso no formato da Anthropic (input_tokens, cache_*_input_tokens) ou da OpenAI (prompt_tokens com cached_tokens)."""
    if "input_tokens" in usage or "output_tokens" in usage:
        return {"input": _int(usage.get("input_tokens")), "output": _int(usage.get("output_tokens")),
                "cache_read": _int(usage.get("cache_read_input_tokens")), "cache_creation": _int(usage.get("cache_creation_input_tokens"))}
    # A OpenAI conta o cache em prompt_tokens_details; a DeepSeek, em prompt_cache_hit_tokens.
    cached = _int((usage.get("prompt_tokens_details") or {}).get("cached_tokens")) or _int(usage.get("prompt_cache_hit_tokens"))
    return {"input": max(_int(usage.get("prompt_tokens")) - cached, 0), "output": _int(usage.get("completion_tokens")), "cache_read": cached, "cache_creation": 0}


def ler(text: str, content_type: str = "") -> list[tuple[str, dict[str, int]]]:
    """[(modelo, uso)] de uma resposta: uma entrada por chamada (o streaming soma os eventos da mesma mensagem)."""
    if "event-stream" in content_type or text.lstrip().startswith(("event:", "data:")):
        model, u = "", {"input": 0, "output": 0, "cache_read": 0, "cache_creation": 0}
        seen = False
        for line in text.splitlines():
            if not line.startswith("data:"):
                continue
            try:
                ev = json.loads(line[5:].strip())
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            msg = ev.get("message") if ev.get("type") == "message_start" and isinstance(ev.get("message"), dict) else ev
            model = str(msg.get("model") or model)
            if isinstance(msg.get("usage"), dict):
                seen = True
                for k, v in _de(msg["usage"]).items():
                    # Os eventos trazem o total até ali: fica o maior de cada campo.
                    u[k] = max(u[k], v)
        return [(model or "?", u)] if seen else []
    try:
        data = json.loads(text)
    except ValueError:
        return []
    if not isinstance(data, dict) or not isinstance(data.get("usage"), dict):
        return []
    return [(str(data.get("model") or "?"), _de(data["usage"]))]
