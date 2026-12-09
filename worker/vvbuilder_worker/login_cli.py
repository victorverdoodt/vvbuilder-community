"""Login da CLI: o agente usa a sessão que a própria CLI guarda (claude /login, codex login, copilot login...), sem chave.

Cada fornecedor deixa a assinatura pessoal valer só na CLI oficial dele, sem modificação, e proíbe que outro programa
pegue, guarde ou repasse o token da sessão (termos do Claude Code, do Gemini CLI e do Codex). Por isso, no modo login:

- o worker não lê o arquivo de login: a pasta dele (a do usuário, em WORKER_LOGIN_HOME) é montada no HOME do sandbox,
  para leitura e escrita, e a CLI renova o token ali mesmo. Uma cópia não serviria: a CLI giraria o token na cópia e
  derrubaria a sessão do usuário;
- o portão (gateway.py) não troca credencial nenhuma desse agente: as variáveis de chave e de endereço do portão saem do
  ambiente da CLI, e o sandbox alcança só os hosts do fornecedor (hosts());
- vale só no worker da própria máquina da pessoa (é a assinatura dela), nunca num worker que atende outras pessoas;
- a assinatura pessoal tem limite de uso: no máximo PARALELO passos desse agente ao mesmo tempo (vaga()).

As duas variáveis são da máquina, como WORKER_LANES: WORKER_LOGIN_CLI e WORKER_LOGIN_HOME.

WORKER_LOGIN_CLI diz quais agentes usam o login ("claude-code,codex,acp-copilot"). OpenCode com o Claude não entra:
a Anthropic proíbe a assinatura em ferramenta de terceiros (o roteador do orquestrador também recusa).
"""

from __future__ import annotations

import contextlib
import os
import threading
from dataclasses import dataclass
from typing import Iterator


@dataclass(frozen=True)
class Login:
    rotulo: str
    pasta: str                   # relativa ao HOME: o que a CLI guarda depois do login
    hosts: tuple[str, ...]       # o que a CLI alcança com o login (API e renovação do token)
    tira: tuple[str, ...]        # o que sai do ambiente da CLI: as chaves (o token do job) e o endereço do portão
    entrar: str                  # o comando que a pessoa roda uma vez, no terminal da máquina do worker
    risco: str = ""              # aviso do painel quando o fornecedor anda suspendendo contas por uso fora da CLI


LOGINS: dict[str, Login] = {
    "claude-code": Login("Claude Code", ".claude",
                         ("api.anthropic.com", "console.anthropic.com", "platform.claude.com", "claude.ai", "statsig.anthropic.com"),
                         ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"),
                         "claude, e depois /login"),
    "codex": Login("Codex CLI", ".codex",
                   ("api.openai.com", "chatgpt.com", "auth.openai.com", "ab.chatgpt.com"),
                   ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL"),
                   "codex login --device-auth"),
    "gemini": Login("Gemini CLI", ".gemini",
                    ("generativelanguage.googleapis.com", "cloudcode-pa.googleapis.com", "oauth2.googleapis.com", "www.googleapis.com"),
                    ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GEMINI_BASE_URL"),
                    "gemini, e escolha Login with Google",
                    risco="O Google suspende contas que usam o login do Gemini CLI fora da CLI oficial: aqui ela roda sem modificação, mas confira os termos da sua conta."),
    "acp-copilot": Login("GitHub Copilot CLI", ".copilot",
                         ("api.githubcopilot.com", "*.githubcopilot.com", "api.github.com", "github.com"),
                         ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"),
                         "copilot login --device-code"),
    # O login do OpenCode vale para o provedor GitHub Copilot (parceria do GitHub com o OpenCode).
    "opencode": Login("OpenCode (GitHub Copilot)", ".local/share/opencode",
                      ("api.githubcopilot.com", "*.githubcopilot.com", "api.github.com", "github.com"),
                      (), "opencode auth login, e escolha GitHub Copilot"),
}

# Passos ao mesmo tempo de um agente no login (a assinatura pessoal tem limite de uso; o 3º esperava a cota voltar).
PARALELO = 2
_vagas: dict[str, threading.BoundedSemaphore] = {}
_vagas_lock = threading.Lock()


def ligados() -> list[str]:
    """Os agentes que usam o login da CLI nesta máquina (WORKER_LOGIN_CLI), na ordem de LOGINS."""
    pedidos = {a.strip() for a in os.environ.get("WORKER_LOGIN_CLI", "").split(",") if a.strip()}
    return [a for a in LOGINS if a in pedidos]


def ligado(agent_id: str) -> bool:
    return agent_id in ligados()


def home() -> str:
    """O HOME do usuário onde ficam as pastas de login, como o Docker do host vê (montagem por caminho do host)."""
    return (os.environ.get("WORKER_LOGIN_HOME") or os.path.expanduser("~")).rstrip("/\\")


def pasta_no_host(agent_id: str) -> str:
    return f"{home()}/{LOGINS[agent_id].pasta}"


def montagens(home_do_sandbox: str) -> list[str]:
    """As pastas de login no HOME do sandbox, para leitura e escrita (a CLI renova o token ali)."""
    out: list[str] = []
    for a in ligados():
        out += ["--mount", f"type=bind,src={pasta_no_host(a)},dst={home_do_sandbox}/{LOGINS[a].pasta}"]
    return out


def preparar_home(home_do_sandbox: str) -> None:
    """O que a CLI espera no HOME do sandbox além da pasta montada.

    O Claude Code guarda a configuração em ~/.claude.json, fora da pasta ~/.claude que vem do usuário. Sem o arquivo, cada
    chamada avisa no log que ele falta e que há um backup em ~/.claude/backups (a pasta montada). O worker cria um mínimo,
    no HOME do job (disco do worker, nunca o do usuário), e a CLI completa o resto.
    """
    if not ligado("claude-code"):
        return
    arq = os.path.join(home_do_sandbox, ".claude.json")
    if not os.path.exists(arq):
        with open(arq, "w", encoding="utf-8") as f:
            f.write('{"hasCompletedOnboarding": true}\n')


def hosts() -> list[str]:
    """Os hosts que os sandboxes desta máquina alcançam por causa do login (só dos agentes ligados)."""
    out: list[str] = []
    for a in ligados():
        out += [h for h in LOGINS[a].hosts if h not in out]
    return out


def env(agent_id: str) -> dict[str, str | None]:
    """O que muda no ambiente da CLI no modo login: None tira a variável (util.run)."""
    if not ligado(agent_id):
        return {}
    return {n: None for n in LOGINS[agent_id].tira}


def capacidade(agent_id: str) -> dict:
    """O que o painel mostra do login: o comando para entrar e, quando há, o aviso de risco."""
    if not ligado(agent_id):
        return {}
    lg = LOGINS[agent_id]
    existe = os.path.isdir(pasta_no_host(agent_id))
    return {"login_cli": True, "plano_pessoal": True, "entrar": lg.entrar, **({"risco": lg.risco} if lg.risco else {}),
            # A pasta pode não ser visível de dentro do contêiner do worker (ela é do host): aí o worker confia na montagem.
            **({"pasta": False} if os.path.isabs(home()) and os.path.isdir(home()) and not existe else {})}


@contextlib.contextmanager
def vaga(agent_id: str) -> Iterator[None]:
    """Segura o passo enquanto já há PARALELO passos desse agente rodando (o limite do plano pessoal)."""
    if not ligado(agent_id):
        yield
        return
    with _vagas_lock:
        sem = _vagas.setdefault(agent_id, threading.BoundedSemaphore(PARALELO))
    with sem:
        yield
