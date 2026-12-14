"""O que o agente fez em cada execução, para o painel e o Langfuse (orchestrator/app/observability.py).

Cada CLI roda com a saída em JSON, uma linha por evento: o Claude Code com --output-format stream-json, o Codex com
exec --json, o Gemini com --output-format stream-json e o OpenCode com run --format json. Um leitor por CLI (ClaudeStream,
CodexStream, GeminiStream, OpenCodeStream) lê as linhas enquanto chegam, devolve o que vai para o log do passo (texto e
ferramentas, não o JSON) e guarda os eventos com a hora em que chegaram. O resumo (summary) tem o mesmo formato nas
quatro: modelo, turnos, tokens e custo por modelo e os eventos.

Tokens seguem a convenção do Claude Code: "input" não conta o cache (vem em cache_read e cache_creation) e "output"
conta o raciocínio. Só o Claude Code e o OpenCode informam o custo; o do Codex e o do Gemini o orquestrador estima pela
tabela de preços (orchestrator/app/observability.py).

O registro vai ao orquestrador pelo canal do worker (POST /tasks/<id>/agent-runs); falhar aqui nunca derruba o passo.
"""

from __future__ import annotations

import json
import re
import threading
import time
from typing import Any, Callable

# Limites do que vai ao orquestrador: um texto longo (um arquivo lido, a saída dos testes) fica com o começo e o fim.
TEXT_MAX = 4000
EVENTS_MAX = 2000
PROMPT_MAX = 100_000

_current = threading.local()


def use_observer(fn: Callable[[dict], None] | None) -> None:
    """Liga o envio dos registros ao passo que roda nesta thread (cada faixa do worker é uma thread)."""
    _current.fn = fn


def report(run: dict) -> None:
    _send(getattr(_current, "fn", None), run)


def bound() -> Callable[[dict], None]:
    """O report do passo desta thread, para chamar de outra: o leitor do sandbox (sandbox.run_step) roda numa thread
    própria, onde o observador desta não existe, e sem isso nenhuma execução no sandbox chegava ao orquestrador."""
    fn = getattr(_current, "fn", None)
    return lambda run: _send(fn, run)


def _send(fn: Callable[[dict], None] | None, run: dict) -> None:
    if fn is None:
        return
    try:
        fn(run)
    except Exception as e:  # orquestrador antigo (404) ou fora do ar: o passo segue
        print(f"[worker] registro da execução do agente não foi enviado: {e}", flush=True)


# O token de job do portão (gateway.issue: "vvb-" + 32 caracteres) que o agente cole num comando ou numa URL não fica no
# banco em texto claro (DW3, 07 e 08/11: os jobs 470 e 471 chamaram /oraculo/<token> à mão, e ele foi para job_events e
# agent_runs). O token morre com o sandbox, mas o registro fica.
TOKEN_JOB = re.compile(r"\bvvb-[A-Za-z0-9_-]{32}(?![A-Za-z0-9_-])")


def sem_token(s: str) -> str:
    return TOKEN_JOB.sub("vvb-***", s) if "vvb-" in s else s


def clip(value: Any, limit: int = TEXT_MAX) -> str:
    s = sem_token(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))
    if len(s) <= limit:
        return s
    half = limit // 2
    return f"{s[:half]}\n… ({len(s) - limit} caracteres omitidos) …\n{s[-half:]}"


def _tool_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(c.get("text", "") if isinstance(c, dict) and c.get("type") == "text" else f"[{c.get('type', '?')}]" if isinstance(c, dict) else str(c)
                         for c in content)
    return json.dumps(content, ensure_ascii=False)


def _tool_hint(name: str, args: Any) -> str:
    """Uma linha para o log: o comando do Bash, o arquivo lido ou editado, o padrão da busca."""
    if not isinstance(args, dict):
        return ""
    for key in ("command", "file_path", "path", "pattern", "url", "query", "description", "prompt"):
        v = args.get(key)
        if isinstance(v, str) and v.strip():
            v = " ".join(v.split())
            return v if len(v) <= 160 else v[:157] + "…"
    return ""


