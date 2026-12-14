"""Os adaptadores: como o worker conversa com cada família de CLI (o "adaptador" do manifesto, clis.py).

O motor não conhece CLI nenhuma pelo nome: conhece os protocolos. Uma CLI nova que fala o mesmo protocolo de uma dessas
(um fork do Claude Code, um build próprio do Codex) entra só com o manifesto, com outro "binario"; uma que fala ACP usa o
adaptador acp. Cada adaptador monta a linha de comando, roda a CLI (Contexto.rodar, com o ambiente da conta do passo,
login_cli.env) e devolve (código de saída, texto final, fim da saída).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Callable

from . import acp, agente_parado, esquemas, ferramentas, gateway, login_cli, mcps, permissao
from .util import LimitReached, child_env

HOME = os.path.expanduser("~")
# O Gemini lê o GEMINI.md; os repositórios têm AGENTS.md ou só CLAUDE.md: ele lê os três, nessa ordem.
GEMINI_CONTEXT_FILES = ["AGENTS.md", "CLAUDE.md", "GEMINI.md"]


@dataclass
class Contexto:
    agent_id: str
    binario: str
    prompt: str
    repo_dir: str
    log: Callable[[str], None]
    timeout: float
    model: str | None
    stream: object
    limits: dict
    resume: str | None
    step: str | None
    espiral: Callable[[], str | None] | None
    schema: dict | None
    servers: dict[str, dict]
    rodar: Callable
    guard: Callable[[], str | None]
    ultimo: list
    max_turns: int


def claude_code(c: Contexto) -> tuple[int, str, str]:
    # stream-json: o log mostra o texto e as ferramentas enquanto o agente trabalha, e o fim traz tokens e custo.
    # O teto do passo vai para a própria CLI: ela para no limite de turnos e de custo e diz qual foi (subtype).
    cmd = [c.binario, "-p", c.prompt, "--output-format", "stream-json", "--verbose", "--dangerously-skip-permissions",
           "--max-turns", str(int(c.limits.get("max_turns") or c.max_turns))]
    if isinstance(c.limits.get("budget_usd"), (int, float)):
        cmd += ["--max-budget-usd", f"{max(c.limits['budget_usd'], 0.01):.2f}"]
    if c.model:
        cmd += ["--model", c.model]
    if c.resume:
        cmd += ["--resume", c.resume]
    if permissao.ativa():  # a conversa que aprova cada ferramenta: o gancho pergunta à pessoa antes do que muda algo
        cmd += ["--settings", permissao.claude_settings()]
    if tools := ferramentas.claude_tools(c.step, bool(c.servers)):
        cmd += ["--tools", tools]
    if c.schema:
        # A resposta final vem pela ferramenta StructuredOutput, validada, e o result traz o JSON como texto.
        cmd += ["--json-schema", json.dumps(c.schema)]
    if c.servers:
        path = os.path.join(c.repo_dir, "..", "mcp.claude.json")
        with open(path, "w") as f:
            # timeout_s (mcps.py) é do Codex e do Gemini: o Claude Code espera a ferramenta sem teto curto.
            json.dump({"mcpServers": {n: {k: v for k, v in sv.items() if k != "timeout_s"} for n, sv in c.servers.items()}}, f)
        cmd += ["--mcp-config", os.path.abspath(path)]
    code, tail = c.rodar(cmd, c.repo_dir, c.log, timeout=c.timeout, prefix="[claude] ", on_line=c.stream.feed,
                       stop=lambda: (c.espiral and c.espiral()) or agente_parado.parado(c.ultimo[0]))
    subtype = (c.stream.result or {}).get("subtype")
    if subtype == "error_max_turns":
        raise LimitReached(f"limite: o Claude Code parou no teto de {c.limits.get('max_turns') or c.max_turns} turnos por execução")
    if subtype == "error_max_budget_usd":
        raise LimitReached(f"limite: o Claude Code parou no orçamento que restava (US$ {c.limits.get('budget_usd'):.2f})")
    return code, c.stream.text(), tail


def codex(c: Contexto) -> tuple[int, str, str]:
    if permissao.ativa():
        raise RuntimeError(permissao.RECUSA.format(cli=c.agent_id))
    cmd = [c.binario, "exec", *(["resume"] if c.resume else []), "--json", "--dangerously-bypass-approvals-and-sandbox", "--skip-git-repo-check"]
    if c.model:
        cmd += ["-m", c.model]
    # O Codex lê só o AGENTS.md; o CLAUDE.md vale quando ele falta (repositórios que só têm o CLAUDE.md).
    cmd += ["-c", 'project_doc_fallback_filenames=["CLAUDE.md"]']
    if c.schema:
        cmd += ["--output-schema", esquemas.arquivo(c.schema, c.repo_dir, c.step or "resposta")]
    for name, server in c.servers.items():
        # Arrays JSON de strings também são arrays TOML válidos.
        cmd += ["-c", f"mcp_servers.{name}.command={json.dumps(server['command'])}", "-c", f"mcp_servers.{name}.args={json.dumps(server['args'])}"]
        if server.get("env"):
            table = ", ".join(f"{k} = {json.dumps(v)}" for k, v in server["env"].items())
            cmd += ["-c", f"mcp_servers.{name}.env={{{table}}}"]
        if server.get("timeout_s"):
            cmd += ["-c", f"mcp_servers.{name}.tool_timeout_sec={int(server['timeout_s'])}"]
    # A chave do ambiente dos filhos: dentro do sandbox (ou no modo processo) é o token do job no portão, nunca a real.
    child = child_env()
    env = {"CODEX_API_KEY": child.get("CODEX_API_KEY") or child.get("OPENAI_API_KEY", "")}
    code, tail = c.rodar(cmd + ([c.resume] if c.resume else []) + [c.prompt], c.repo_dir, c.log, env=env, timeout=c.timeout, prefix="[codex] ",
                     on_line=c.stream.feed, stop=c.guard)
    return code, c.stream.text(), tail


def gemini(c: Contexto) -> tuple[int, str, str]:
    if permissao.ativa():
        raise RuntimeError(permissao.RECUSA.format(cli=c.agent_id))
    # Com a conta numa pasta própria (GEMINI_CLI_HOME), a configuração é a de lá.
    settings_dir = os.path.join(login_cli.env(c.agent_id).get("GEMINI_CLI_HOME") or HOME, ".gemini")
    os.makedirs(settings_dir, exist_ok=True)
    settings_path = os.path.join(settings_dir, "settings.json")
    settings = {}
    if os.path.exists(settings_path):
        try:
            settings = json.load(open(settings_path))
        except ValueError:
            settings = {}
    # O Gemini lê o GEMINI.md; os repositórios têm AGENTS.md ou só CLAUDE.md: ele lê os três, nessa ordem.
    settings.setdefault("context", {})["fileName"] = GEMINI_CONTEXT_FILES
    # O arquivo fica entre execuções: sai o que uma anterior pôs e esta não usa (outro modelo, sem o VVPost).
    gemini_servers = settings.setdefault("mcpServers", {})
    for name in {"vvpost", *mcps.nomes()} - set(c.servers):
        gemini_servers.pop(name, None)
    gemini_servers.update({n: {**{k: v for k, v in sv.items() if k != "timeout_s"},
                               **({"timeout": int(sv["timeout_s"]) * 1000} if sv.get("timeout_s") else {})}
                           for n, sv in c.servers.items()})
    with open(settings_path, "w") as f:
        json.dump(settings, f, indent=2)
    cmd = [c.binario, "-p", c.prompt, "--yolo", "--skip-trust", "--output-format", "stream-json", *(["-m", c.model] if c.model else []),
           *(["--resume", c.resume] if c.resume else [])]
    code, tail = c.rodar(cmd, c.repo_dir, c.log, timeout=c.timeout, prefix="[gemini] ", on_line=c.stream.feed, stop=c.guard)
    return code, c.stream.text(), tail


def opencode(c: Contexto) -> tuple[int, str, str]:
    if permissao.ativa():
        raise RuntimeError(permissao.RECUSA.format(cli=c.agent_id))
    # Configuração só desta execução (OPENCODE_CONFIG), fora do repositório: ferramentas liberadas sem perguntar,
    # sem atualização automática nem compartilhamento, e o MCP do VVPost (e os externos) como servidor local.
    config: dict = {"$schema": "https://opencode.ai/config.json", "autoupdate": False, "share": "disabled",
                    "permission": {"edit": "allow", "bash": "allow", "webfetch": "allow"}}
    # No sandbox, cada provedor sai pelo portão (gateway.py); sem isso o OpenCode tenta a API direto e o sandbox recusa.
    if providers := gateway.opencode_providers(os.environ.get("VVBUILDER_GATEWAY_BASE")):
        config["provider"] = providers
    if tools := ferramentas.opencode_tools(c.step):
        config["tools"] = tools
    if c.servers:
        config["mcp"] = {name: {"type": "local", "command": [server["command"], *server["args"]], "environment": server.get("env") or {}, "enabled": True}
                         for name, server in c.servers.items()}
    path = os.path.abspath(os.path.join(c.repo_dir, "..", "opencode.vvbuilder.json"))
    with open(path, "w") as f:
        json.dump(config, f)
    cmd = [c.binario, "run", "--auto", "--format", "json"]
    if c.model:
        cmd += ["--model", c.model]
    if c.resume:
        cmd += ["--session", c.resume]
    code, tail = c.rodar(cmd + [c.prompt], c.repo_dir, c.log, env={"OPENCODE_CONFIG": path}, timeout=c.timeout, prefix="[opencode] ", on_line=c.stream.feed, stop=c.guard)
    return code, c.stream.text(), tail


def acp_(c: Contexto) -> tuple[int, str, str]:
    code, tail = c.rodar(acp.comando(c.agent_id, c.prompt, c.repo_dir, c.model, c.resume, c.servers, aprovar=permissao.ativa()), c.repo_dir, c.log, timeout=c.timeout, prefix=f"[{c.agent_id}] ",
                       on_line=c.stream.feed, stop=c.guard)
    return code, c.stream.text(), tail


ADAPTADORES: dict[str, Callable[[Contexto], tuple[int, str, str]]] = {
    "claude-code": claude_code, "codex": codex, "gemini": gemini, "opencode": opencode, "acp": acp_}
