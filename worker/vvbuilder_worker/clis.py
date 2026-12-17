"""As CLIs de agente como plugins: cada uma é um manifesto, e o motor só conhece os adaptadores (o protocolo de cada CLI).

Nenhuma CLI está escrita no código do worker. Cada uma vem de um kit (kits.py), como um plugin: o kit.json traz, em
"clis", o manifesto de uma ou mais CLIs, e o Dockerfile do kit instala o binário. As CLIs de sempre (Claude Code, Codex,
Gemini, OpenCode e GitHub Copilot) são os kits kits/cli-* do repositório, que a imagem do worker já traz montados; uma CLI
nova entra com um kit novo, sem mudar o motor. O $WORKER_DATA/acp.json de antes (acp.py) continua valendo.

    "clis": {"claude-code": {
        "rotulo": "Claude Code",
        "ordem": 10,                         # a posição na lista do worker (a primeira CLI pronta é o padrão)
        "adaptador": "claude-code",          # claude-code | codex | gemini | opencode | acp (adaptadores.py)
        "binario": "claude",                 # o executável; com o adaptador acp, "comando" é a linha inteira
        "comando": ["qwen", "--acp"], "modelo": ["--model", "{model}"],   # só no acp
        "chaves": ["ANTHROPIC_API_KEY"],     # as variáveis que a CLI lê do ambiente (presente = configurada)
        "credenciais": [".claude/.credentials.json"],   # o arquivo de login, relativo ao HOME
        "sem_credencial": false,             # true: pronta só por estar instalada (o relay, sem chave nem login)
        "conduzido": false,                  # true: uma pessoa conduz a CLI (o relay); o prazo é a atividade, não a parede
        "teto_s": 28800,                     # com "conduzido": o teto do passo (600 s a 7 dias; padrão 8 h)
        "login": {"pasta": ".claude", "variavel": "CLAUDE_CONFIG_DIR", "raiz": false, "hosts": [...], "tira": [...],
                  "entrar": "claude auth login", "risco": ""},
        "autenticacao": [ ...as formas de entrar, ver autenticacao.py... ]}}

"login.variavel" aponta a CLI para a pasta de uma conta (várias contas da mesma CLI). Com "raiz": true, a variável é a
pasta que contém a pasta de login (GEMINI_CLI_HOME tem a .gemini dentro; XDG_DATA_HOME tem a opencode/ dentro).

Os kits ficam em /opt/vvbuilder-kits (kits.PASTA) na imagem e em kits/ no repositório, quando o worker roda do código.
"""

from __future__ import annotations

import json
import os
import re

from . import kits

ADAPTADORES = ("claude-code", "codex", "gemini", "opencode", "acp")
ID = re.compile(r"^[a-z][a-z0-9-]{0,39}$")
VAR = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
# O repositório, quando o worker roda do código (testes, worker local fora do Docker): os kits de lá.
NO_REPOSITORIO = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "kits"))


def _textos(v, limite: int = 200, n: int = 40) -> list[str]:
    return [x.strip()[:limite] for x in v[:n] if isinstance(x, str) and x.strip()] if isinstance(v, list) else []


def _texto(v, limite: int = 400) -> str:
    return v.strip()[:limite] if isinstance(v, str) else ""


def validar(cid: str, m: dict, origem: str = "") -> dict | None:
    """O manifesto normalizado, ou None quando não serve (id, adaptador ou comando inválidos)."""
    if not isinstance(m, dict) or not ID.match(cid):
        return None
    adaptador = m.get("adaptador") or "acp"
    if adaptador not in ADAPTADORES:
        return None
    comando = _textos(m.get("comando"), 400)
    binario = _texto(m.get("binario"), 80) or (comando[0] if comando else "")
    if not binario or (adaptador == "acp" and not comando):
        return None
    lg = m.get("login") if isinstance(m.get("login"), dict) else {}
    pasta = _texto(lg.get("pasta"), 120).strip("/")
    variavel = _texto(lg.get("variavel"), 64)
    from . import autenticacao  # aqui: autenticacao valida os métodos com os nomes daqui
    return {
        "id": cid, "rotulo": _texto(m.get("rotulo"), 80) or cid, "adaptador": adaptador, "binario": binario,
        "ordem": m["ordem"] if isinstance(m.get("ordem"), int) and not isinstance(m.get("ordem"), bool) else 100,
        "comando": comando, "modelo": _textos(m.get("modelo"), 120, 8),
        "chaves": [v for v in _textos(m.get("chaves"), 64) if VAR.match(v)],
        "credenciais": _textos(m.get("credenciais"), 200, 8),
        "sem_credencial": m.get("sem_credencial") is True,
        "conduzido": m.get("conduzido") is True,
        "teto_s": min(max(m["teto_s"], 600), 7 * 86400) if isinstance(m.get("teto_s"), int) and not isinstance(m.get("teto_s"), bool) else None,
        "login": {"pasta": pasta, "variavel": variavel if VAR.match(variavel) else "", "raiz": bool(lg.get("raiz")),
                  "hosts": _textos(lg.get("hosts"), 120), "tira": [v for v in _textos(lg.get("tira"), 64) if VAR.match(v)],
                  "entrar": _texto(lg.get("entrar"), 300), "risco": _texto(lg.get("risco"), 400)} if pasta else None,
        "autenticacao": autenticacao.validar(m.get("autenticacao")),
        "origem": origem,
    }