class Stream:
    """O que os leitores das CLIs têm em comum: os eventos guardados e as linhas que não são JSON."""

    def __init__(self) -> None:
        self.events: list[dict] = []
        self.model: str | None = None
        self.session: str | None = None
        self.raw: list[str] = []  # linhas que não são JSON (aviso da CLI, erro antes de começar)
        self.tool_calls = 0  # o teto de turnos das CLIs sem --max-turns conta as ferramentas (agents.limit_guard)
        # As ferramentas que a execução carregou (o init do Claude Code diz) e as que chamou, para o uso por ferramenta
        # (ferramentas.py e GET /api/repos/<repo>/ferramentas no orquestrador).
        self.loaded: list[str] | None = None
        self.used: dict[str, int] = {}
        # O contexto da sessão: os tokens de entrada (com o cache) do último pedido ao modelo, onde a CLI diz por pedido
        # (Claude Code, OpenCode). O orquestrador decide por ele se o Fixer continua a sessão (mecanismo compactar).
        self.contexto: int | None = None

    def _contexto(self, usage: dict, *chaves: str) -> None:
        total = sum(_n(usage.get(k)) for k in chaves)
        if total:
            self.contexto = total

    def _add(self, event: dict) -> None:
        if event.get("kind") == "tool_use":
            self.tool_calls += 1
            name = str(event.get("name") or "?")
            self.used[name] = self.used.get(name, 0) + 1
        if len(self.events) < EVENTS_MAX:
            self.events.append({"t": time.time(), **event})

    def tools(self) -> dict:
        return {"loaded": self.loaded, "used": dict(sorted(self.used.items(), key=lambda kv: -kv[1]))}

    def _json(self, line: str) -> dict | list[str]:
        """O evento da linha, ou o que vai para o log quando a linha não é um evento."""
        line = line.rstrip("\n")
        if not line.strip():
            return []
        try:
            msg = json.loads(line)
        except ValueError:
            self.raw.append(line)
            del self.raw[:-200]
            return [line]
        return msg if isinstance(msg, dict) else [line]


