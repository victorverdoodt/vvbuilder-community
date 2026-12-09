"""As CLIs que falam ACP (Agent Client Protocol), por um adaptador só (a ideia do provider-acp do t3code, MIT).

Claude Code, Codex, Gemini e OpenCode têm adaptador próprio em agents.py. Outra CLI que fala ACP (Qwen Code, Goose,
Kimi CLI, ou um adaptador ACP de uma CLI conhecida) entra sem código novo: uma linha em $WORKER_DATA/acp.json.

    {"qwen": {"rotulo": "Qwen Code", "comando": ["qwen", "--experimental-acp"], "chaves": ["DASHSCOPE_API_KEY"],
              "login": [".qwen/oauth_creds.json"], "modelo": ["--model", "{model}"]}}

Cada entrada vira o agente "acp-<nome>" na lista do worker (agents.AGENTS), com instalada, configurada e versão como as
outras. "modelo" são os argumentos que levam o modelo do passo ({model}); sem eles, o cliente pede session/set_model
quando a CLI lista o modelo. O passo roda acp_cliente.py ao lado da CLI (python3 -c, sem o código do worker, para valer
também no contêiner do agente), e AcpStream lê os eventos que ele escreve: texto, ferramentas, uso e o fim do turno.

A chave do provedor só passa pelo portão (gateway.py) quando é uma das que o worker já conhece (agent_keys.py).
"""

from __future__ import annotations

import json
import os
import shutil
from typing import Any

from . import login_cli, observe

# O GitHub Copilot CLI fala ACP (copilot --acp): entra sem o acp.json quando está instalado ou no login da CLI.
COPILOT = {"rotulo": "GitHub Copilot CLI", "comando": ["copilot", "--acp", "--stdio"], "chaves": ["COPILOT_GITHUB_TOKEN", "GH_TOKEN"],
           "login": [".copilot"], "modelo": ["--model", "{model}"]}

PREFIXO = "acp-"
CLIENTE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "acp_cliente.py")


def arquivo() -> str:
    return os.path.join(os.environ.get("WORKER_DATA", "/data"), "acp.json")


def configuracao() -> dict[str, dict]:
    """As CLIs ACP desta máquina; arquivo ausente ou inválido, nenhuma além do Copilot CLI (o worker segue com as quatro de sempre)."""
    try:
        with open(arquivo(), encoding="utf-8") as f:
            dados = json.load(f)
    except (OSError, ValueError):
        dados = {}
    if isinstance(dados, dict) and "copilot" not in dados and (shutil.which("copilot") or login_cli.ligado(PREFIXO + "copilot")):
        dados = {**dados, "copilot": COPILOT}
    return {str(n): c for n, c in (dados.items() if isinstance(dados, dict) else [])
            if isinstance(c, dict) and isinstance(c.get("comando"), list) and c["comando"] and all(isinstance(x, str) for x in c["comando"])}


def agentes(classe: Any) -> dict:
    """agents.Agent de cada CLI ACP configurada, pelo id acp-<nome>."""
    return {PREFIXO + n: classe(PREFIXO + n, str(c.get("rotulo") or n), c["comando"][0], tuple(c.get("chaves") or ()), tuple(c.get("login") or ()))
            for n, c in configuracao().items()}


def comando(agent_id: str, prompt: str, repo_dir: str, model: str | None, resume: str | None, servers: dict[str, dict]) -> list[str]:
    """python3 -c <acp_cliente.py> <configuração> <prompt>: o cliente sobe a CLI e conversa com ela."""
    c = configuracao().get(agent_id[len(PREFIXO):])
    if c is None:
        raise ValueError(f"Agente ACP sem configuração em {arquivo()}: {agent_id}")
    extra = [a.replace("{model}", model) for a in c.get("modelo") or []] if model else []
    cfg = {"comando": [*c["comando"], *extra], "cwd": os.path.abspath(repo_dir), "modelo": None if extra else model, "retomar": resume,
           "mcp": {n: {k: s.get(k) for k in ("command", "args", "env")} for n, s in servers.items()}}
    with open(CLIENTE, encoding="utf-8") as f:
        return ["python3", "-c", f.read(), json.dumps(cfg), prompt]


