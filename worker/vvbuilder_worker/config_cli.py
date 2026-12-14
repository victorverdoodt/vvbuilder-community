"""A configuração da pessoa para as CLIs do agente: a da conta e a de uma pasta própria (WORKER_CONFIG_CLI).

O worker não limita o que a pessoa configura na CLI: as skills, os MCPs, os ganchos, os plugins e as configurações dela
vão junto em todo passo. O que fica de fora é só a configuração do repositório do cliente (adaptadores.py). A pessoa
tem dois lugares:

- a configuração da conta da CLI: no modo login, a pasta dela (~/.claude, ~/.codex, ~/.gemini, ou a pasta da conta em
  WORKER_LOGIN_CONTAS), montada no sandbox (login_cli.py);
- uma pasta própria, que vale também com chave de API: WORKER_CONFIG_CLI=<pasta> na máquina do worker, com uma
  subpasta por CLI, montada só para leitura no sandbox em SANDBOX (VVBUILDER_CONFIG_CLI lá dentro):

    <pasta>/claude-code/   um plugin do Claude Code (--plugin-dir): skills/, agents/, commands/, hooks/hooks.json,
                           .mcp.json e, se quiser, .claude-plugin/plugin.json
    <pasta>/codex/         config.toml (mcp_servers, modelo, o que quiser), por cima do config.toml da conta
    <pasta>/gemini/        settings.json: os mcpServers dela entram nesta execução
    <pasta>/opencode/      a pasta de configuração do OpenCode (OPENCODE_CONFIG_DIR): opencode.json, plugin/, agent/...
"""

from __future__ import annotations

import json
import os
import re

SANDBOX = "/vvbuilder-config-cli"
_CHAVE_NUA = re.compile(r"^[A-Za-z0-9_-]+$")


def no_host() -> str:
    """A pasta como o Docker do host vê (WORKER_CONFIG_CLI), ou vazio."""
    return (os.environ.get("WORKER_CONFIG_CLI") or "").strip().rstrip("/\\")


def montagens() -> list[str]:
    """A pasta no sandbox, só para leitura: a CLI lê, o agente não muda a configuração da pessoa."""
    return ["--mount", f"type=bind,src={h},dst={SANDBOX},readonly"] if (h := no_host()) else []


def sandbox_env() -> dict[str, str]:
    return {"VVBUILDER_CONFIG_CLI": SANDBOX} if no_host() else {}


def pasta(cli: str) -> str | None:
    """A subpasta da CLI, quando existe: dentro do sandbox a montada, fora dele (modo processo) a do host."""
    base = os.environ.get("VVBUILDER_CONFIG_CLI") or no_host()
    return p if base and os.path.isdir(p := os.path.join(base, cli)) else None


def arquivo(cli: str, nome: str) -> str | None:
    return a if (p := pasta(cli)) and os.path.isfile(a := os.path.join(p, nome)) else None


def json_de(caminho: str | None) -> dict:
    try:
        with open(caminho or "", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


# --- Codex: o config.toml vira -c, sem a lista de pastas confiáveis ------------------------------------------------


def _toml(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_toml(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ", ".join(f"{_chave(k)} = {_toml(x)}" for k, x in v.items()) + "}"
    return json.dumps(str(v), ensure_ascii=False)  # string (e data, como texto): a string básica do TOML aceita o JSON


def _chave(k: str) -> str:
    return k if _CHAVE_NUA.match(k) else json.dumps(k, ensure_ascii=False)


def codex_overrides(caminho: str | None) -> list[str]:
    """O config.toml como `-c chave=valor`, folha por folha, para valer com --ignore-user-config. A tabela "projects"
    fica de fora: é ela que confia uma pasta, e o repositório do cliente não pode ser confiado (adaptadores.py)."""
    try:
        import tomllib

        with open(caminho or "", "rb") as f:
            dados = tomllib.load(f)
    except (OSError, ValueError, ImportError):
        return []
    out: list[str] = []

    def folhas(d: dict, prefixo: str) -> None:
        for k, v in d.items():
            if not prefixo and k == "projects":
                continue
            chave = f"{prefixo}{_chave(k)}"
            if isinstance(v, dict) and v:
                folhas(v, chave + ".")
            else:
                out.extend(["-c", f"{chave}={_toml(v)}"])

    folhas(dados, "")
    return out