class ClaudeStream(Stream):
    """Lê o stream-json do Claude Code."""

    def __init__(self) -> None:
        super().__init__()
        self.result: dict | None = None
        # O uso de cada mensagem do modelo, pelo id (o stream repete a mensagem a cada bloco): sem o evento "result" (a
        # execução cancelada, morta no meio), a soma delas é o que fica registrado, e o orquestrador estima o custo.
        self.por_mensagem: dict[str, tuple[str, dict]] = {}

    def feed(self, line: str) -> list[str]:
        msg = self._json(line)
        if isinstance(msg, list):
            return msg
        kind = msg.get("type")
        parent = msg.get("parent_tool_use_id")
        shown: list[str] = []
        if kind == "system" and msg.get("subtype") == "init":
            self.model = msg.get("model") or self.model
            self.session = msg.get("session_id") or self.session
            if isinstance(msg.get("tools"), list):
                self.loaded = [str(t) for t in msg["tools"]]
            shown.append(f"sessão {self.session} com {self.model}")
        elif kind == "assistant":
            m = msg.get("message") or {}
            usage = m.get("usage") or {}
            if m.get("id") and usage:
                self.por_mensagem[str(m["id"])] = (str(m.get("model") or self.model or "?"), usage)
            if parent is None:
                self._contexto(usage, "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
            for block in m.get("content") or []:
                t = block.get("type")
                if t == "text" and block.get("text", "").strip():
                    self._add({"kind": "text", "text": clip(block["text"]), "model": m.get("model"), "message": m.get("id"), "usage": usage, "parent": parent})
                    if parent is None:
                        shown.extend(block["text"].strip().splitlines())
                elif t == "thinking" and block.get("thinking", "").strip():
                    self._add({"kind": "thinking", "text": clip(block["thinking"]), "message": m.get("id"), "parent": parent})
                elif t == "tool_use":
                    self._add({"kind": "tool_use", "id": block.get("id"), "name": block.get("name"), "input": clip(block.get("input")),
                               "message": m.get("id"), "model": m.get("model"), "usage": usage, "parent": parent})
                    shown.append(f"{'  ' if parent else ''}→ {block.get('name')} {_tool_hint(block.get('name', ''), block.get('input'))}".rstrip())
        elif kind == "user":
            for block in (msg.get("message") or {}).get("content") or []:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    text = _tool_text(block.get("content"))
                    self._add({"kind": "tool_result", "id": block.get("tool_use_id"), "output": clip(text), "error": bool(block.get("is_error")), "parent": parent})
                    if block.get("is_error"):
                        first = " ".join(text.split())[:200]
                        shown.append(f"{'  ' if parent else ''}← erro: {first}")
        elif kind == "result":
            self.result = msg
            self.session = msg.get("session_id") or self.session
            usage = msg.get("usage") or {}
            cost = msg.get("total_cost_usd")
            shown.append(f"fim ({msg.get('subtype')}): {msg.get('num_turns')} turnos, {usage.get('input_tokens', 0)} tokens de entrada "
                         f"(+{usage.get('cache_read_input_tokens', 0)} do cache), {usage.get('output_tokens', 0)} de saída"
                         + (f", US$ {cost:.4f}" if isinstance(cost, (int, float)) else ""))
        return shown

    def text(self) -> str:
        """A resposta final do agente (o que o --output-format text imprimia)."""
        if self.result is not None:
            r = self.result.get("result")
            if isinstance(r, str) and r:
                return r
            errors = self.result.get("errors")
            if errors:
                return "\n".join(str(e) for e in errors)
            return f"(o agente terminou com {self.result.get('subtype')})"
        return "\n".join(self.raw[-400:])

    def parcial(self) -> tuple[dict, dict]:
        """O uso somado das mensagens (total e por modelo), no formato do "result" do Claude Code."""
        total: dict[str, int] = {}
        modelos: dict[str, dict[str, int]] = {}
        pares = (("input_tokens", "inputTokens"), ("output_tokens", "outputTokens"),
                 ("cache_read_input_tokens", "cacheReadInputTokens"), ("cache_creation_input_tokens", "cacheCreationInputTokens"))
        for modelo, u in self.por_mensagem.values():
            m = modelos.setdefault(modelo, {})
            for k, km in pares:
                total[k] = total.get(k, 0) + _n(u.get(k))
                m[km] = m.get(km, 0) + _n(u.get(k))
        return total, modelos

    def summary(self) -> dict:
        r = self.result or {}
        usage = r.get("usage") or {}
        model_usage = r.get("modelUsage") or {}
        if self.result is None and self.por_mensagem:
            usage, model_usage = self.parcial()
        return {
            "model": self.model or (next(iter(model_usage)) if model_usage else None),
            "session": self.session, "contexto": self.contexto,
            "outcome": r.get("subtype"),
            "turns": r.get("num_turns"),
            "duration_api_ms": r.get("duration_api_ms"),
            "cost_usd": r.get("total_cost_usd"),
            "usage": {"input": usage.get("input_tokens"), "output": usage.get("output_tokens"),
                      "cache_read": usage.get("cache_read_input_tokens"), "cache_creation": usage.get("cache_creation_input_tokens")},
            "models": {name: {"input": u.get("inputTokens"), "output": u.get("outputTokens"), "cache_read": u.get("cacheReadInputTokens"),
                              "cache_creation": u.get("cacheCreationInputTokens"), "cost_usd": u.get("costUSD")}
                       for name, u in model_usage.items() if isinstance(u, dict)},
            "tools": self.tools(),
            "events": self.events,
        }


TOKENS = ("input", "output", "cache_read", "cache_creation")


def _n(v: Any) -> int:
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


def _lines(text: str) -> list[str]:
    return [line for line in text.strip().splitlines()]


class CliStream(Stream):
    """Base do Codex, do Gemini e do OpenCode: somam os tokens dos turnos e fecham o log com uma linha de fim."""

    def __init__(self, model: str | None = None) -> None:
        super().__init__()
        self.model = model
        self.turns = 0
        self.tokens = dict.fromkeys(TOKENS, 0)
        self.has_usage = False
        self.cost: float | None = None
        self.models: dict[str, dict] | None = None  # por modelo, quando a CLI informa (Gemini); senão, tudo no modelo do passo
        self.outcome: str | None = None
        self.messages: list[str] = []
        self.errors: list[str] = []

    def _usage(self, **values: Any) -> None:
        for k, v in values.items():
            self.tokens[k] += _n(v)
        self.has_usage = True

    def _text(self, text: str, parent: str | None = None) -> list[str]:
        if not text.strip():
            return []
        self._add({"kind": "text", "text": clip(text), "model": self.model, "parent": parent})
        self.messages.append(text)
        return _lines(text)

    def _tool(self, tool_id: str, name: str, args: Any, output: Any, error: bool, start: float | None = None, end: float | None = None) -> None:
        self._add({"kind": "tool_use", "id": tool_id, "name": name, "input": clip(args), "model": self.model, "parent": None,
                   **({"t": start} if start else {})})
        self._add({"kind": "tool_result", "id": tool_id, "output": clip(_tool_text(output) if output is not None else ""), "error": error, "parent": None,
                   **({"t": end} if end else {})})

    def end_line(self) -> str:
        t = self.tokens
        line = f"fim ({self.outcome or '?'})" + (f": {self.turns} turno(s)" if self.turns else ":")
        if self.has_usage:
            line += f"{',' if self.turns else ''} {t['input']} tokens de entrada (+{t['cache_read']} do cache), {t['output']} de saída"
        if isinstance(self.cost, (int, float)):
            line += f", US$ {self.cost:.4f}"
        return line

    def text(self) -> str:
        for m in reversed(self.messages):
            if m.strip():
                return m.strip()
        if self.errors:
            return "\n".join(self.errors)
        return "\n".join(self.raw[-400:])

    def summary(self) -> dict:
        usage = dict(self.tokens) if self.has_usage else dict.fromkeys(TOKENS)
        models = self.models if self.models is not None else ({self.model: {**usage, "cost_usd": self.cost}} if self.model and self.has_usage else {})
        return {"model": self.model or (next(iter(models)) if models else None), "session": self.session, "contexto": self.contexto, "outcome": self.outcome,
                "turns": self.turns or None, "duration_api_ms": None, "cost_usd": self.cost, "usage": usage, "models": models,
                "tools": self.tools(), "events": self.events}


class CodexStream(CliStream):
    """Lê o exec --json do Codex: thread.started, item.started/item.completed (mensagem, raciocínio, comando, edição,
    MCP, busca), turn.completed com os tokens do turno, turn.failed e error. O Codex não diz o modelo nem o custo:
    o modelo vem do passo ou do ~/.codex/config.toml, e o custo o orquestrador estima."""

    def __init__(self, model: str | None = None) -> None:
        super().__init__(model)
        self.started: dict[str, float] = {}

    def feed(self, line: str) -> list[str]:
        msg = self._json(line)
        if isinstance(msg, list):
            return msg
        kind = msg.get("type")
        item = msg.get("item") if isinstance(msg.get("item"), dict) else {}
        if kind == "thread.started":
            self.session = msg.get("thread_id") or self.session
            return [f"sessão {self.session}" + (f" com {self.model}" if self.model else "")]
        if kind == "item.started":
            if item.get("id"):
                self.started[item["id"]] = time.time()
            return self._announce(item)
        if kind == "item.completed":
            return self._completed(item)
        if kind == "turn.completed":
            self.turns += 1
            u = msg.get("usage") or {}
            cached = _n(u.get("cached_input_tokens"))
            # O input_tokens do Codex já conta o cache lido; o output_tokens já conta o raciocínio.
            self._usage(input=max(0, _n(u.get("input_tokens")) - cached), output=u.get("output_tokens"), cache_read=cached,
                        cache_creation=u.get("cache_write_input_tokens"))
            self.outcome = self.outcome or "success"
            return []
        if kind in ("turn.failed", "error"):
            text = str((msg.get("error") or {}).get("message") if kind == "turn.failed" else msg.get("message") or "erro")
            self.errors.append(text)
            if kind == "turn.failed":
                self.outcome = "error"
            return [f"← erro: {' '.join(text.split())[:200]}"]
        return []

    def _announce(self, item: dict) -> list[str]:
        t = item.get("type")
        if t == "command_execution":
            return [f"→ shell {_tool_hint('shell', {'command': item.get('command')})}".rstrip()]
        if t == "mcp_tool_call":
            return [f"→ {item.get('server')}.{item.get('tool')} {_tool_hint('', item.get('arguments'))}".rstrip()]
        if t == "web_search":
            return [f"→ web_search {item.get('query') or ''}".rstrip()]
        return []

    def _completed(self, item: dict) -> list[str]:
        t, iid = item.get("type"), str(item.get("id") or "")
        start = self.started.pop(iid, None)
        shown = [] if start else self._announce(item)
        if t == "agent_message":
            return self._text(str(item.get("text") or ""))
        if t == "reasoning":
            if str(item.get("text") or "").strip():
                self._add({"kind": "thinking", "text": clip(item["text"]), "parent": None})
            return []
        if t == "command_execution":
            failed = item.get("status") == "failed" or _n(item.get("exit_code")) != 0
            output = str(item.get("aggregated_output") or "")
            self._tool(iid, "shell", {"command": item.get("command")}, output, failed, start)
            if failed:
                shown.append(f"← erro (saiu com {item.get('exit_code')}): {' '.join(output.split())[:200]}")
            return shown
        if t == "file_change":
            changes = item.get("changes") or []
            failed = item.get("status") == "failed"
            self._tool(iid, "edit", changes, item.get("status") or "", failed, start)
            paths = ", ".join(f"{c.get('kind')} {c.get('path')}" for c in changes if isinstance(c, dict))
            return [f"→ edit {paths}".rstrip()] + (["← erro: a edição falhou"] if failed else [])
        if t == "mcp_tool_call":
            error = (item.get("error") or {}).get("message") if isinstance(item.get("error"), dict) else None
            result = item.get("result") or {}
            output = error or (result.get("content") if isinstance(result, dict) else result)
            self._tool(iid, f"mcp__{item.get('server')}__{item.get('tool')}", item.get("arguments"), output, bool(error) or item.get("status") == "failed", start)
            return shown + ([f"← erro: {' '.join(str(error).split())[:200]}"] if error else [])
        if t == "web_search":
            self._tool(iid, "web_search", {"query": item.get("query")}, "", False, start)
            return shown
        if t == "error":
            text = str(item.get("message") or "")
            self._add({"kind": "text", "text": clip(text), "parent": None})
            return [f"aviso: {text}"] if text else []
        return shown


class GeminiStream(CliStream):
    """Lê o --output-format stream-json do Gemini: init (sessão e modelo), message (o texto em pedaços), tool_use,
    tool_result, error e result com os tokens por modelo. O Gemini não diz o custo: o orquestrador estima."""

    def __init__(self, model: str | None = None) -> None:
        super().__init__(model)
        self.segment = ""  # o texto desde a última ferramenta (a resposta final é o último)
        self.pending = ""  # o pedaço de linha que ainda não foi para o log

    def _flush(self) -> list[str]:
        shown = [self.pending] if self.pending.strip() else []
        self.pending = ""
        if self.segment.strip():
            self._add({"kind": "text", "text": clip(self.segment), "model": self.model, "parent": None})
            self.messages.append(self.segment)
        self.segment = ""
        return shown

    def text(self) -> str:
        self._flush()  # sem o result (a CLI caiu no meio), o último texto ainda está no pedaço aberto
        return super().text()

    def feed(self, line: str) -> list[str]:
        msg = self._json(line)
        if isinstance(msg, list):
            return msg
        kind = msg.get("type")
        if kind == "init":
            self.session = msg.get("session_id") or self.session
            self.model = msg.get("model") or self.model
            return [f"sessão {self.session} com {self.model}"]
        if kind == "message":
            if msg.get("role") != "assistant":
                return []
            chunk = str(msg.get("content") or "")
            self.segment += chunk
            self.pending += chunk
            *done, self.pending = self.pending.split("\n")
            return [d for d in done if d.strip()]
        if kind == "tool_use":
            shown = self._flush()
            self._add({"kind": "tool_use", "id": msg.get("tool_id"), "name": msg.get("tool_name"), "input": clip(msg.get("parameters")),
                       "model": self.model, "parent": None})
            return shown + [f"→ {msg.get('tool_name')} {_tool_hint(str(msg.get('tool_name')), msg.get('parameters'))}".rstrip()]
        if kind == "tool_result":
            failed = msg.get("status") == "error"
            error = (msg.get("error") or {}).get("message") if isinstance(msg.get("error"), dict) else None
            self._add({"kind": "tool_result", "id": msg.get("tool_id"), "output": clip(error or msg.get("output") or ""), "error": failed, "parent": None})
            return [f"← erro: {' '.join(str(error or msg.get('output') or '').split())[:200]}"] if failed else []
        if kind == "error":
            text = str(msg.get("message") or "erro")
            self.errors.append(text)
            return [f"{msg.get('severity') or 'erro'}: {text}"]
        if kind == "result":
            shown = self._flush()
            self.outcome = msg.get("status") or self.outcome
            if isinstance(msg.get("error"), dict) and msg["error"].get("message"):
                self.errors.append(str(msg["error"]["message"]))
            self._stats(msg.get("stats") or {})
            return shown
        return []

    def _stats(self, stats: dict) -> None:
        def tokens(s: dict) -> dict:
            prompt, cached = _n(s.get("input_tokens")), _n(s.get("cached"))
            # input_tokens é o prompt inteiro (com o cache); output_tokens não conta o raciocínio, que entra no total.
            return {"input": _n(s["input"]) if isinstance(s.get("input"), (int, float)) else max(0, prompt - cached),
                    "output": max(_n(s.get("output_tokens")), _n(s.get("total_tokens")) - prompt), "cache_read": cached, "cache_creation": 0}
        per_model = {name: tokens(s) for name, s in (stats.get("models") or {}).items() if isinstance(s, dict)}
        if per_model:
            self.models = {name: {**t, "cost_usd": None} for name, t in per_model.items()}
            for t in per_model.values():
                self._usage(**t)
        elif any(k in stats for k in ("input_tokens", "output_tokens", "total_tokens")):
            self._usage(**tokens(stats))


class OpenCodeStream(CliStream):
    """Lê o run --format json do OpenCode: text, reasoning, tool_use (já com a saída), step_start, step_finish com os
    tokens e o custo do passo do modelo, e error. Só a sessão principal: as subtarefas (ferramenta task) ficam de fora."""

    def feed(self, line: str) -> list[str]:
        msg = self._json(line)
        if isinstance(msg, list):
            return msg
        kind = msg.get("type")
        part = msg.get("part") if isinstance(msg.get("part"), dict) else {}
        shown: list[str] = []
        if self.session is None and msg.get("sessionID"):
            self.session = msg["sessionID"]
            shown.append(f"sessão {self.session}" + (f" com {self.model}" if self.model else ""))
        return shown + self._event(kind, part, msg)

    def _event(self, kind: Any, part: dict, msg: dict) -> list[str]:
        if kind == "text":
            return self._text(str(part.get("text") or ""))
        if kind == "reasoning":
            if str(part.get("text") or "").strip():
                self._add({"kind": "thinking", "text": clip(part["text"]), "parent": None})
            return []
        if kind == "tool_use":
            state = part.get("state") or {}
            failed = state.get("status") == "error"
            times = state.get("time") or {}
            ms = lambda v: v / 1000 if isinstance(v, (int, float)) and v > 1e11 else None  # noqa: E731
            name = str(part.get("tool") or "ferramenta")
            self._tool(str(part.get("callID") or part.get("id") or ""), name, state.get("input"), state.get("error") if failed else state.get("output"), failed,
                       ms(times.get("start")), ms(times.get("end")))
            shown = [f"→ {name} {_tool_hint(name, state.get('input'))}".rstrip()]
            return shown + ([f"← erro: {' '.join(str(state.get('error') or '').split())[:200]}"] if failed else [])
        if kind == "step_finish":
            self.turns += 1
            t = part.get("tokens") or {}
            cache = t.get("cache") or {}
            self._contexto({"i": t.get("input"), "r": cache.get("read"), "w": cache.get("write")}, "i", "r", "w")
            # input já vem sem o cache; output vem sem o raciocínio, que é cobrado como saída.
            self._usage(input=t.get("input"), output=_n(t.get("output")) + _n(t.get("reasoning")), cache_read=cache.get("read"), cache_creation=cache.get("write"))
            if isinstance(part.get("cost"), (int, float)):
                self.cost = (self.cost or 0) + part["cost"]
            self.outcome = "success" if self.outcome != "error" else self.outcome
            return []
        if kind == "error":
            err = msg.get("error") or {}
            data = err.get("data") if isinstance(err, dict) else None
            text = str((data or {}).get("message") or (err.get("name") if isinstance(err, dict) else err) or "erro")
            self.errors.append(text)
            self.outcome = "error"
            return [f"← erro: {' '.join(text.split())[:200]}"]
        return []


def stream_for(agent_id: str, model: str | None = None) -> ClaudeStream | CliStream | None:
    """O leitor da saída pelo adaptador da CLI (clis.py); sem manifesto, pelo id (o adaptador de mesmo nome)."""
    from . import clis
    adaptador = clis.adaptador(agent_id) or ("acp" if agent_id.startswith("acp-") else agent_id)
    if adaptador == "claude-code":
        return ClaudeStream()
    if adaptador == "acp":
        from .acp import AcpStream
        return AcpStream(model)
    cls = {"codex": CodexStream, "gemini": GeminiStream, "opencode": OpenCodeStream}.get(adaptador)
    return cls(model) if cls else None