class AcpStream(observe.CliStream):
    """Lê os eventos do acp_cliente: o texto vem em pedaços e fecha numa mensagem quando chega uma ferramenta ou o fim."""

    def __init__(self, model: str | None = None) -> None:
        super().__init__(model)
        self.pedaco: list[str] = []
        self.abertas: dict[str, dict] = {}

    def _fechar_texto(self) -> list[str]:
        texto, self.pedaco = "".join(self.pedaco), []
        return self._text(texto)

    def feed(self, line: str) -> list[str]:
        msg = self._json(line)
        if isinstance(msg, list):
            return msg
        tipo = msg.get("acp")
        if tipo == "texto":
            self.pedaco.append(str(msg.get("texto") or ""))
            return []
        if tipo == "pensamento":
            if str(msg.get("texto") or "").strip():
                self._add({"kind": "thinking", "text": observe.clip(msg["texto"]), "parent": None})
            return []
        mostrar = self._fechar_texto() if tipo != "ferramenta_meio" else []
        if tipo == "sessao":
            self.session = msg.get("id")
            return mostrar + [f"sessão {self.session}" + (f" ({msg['agente']})" if msg.get("agente") else "") + (f" com {self.model}" if self.model else "")]
        if tipo == "ferramenta":
            self.abertas[str(msg.get("id"))] = msg
            return mostrar + [f"→ {msg.get('nome')}"]
        if tipo == "ferramenta_fim":
            inicio = self.abertas.pop(str(msg.get("id")), {})
            falhou = msg.get("status") == "failed"
            nome = str(msg.get("nome") or inicio.get("nome") or "ferramenta")
            self._tool(str(msg.get("id") or ""), nome, inicio.get("entrada"), msg.get("saida"), falhou)
            return mostrar + ([f"← erro em {nome}: {' '.join(str(msg.get('saida') or '').split())[:200]}"] if falhou else [])
        if tipo == "uso":
            self._uso(msg.get("uso") or {})
            return mostrar
        if tipo == "fim":
            for i, aberta in self.abertas.items():
                self._tool(i, str(aberta.get("nome") or "ferramenta"), aberta.get("entrada"), None, False)
            self.abertas = {}
            if isinstance(msg.get("uso"), dict):
                self._uso(msg["uso"])
            motivo = msg.get("motivo")
            self.outcome = "success" if motivo == "end_turn" else str(motivo or "?")
            return mostrar
        if tipo == "erro":
            self.errors.append(str(msg.get("texto") or "erro"))
            self.outcome = "error"
            return mostrar + [f"← erro: {' '.join(str(msg.get('texto') or '').split())[:200]}"]
        if tipo == "log":
            self.raw.append(str(msg.get("texto") or ""))
            return mostrar + [str(msg.get("texto") or "")]
        return mostrar

    def _uso(self, u: dict) -> None:
        """Os nomes do ACP (inputTokens, outputTokens, cachedReadTokens, ...), quando a CLI informa."""
        if any(k in u for k in ("inputTokens", "outputTokens")):
            self._usage(input=u.get("inputTokens"), output=observe._n(u.get("outputTokens")) + observe._n(u.get("thoughtTokens")),
                        cache_read=u.get("cachedReadTokens"), cache_creation=u.get("cachedWriteTokens"))
        custo = u.get("cost")
        if isinstance(custo, dict) and isinstance(custo.get("amount"), (int, float)) and custo.get("currency", "USD") == "USD":
            self.cost = float(custo["amount"])

    def text(self) -> str:
        if self.pedaco:
            self._fechar_texto()
        return super().text()