def _pastas_de_kits() -> list[str]:
    return [p for p in dict.fromkeys([kits.PASTA, NO_REPOSITORIO]) if os.path.isdir(p)]


def dos_kits(pastas: list[str] | None = None) -> dict[str, dict]:
    """As CLIs dos kits, na ordem das pastas e dos ids dos kits; a primeira com o id vale."""
    out: dict[str, dict] = {}
    for pasta in _pastas_de_kits() if pastas is None else pastas:
        try:
            nomes = sorted(os.listdir(pasta))
        except OSError:
            continue
        for nome in nomes:
            try:
                with open(os.path.join(pasta, nome, "kit.json"), encoding="utf-8") as f:
                    bruto = json.load(f)
            except (OSError, ValueError):
                continue
            for cid, m in ((bruto.get("clis") or {}) if isinstance(bruto, dict) and isinstance(bruto.get("clis"), dict) else {}).items():
                if cid not in out and (v := validar(cid, m, f"kit {nome}")):
                    out[cid] = v
    return out


def do_acp_json() -> dict[str, dict]:
    """As CLIs ACP de $WORKER_DATA/acp.json (o formato de antes: rotulo, comando, chaves, login, modelo)."""
    from . import acp
    out = {}
    for nome, c in acp.configuracao_do_arquivo().items():
        cid = acp.PREFIXO + nome
        m = {**c, "adaptador": "acp", "credenciais": c.get("login") if isinstance(c.get("login"), list) else c.get("credenciais"),
             "login": c.get("login_cli") if isinstance(c.get("login_cli"), dict) else None}
        if v := validar(cid, m, "acp.json"):
            out[cid] = v
    return out


_cache: dict[str, dict] | None = None


def todas(recarregar: bool = False) -> dict[str, dict]:
    """Todas as CLIs desta máquina: as dos kits e as do acp.json (o acp.json não troca uma do kit)."""
    global _cache
    if _cache is None or recarregar:
        juntas = {**do_acp_json(), **dos_kits()}
        _cache = dict(sorted(juntas.items(), key=lambda kv: (kv[1]["ordem"], kv[0])))
    return _cache


def de(agent_id: str) -> dict | None:
    """O manifesto da CLI; a do acp.json que entrou depois da leitura (o arquivo mudou) também vale."""
    return todas().get(agent_id) or (do_acp_json().get(agent_id) if agent_id.startswith("acp-") else None)


# A CLI conduzida (o relay: uma pessoa conduz um chat que age no repositório) não tem o tempo de parede de um agente:
# quem trabalha é a conversa, no ritmo dela. O relay para sozinho quando o chat fica parado (RELAY_OCIOSO_S), e o passo
# dela tem só o teto do manifesto ("teto_s", padrão 8 h).
CONDUZIDO_TETO_S = 8 * 3600


def conduzido(agent_id: str | None) -> bool:
    m = de(agent_id) if agent_id else None
    return bool(m and m.get("conduzido"))


def teto_conduzido(agent_id: str | None = None) -> int:
    m = de(agent_id) if agent_id else None
    return int((m or {}).get("teto_s") or CONDUZIDO_TETO_S)


def teto_do_passo(task: dict, padrao: int) -> int:
    """O tempo máximo do passo no contêiner: o padrão, ou, com um agente do passo conduzido, o teto dele mais 10 min."""
    agentes = [a for a in ((task.get("job") or {}).get("agent"), (task.get("reviewer") or {}).get("agent")) if isinstance(a, str)]
    return max([padrao] + [teto_conduzido(a) + 600 for a in agentes if conduzido(a)])


def adaptador(agent_id: str) -> str | None:
    m = de(agent_id)
    return m["adaptador"] if m else None


def binario(agent_id: str) -> str:
    m = de(agent_id)
    return m["binario"] if m else agent_id
