"""Portão de saída dos sandboxes: as chaves dos modelos e a internet que o agente enxerga.

O agente roda num sandbox (sandbox.py) sem nenhuma chave de verdade. Ele recebe um token do job no lugar da chave e a
URL deste portão como endereço da API do modelo (ANTHROPIC_BASE_URL e afins). O portão confere o token, troca pela
chave real, que só existe no worker, e repassa a resposta como chega (streaming incluído). O token morre com o
sandbox do job.

A rede do sandbox é interna (sem rota para fora): o resto da internet sai por aqui, como proxy HTTP (CONNECT), só para
os hosts da lista (registros de pacotes, por padrão; VVBUILDER_EGRESS_ALLOW acrescenta). Um prompt injetado não manda
o código nem nada para um host qualquer.
"""

from __future__ import annotations

import fnmatch
import http.client
import json
import os
import secrets
import select
import random
import re
import socket
import ssl
import threading
import time
from typing import Callable
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import agent_keys, audio, extensoes, filtro_saida, limites, login_cli, medidor, relay_portao, visao, web

PORT = int(os.environ.get("VVBUILDER_GATEWAY_PORT") or "8399")

# Provedor -> (origem real, variáveis com a chave, como a chave vai no pedido).
PROVIDERS: dict[str, tuple[str, tuple[str, ...]]] = {
    "anthropic": ("https://api.anthropic.com", ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")),
    "openai": ("https://api.openai.com", ("CODEX_API_KEY", "OPENAI_API_KEY")),
    "gemini": ("https://generativelanguage.googleapis.com", ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENERATIVE_AI_API_KEY")),
    "openrouter": ("https://openrouter.ai", ("OPENROUTER_API_KEY",)),
    "deepseek": ("https://api.deepseek.com", ("DEEPSEEK_API_KEY",)),
    # A assinatura do OpenCode (Go) e o Zen: a chave de opencode.ai/auth, no .env/painel ou no login de
    # "opencode auth login" do worker (opencode_login_key).
    "opencode": ("https://opencode.ai", ("OPENCODE_API_KEY",)),
    # Os modelos grátis da NVIDIA (build.nvidia.com), no formato da OpenAI, com limite de pedidos por minuto (RITMO).
    "nvidia": ("https://integrate.api.nvidia.com", ("NVIDIA_API_KEY",)),
}

# Pedidos por minuto por provedor, para não estourar o limite do plano grátis (o da NVIDIA é 40 por minuto): o portão
# segura o pedido até caber na janela de 60 s, em vez do 429. Provedor -> (variável que troca, padrão); 0 tira o limite.
RITMO = {"nvidia": ("VVBUILDER_RPM_NVIDIA", 35)}
_janela: dict[str, list[float]] = {}
_janela_lock = threading.Lock()
# O limite é da chave: duas máquinas com a mesma chave somam os pedidos (benchmark A+B de 08/11: um 429 matou a
# continuação de um código certo). No 429 de um provedor com RITMO, o portão pausa os pedidos dele neste worker e repete
# o pedido: ESPERAS_429 crescentes (ou o Retry-After maior), ±JITTER_429 de ruído para as máquinas não voltarem juntas, e
# no máximo TOTAL_429 s (a CLI que desiste pelo próprio timeout repete e soma); depois, o 429 segue à CLI.
ESPERAS_429 = (15.0, 30.0, 60.0, 60.0)
JITTER_429 = 0.2
TOTAL_429 = 240.0
_pausa_ate: dict[str, float] = {}


def ritmo(provider: str) -> int:
    if provider not in RITMO:
        return 0
    var, padrao = RITMO[provider]
    v = os.environ.get(var)
    return int(v) if v and v.strip().isdigit() else padrao


def esperar_vez(provider: str, agora: Callable[[], float] = time.monotonic, dormir: Callable[[float], None] = time.sleep) -> float:
    """Segura até o pedido caber em ritmo(provider) por minuto, neste worker. Devolve quanto esperou."""
    limite = ritmo(provider)
    if limite <= 0:
        return 0.0
    esperou = 0.0
    while True:
        with _janela_lock:
            t = agora()
            pausa = _pausa_ate.get(provider, 0.0) - t
        if pausa > 0:  # o provedor respondeu 429 há pouco (pausar): ninguém deste worker pede até a pausa passar
            dormir(pausa)
            esperou += pausa
            continue
        with _janela_lock:
            t = agora()
            janela = [x for x in _janela.get(provider, []) if t - x < 60.0]
            if len(janela) < limite:
                janela.append(t)
                _janela[provider] = janela
                return esperou
            falta = 60.0 - (t - janela[0]) + 0.05
            _janela[provider] = janela
        dormir(falta)
        esperou += falta

def pausar(provider: str, segundos: float, agora: Callable[[], float] = time.monotonic) -> None:
    """Depois de um 429: os pedidos deste worker ao provedor esperam `segundos` (a pausa maior vence)."""
    with _janela_lock:
        _pausa_ate[provider] = max(_pausa_ate.get(provider, 0.0), agora() + segundos)


def espera_429(tentativa: int, retry_after: str | None, esperou: float = 0.0,
               sorteio: Callable[[], float] = random.random) -> float | None:
    """Quanto esperar antes de repetir o pedido que levou 429 (a tentativa conta de 0), ou None: passa o 429 adiante."""
    if tentativa >= len(ESPERAS_429):
        return None
    base = ESPERAS_429[tentativa] * (1 + JITTER_429 * (2 * sorteio() - 1))
    try:
        espera = max(base, min(float(retry_after or 0), 120.0))
    except ValueError:
        espera = base
    return None if esperou + espera > TOTAL_429 else espera


# O OpenCode não lê ANTHROPIC_BASE_URL e afins de todos os provedores (o do DeepSeek ignora DEEPSEEK_BASE_URL e sai
# direto para api.deepseek.com, que o sandbox recusa): o endereço vai na configuração dele (agents.opencode_providers).
# Provedor no OpenCode -> (provedor do portão, caminho que o SDK põe depois da origem).
OPENCODE: dict[str, tuple[str, str]] = {
    "anthropic": ("anthropic", "/v1"),
    "openai": ("openai", "/v1"),
    "google": ("gemini", "/v1beta"),
    "openrouter": ("openrouter", "/api/v1"),
    "deepseek": ("deepseek", "/v1"),
    "opencode": ("opencode", "/zen/v1"),
    "opencode-go": ("opencode", "/zen/go/v1"),
    "nvidia": ("nvidia", "/v1"),
}

# Onde o "opencode auth login" do worker grava a chave (o HOME do sandbox é outro: a chave nunca entra lá).
OPENCODE_AUTH = os.path.join(os.path.expanduser("~"), ".local", "share", "opencode", "auth.json")


def opencode_login_key() -> str | None:
    """A chave da assinatura do OpenCode gravada pelo login do worker (Go primeiro, depois o Zen), para o portão trocar."""
    try:
        auth = json.load(open(OPENCODE_AUTH, encoding="utf-8"))
    except (OSError, ValueError):
        return None
    for name in ("opencode-go", "opencode"):
        entry = auth.get(name) if isinstance(auth, dict) else None
        if isinstance(entry, dict) and entry.get("type") == "api" and entry.get("key"):
            return str(entry["key"])
    return None


# Os registros de pacotes das stacks que os gates sabem rodar (Node, .NET, Python) e os downloads do GitHub que o npm usa.
DEFAULT_ALLOW = ("registry.npmjs.org", "registry.yarnpkg.com", "repo.yarnpkg.com", "api.nuget.org", "*.nuget.org", "pypi.org",
                 "files.pythonhosted.org", "codeload.github.com", "objects.githubusercontent.com")
# O catálogo de modelos que o OpenCode baixa ao começar (só leitura, sem chave): sem ele o "opencode run" com um modelo
# opencode-go/... cai antes de chamar o modelo (job 330 do DW3, nos gates).
CATALOGOS = ("models.dev", "models.opencode.ai")

# Cabeçalhos que não passam de uma conexão para a outra.
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer", "transfer-encoding", "upgrade", "host",
       "content-length"}

_tokens: dict[str, int] = {}
_lock = threading.Lock()
# As saídas que o portão recusou, por job (o token do job vem no usuário:senha do proxy, sandbox._env_args): os gates
# que falham depois de uma delas param como infraestrutura (sandbox.run_step), em vez de o Fixer mexer no código.
_refused: dict[int, list[tuple[float, str]]] = {}
_server: ThreadingHTTPServer | None = None


def issue(job_id: int) -> str:
    """O token do job: vale no portão enquanto o sandbox dele existir."""
    with _lock:
        for t, j in _tokens.items():
            if j == job_id:
                return t
        t = "vvb-" + secrets.token_urlsafe(24)
        _tokens[t] = job_id
        return t


def revoke(job_id: int) -> None:
    with _lock:
        for t in [t for t, j in _tokens.items() if j == job_id]:
            del _tokens[t]
        _refused.pop(job_id, None)
        _extra_allow.pop(job_id, None)
        _escopo.pop(job_id, None)


def proxy_url(base: str, job_id: int) -> str:
    """O endereço do proxy de saída para o sandbox do job, com o token dele como senha."""
    scheme, _, rest = base.partition("://")
    return f"{scheme}://vvb:{issue(job_id)}@{rest}"


def _proxy_job(headers) -> int | None:
    value = headers.get("Proxy-Authorization") or ""
    if not value.lower().startswith("basic "):
        return None
    import base64
    try:
        _, _, password = base64.b64decode(value[6:].strip()).decode().partition(":")
    except (ValueError, UnicodeDecodeError):
        return None
    return job_of(password)


def note_refused(headers, host: str) -> None:
    job = _proxy_job(headers)
    if job is None:
        return
    with _lock:
        _refused.setdefault(job, []).append((time.time(), host))
        del _refused[job][:-50]


def refused_since(job_id: int, since: float) -> list[str]:
    """Os hosts que o portão recusou para o job desde since."""
    with _lock:
        return sorted({h for t, h in _refused.get(job_id, []) if t >= since})


# A busca no índice do código (codigo_mcp.py): o worker liga (main.py) com a chamada ao orquestrador.
buscar_codigo: Callable[[dict], dict] | None = None
# O canal do job (canal_mcp.py): o worker liga (main.py) com o repasse ao orquestrador, que recebe o passo do job daqui
# (o agente não escolhe em nome de quem escreve). (job, método, rota, corpo) -> (status, corpo, tipo).
canal: Callable[[int, str, str, bytes], tuple[int, bytes, str]] | None = None
CANAL_MAX = 200 * 1024 * 1024
CANAL_ROTA = re.compile(r"^(mensagens(\?[\w=&%.-]*)?|mensagens/\d+/resposta(\?espera=\d+(\.\d+)?)?|perguntas|anexos\?[\w=&%.+-]*|anexos/[0-9a-f]{64}|permissoes(/\d+(\?espera=\d+(\.\d+)?)?)?)$")


def job_of(token: str | None) -> int | None:
    if not token:
        return None
    with _lock:
        return _tokens.get(token)


def allowed_hosts() -> list[str]:
    extra = [h.strip().lower() for h in os.environ.get("VVBUILDER_EGRESS_ALLOW", "").split(",") if h.strip()]
    # O tenant de fora (máquina extra, com o Control Plane e o IdP em https): o MCP e os gates falam com ele.
    for var in ("TENANT_CP_URL", "TENANT_TOKEN_URL", "VVPOST_SERVICE_CONTROL_PLANE"):
        host = urllib.parse.urlsplit(os.environ.get(var) or "").hostname
        if host and host not in ("localhost", "127.0.0.1", "tenant-net"):
            extra.append(host.lower())
    extra += CATALOGOS
    # Os agentes no login da própria CLI (login_cli.py) falam direto com o fornecedor: o portão só deixa passar.
    extra += login_cli.hosts()
    return list(DEFAULT_ALLOW) + extra


def host_allowed(host: str, allow: list[str] | None = None) -> bool:
    host = host.lower().rstrip(".")
    return any(fnmatch.fnmatch(host, pattern) for pattern in (allow if allow is not None else allowed_hosts()))


# Saídas a mais, só de um job (a rodada externa, externo.py: VVBUILDER_EXTERNAL_EGRESS), pelo token dele no proxy.
_extra_allow: dict[int, list[str]] = {}


def liberar(job_id: int, hosts: list[str], somar: bool = False) -> None:
    """Os hosts a mais que o sandbox do job alcança; somar junta aos que já estavam (a conta direta e o externo)."""
    with _lock:
        antes = _extra_allow.get(job_id, []) if somar else []
        _extra_allow[job_id] = list(dict.fromkeys([*antes, *(h.strip().lower() for h in hosts if h.strip())]))


def _job_allowed(headers, host: str) -> bool:
    if host_allowed(host):
        return True
    job = _proxy_job(headers)
    with _lock:
        extra = _extra_allow.get(job) if job is not None else None
    return bool(extra) and host_allowed(host, extra)


def _ask_credentials(headers, host: str) -> bool:
    """Pedido sem credencial para um host fora da lista geral, com algum job que tem saída a mais: vale pedir o token."""
    if headers.get("Proxy-Authorization") or host_allowed(host):
        return False
    with _lock:
        return any(host_allowed(host, extra) for extra in _extra_allow.values() if extra)


def origin(provider: str) -> str:
    """A origem real do provedor; VVBUILDER_GATEWAY_ORIGINS ("anthropic=https://gateway.empresa.com,...") troca, para um
    proxy corporativo ou um endpoint próprio."""
    for rule in os.environ.get("VVBUILDER_GATEWAY_ORIGINS", "").split(","):
        name, _, url = rule.strip().partition("=")
        if name == provider and url:
            return url.rstrip("/")
    return PROVIDERS[provider][0]


# O escopo da chave de cada job (cofre de chaves de IA, agent_keys.py): a conta da rota do passo e o cliente do job.
# main.py define no começo de cada passo; o job sem escopo usa a chave sem escopo, como antes.
_escopo: dict[int, dict] = {}


def definir_escopo(job_id: int, conta: str | None = None, cliente: str | None = None, so_propria: bool = False) -> None:
    with _lock:
        if conta or cliente:
            _escopo[job_id] = {"conta": conta, "cliente": cliente, "so_propria": bool(so_propria and cliente)}
        else:
            _escopo.pop(job_id, None)


def escopo(job_id: int | None) -> dict:
    with _lock:
        return dict(_escopo.get(job_id) or {}) if job_id is not None else {}


def real_key(provider: str, job_id: int | None = None) -> str | None:
    """A chave real do provedor para o job: a da conta da rota, a do cliente e a sem escopo (agent_keys.chave). O
    login do OpenCode vale como a sem escopo."""
    _, names = PROVIDERS[provider]
    e = escopo(job_id)
    key = next((k for n in names if (k := agent_keys.chave(n, e.get("conta"), e.get("cliente"), e.get("so_propria", False)))), None)
    if key or e.get("so_propria"):
        return key
    return opencode_login_key() if provider == "opencode" else None


def tem_chave(var: str) -> bool:
    """A variável tem chave neste worker, com escopo ou sem (o token do job vai nela no sandbox)."""
    return bool(os.environ.get(var)) or any(agent_keys.separar(n)[0] == var for n in agent_keys.escopadas())


def segredos(job_id: int) -> list[str]:
    """O que nunca pode sair numa URL: as chaves reais do worker e os tokens de job vivos."""
    out = [k for p in PROVIDERS for k in [real_key(p)] if k] + agent_keys.valores_escopados() + audio.segredos()
    with _lock:
        out += [t for t in _tokens]
    return out


def sandbox_env(job_id: int, base: str) -> dict[str, str]:
    """O que o agente recebe no lugar das chaves: o token do job em cada variável de chave que o worker tem, e a URL do
    portão como endereço de cada API. base: http://<host do portão>:<porta>."""
    token = issue(job_id)
    env: dict[str, str] = {}
    for provider, (_, names) in PROVIDERS.items():
        for n in names:
            if tem_chave(n):  # com escopo também: o portão escolhe a chave pelo passo (real_key)
                env[n] = token
        if provider == "opencode" and names[0] not in env and opencode_login_key():
            env[names[0]] = token  # o login do worker vale como a chave: o sandbox recebe só o token
    if env:
        env.update({
            "ANTHROPIC_BASE_URL": f"{base}/anthropic",
            "OPENAI_BASE_URL": f"{base}/openai/v1",
            "GOOGLE_GEMINI_BASE_URL": f"{base}/gemini",
            "OPENROUTER_BASE_URL": f"{base}/openrouter/api/v1",
            "DEEPSEEK_BASE_URL": f"{base}/deepseek",
            "VVBUILDER_GATEWAY_BASE": base,
        })
    if os.environ.get("OPENCODE_MODEL"):
        env["OPENCODE_MODEL"] = os.environ["OPENCODE_MODEL"]
    # O MCP visao (visao_mcp.py) fala com a rota /visao do portão, com o token do job no caminho.
    env["VVBUILDER_VISAO_URL"] = f"{base}/visao/{token}"
    # O MCP codigo (codigo_mcp.py) busca pela rota /codigo do portão, que repassa ao orquestrador (buscar_codigo).
    env["VVBUILDER_CODIGO_URL"] = f"{base}/codigo/{token}"
    # O MCP canal (canal_mcp.py) lê e escreve no canal do job pela rota /canal do portão, que repassa ao orquestrador.
    env["VVBUILDER_CANAL_URL"] = f"{base}/canal/{token}"
    # O kit cli-relay pega as ações do chat pela rota /relay (relay_portao.py).
    env["VVBUILDER_RELAY_URL"] = f"{base}/relay/{token}"
    # O MCP web (web_mcp.py) lê a internet pela rota /web do portão (web.py), quando o mecanismo "web" está ligado.
    env["VVBUILDER_WEB_URL"] = f"{base}/web/{token}"
    # O MCP audio (audio_mcp.py) pede voz e música pela rota /audio do portão (audio.py), só com alguma chave no worker.
    if audio.ligado():
        env["VVBUILDER_AUDIO_URL"] = f"{base}/audio/{token}"
    # O MCP ambiente (ambiente_mcp.py) roda os testes de uma instância do SWE-bench pela rota /ambiente (ambiente_swe.py).
    env["VVBUILDER_AMBIENTE_URL"] = f"{base}/ambiente/{token}"
    # O MCP de uma extensão (extensoes.py; o oraculo, por exemplo) fala com a rota dela no portão (_extensao).
    for var, prefixo in extensoes.ambiente_do_portao().items():
        env[var] = f"{base}/{prefixo}/{token}"
    return env


def opencode_providers(base: str | None) -> dict:
    """O bloco "provider" da configuração do OpenCode que manda cada provedor com chave pelo portão."""
    if not base:
        return {}
    return {oc: {"options": {"baseURL": f"{base}/{provider}{suffix}"}} for oc, (provider, suffix) in OPENCODE.items()}


def _swap_auth(provider: str, headers: dict[str, str], query: str) -> tuple[dict[str, str], str, int | None]:
    """Acha o token do job onde a CLI pôs a chave (x-api-key, Authorization, x-goog-api-key ou ?key=) e põe a chave real
    do job (a da conta, a do cliente ou a sem escopo: real_key)."""
    lower = {k.lower(): k for k in headers}
    job: int | None = None
    for h in ("x-api-key", "x-goog-api-key"):
        if h in lower and job_of(headers[lower[h]]) is not None:
            job = job_of(headers[lower[h]])
    if job is None and "authorization" in lower:
        value = headers[lower["authorization"]]
        if value.lower().startswith("bearer ") and job_of(value[7:].strip()) is not None:
            job = job_of(value[7:].strip())
    params = urllib.parse.parse_qsl(query, keep_blank_values=True)
    if job is None and any(k == "key" and job_of(v) is not None for k, v in params):
        job = next(job_of(v) for k, v in params if k == "key" and job_of(v) is not None)
    if job is None:
        return headers, query, None
    key = real_key(provider, job) or ""
    for h in ("x-api-key", "x-goog-api-key"):
        if h in lower and job_of(headers[lower[h]]) is not None:
            headers[lower[h]] = key
    if "authorization" in lower:
        value = headers[lower["authorization"]]
        if value.lower().startswith("bearer ") and job_of(value[7:].strip()) is not None:
            headers[lower["authorization"]] = f"Bearer {key}"
    if any(k == "key" and job_of(v) is not None for k, v in params):
        query = urllib.parse.urlencode([(k, key if k == "key" and job_of(v) is not None else v) for k, v in params])
    return headers, query, job


def _upstream_connection(origin: str, timeout: float) -> http.client.HTTPConnection:
    u = urllib.parse.urlsplit(origin)
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") if u.scheme == "https" else None
    ctx = ssl.create_default_context(cafile=os.environ.get("SSL_CERT_FILE") or os.environ.get("REQUESTS_CA_BUNDLE") or None)
    if proxy and not _no_proxy(u.hostname or ""):
        p = urllib.parse.urlsplit(proxy)
        conn = http.client.HTTPSConnection(p.hostname, p.port or 3128, timeout=timeout, context=ctx)
        if p.username:
            import base64
            cred = base64.b64encode(f"{urllib.parse.unquote(p.username)}:{urllib.parse.unquote(p.password or '')}".encode()).decode()
            conn.set_tunnel(u.hostname, u.port or 443, headers={"Proxy-Authorization": f"Basic {cred}"})
        else:
            conn.set_tunnel(u.hostname, u.port or 443)
        return conn
    if u.scheme == "https":
        return http.client.HTTPSConnection(u.hostname, u.port or 443, timeout=timeout, context=ctx)
    return http.client.HTTPConnection(u.hostname, u.port or 80, timeout=timeout)


def _no_proxy(host: str) -> bool:
    skip = [h.strip().lstrip(".") for h in (os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or "").split(",") if h.strip()]
    return any(host == s or host.endswith("." + s) for s in skip)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "vvbuilder-gateway"

    def log_message(self, fmt: str, *args) -> None:  # o log do worker fica com o que importa (recusas)
        pass

    def _refuse(self, status: int, text: str) -> None:
        body = (text + "\n").encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    # ------------------------------------------------------------ proxy de saída (CONNECT)
    def do_CONNECT(self) -> None:
        host, _, port = self.path.rpartition(":")
        if host and port.isdigit() and _ask_credentials(self.headers, host):
            # O git e o curl (proxyAuthMethod=anyauth) só mandam o token depois de um 407: sem ele, a saída a mais de
            # um job (liberar) nunca chegaria a ser conferida.
            self.send_response(407, "Proxy Authentication Required")
            self.send_header("Proxy-Authenticate", 'Basic realm="vvbuilder"')
            self.send_header("Content-Length", "0")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            return
        if not host or not port.isdigit() or not _job_allowed(self.headers, host):
            print(f"[gateway] saída recusada para {self.path} (fora de VVBUILDER_EGRESS_ALLOW)", flush=True)
            note_refused(self.headers, host or self.path)
            self._refuse(403, f"vvbuilder: saída para {self.path} bloqueada pelo sandbox")
            return
        try:
            upstream = _tunnel(host, int(port))
        except OSError as e:
            self._refuse(502, f"vvbuilder: {self.path} não respondeu: {e}")
            return
        self.send_response(200, "Connection established")
        self.end_headers()
        _pipe(self.connection, upstream)
        self.close_connection = True

    # ------------------------------------------------------------ visão (visao.py)
    def _visao(self) -> None:
        job = job_of(self.path[len("/visao/"):].split("?", 1)[0])
        if self.command != "POST" or job is None:
            self._json(401 if job is None else 405, {"erro": "token do job inválido ou vencido" if job is None else "só POST"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length > 4 * visao.MAX_BYTES:
            self._json(413, {"erro": "pedido grande demais"})
            return
        status, out = visao.atender(job, self.rfile.read(length) if length else b"",
                                    lambda *a, **k: _chamar_provedor(*a, **k, job=job))
        self._json(status, out)

    # ------------------------------------------------------------ rota de uma extensão (extensoes.rotas)
    def _extensao(self, atender) -> None:
        token, _, rota = self.path.split("?", 1)[0].split("/", 2)[2].partition("/")
        job = job_of(token)
        if job is None:
            self._json(401, {"erro": "token do job inválido ou vencido"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length > 256 * 1024:
            self._json(413, {"erro": "pedido grande demais"})
            return
        try:
            status, out = atender(job, rota, self.rfile.read(length) if length else b"", self.command)
        except Exception as e:  # noqa: BLE001 - a extensão nunca derruba o portão
            status, out = 500, {"erro": f"a extensão falhou: {e}"}
        self._json(status, out)

    # ------------------------------------------------------------ busca no código (codigo_mcp.py)
    def _codigo(self) -> None:
        job = job_of(self.path[len("/codigo/"):].split("?", 1)[0])
        if self.command != "POST" or job is None:
            self._json(401 if job is None else 405, {"erro": "token do job inválido ou vencido" if job is None else "só POST"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length > 64 * 1024 or buscar_codigo is None:
            self._json(413 if length > 64 * 1024 else 503, {"erro": "pedido grande demais" if length > 64 * 1024 else "a busca não está ligada neste worker"})
            return
        try:
            pedido = json.loads(self.rfile.read(length) or b"{}")
            # O job vem do token, nunca do pedido: o agente só busca no repositório do job dele.
            out = buscar_codigo({"consulta": str(pedido.get("consulta") or "")[:2000], "n": int(pedido.get("n") or 8),
                                 "commit": pedido.get("commit") if isinstance(pedido.get("commit"), str) else None, "job_id": job})
        except Exception as e:
            self._json(502, {"erro": f"a busca falhou: {e}"})
            return
        self._json(200, out or {})

    # ------------------------------------------------------------ o canal do job (canal_mcp.py) e a fila do relay
    def _canal(self, nome: str = "canal") -> None:
        token, _, rota = self.path[len(nome) + 2:].partition("/")
        job = job_of(token)
        rotas, repasse = (CANAL_ROTA, canal) if nome == "canal" else (relay_portao.ROTA, relay_portao.repasse)
        if job is None or not rotas.match(rota):
            self._json(401 if job is None else 404, {"erro": "token do job inválido ou vencido" if job is None else f"rota do {nome} desconhecida"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length > CANAL_MAX or repasse is None:
            self._json(413 if length > CANAL_MAX else 503, {"erro": "arquivo grande demais" if length > CANAL_MAX else f"o {nome} não está ligado"})
            return
        try:
            # O pedido de aprovação aberto cede a vaga do login até a pessoa decidir (login_cli.vaga_da_permissao).
            status, corpo, tipo = login_cli.vaga_da_permissao(job, rota, repasse(job, self.command, rota, self.rfile.read(length) if length else b""))
        except Exception as e:  # noqa: BLE001 - o MCP recebe o erro e segue
            self._json(502, {"erro": f"o canal falhou: {e}"})
            return
        self.send_response(status)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)

    # ------------------------------------------------------------ leitura da web (web.py)
    def _web(self) -> None:
        job = job_of(self.path[len("/web/"):].split("?", 1)[0])
        if self.command != "POST" or job is None:
            self._json(401 if job is None else 405, {"erro": "token do job inválido ou vencido" if job is None else "só POST"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            pedido = json.loads(self.rfile.read(min(length, 65536)) or b"{}")
        except ValueError:
            self._json(400, {"erro": "corpo inválido"})
            return
        if pedido.get("acao") == "buscar":
            self._json(200, web.buscar(job, str(pedido.get("consulta") or ""), segredos(job)))
        else:
            self._json(200, web.ler(job, str(pedido.get("url") or ""), segredos(job)))

    # ------------------------------------------------------------ voz e música (audio.py)
    def _audio(self) -> None:
        job = job_of(self.path[len("/audio/"):].split("?", 1)[0])
        if self.command != "POST" or job is None:
            self._json(401 if job is None else 405, {"erro": "token do job inválido ou vencido" if job is None else "só POST"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length > 64 * 1024:
            self._json(413, {"erro": "pedido grande demais"})
            return
        status, out = audio.atender(job, self.rfile.read(length) if length else b"", _pedir_bruto)
        self._json(status, out)

    # ------------------------------------------------------------ ambiente do projeto do SWE-bench (ambiente_swe.py)
    def _ambiente(self) -> None:
        from . import ambiente_swe
        job = job_of(self.path[len("/ambiente/"):].split("?", 1)[0])
        if self.command != "POST" or job is None:
            self._json(401 if job is None else 405, {"erro": "token do job inválido ou vencido" if job is None else "só POST"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length > 64 * 1024:
            self._json(413, {"erro": "pedido grande demais"})
            return
        status, out = ambiente_swe.atender(job, self.rfile.read(length) if length else b"")
        self._json(status, out)

    def _json(self, status: int, data: dict) -> None:
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # ------------------------------------------------------------ APIs dos modelos e proxy HTTP simples
    def _forward(self) -> None:
        if self.path.startswith("/visao/"):
            self._visao()
            return
        partes = self.path.split("?", 1)[0].split("/", 2)
        if len(partes) == 3 and not partes[0] and (atender := extensoes.rotas_do_portao().get(partes[1])) is not None:
            self._extensao(atender)
            return
        if self.path.startswith("/codigo/"):
            self._codigo()
            return
        if self.path.startswith("/web/"):
            self._web()
            return
        if self.path.startswith(("/canal/", "/relay/")):
            self._canal(self.path.split("/")[1])
            return
        if self.path.startswith("/audio/"):
            self._audio()
            return
        if self.path.startswith("/ambiente/"):
            self._ambiente()
            return
        if self.path.startswith("http://") or self.path.startswith("https://"):
            u = urllib.parse.urlsplit(self.path)
            if not _job_allowed(self.headers, u.hostname or ""):
                print(f"[gateway] saída recusada para {u.hostname} (fora de VVBUILDER_EGRESS_ALLOW)", flush=True)
                note_refused(self.headers, u.hostname or "")
                self._refuse(403, f"vvbuilder: saída para {u.hostname} bloqueada pelo sandbox")
                return
            origin_url, path, job = f"{u.scheme}://{u.netloc}", (u.path or "/") + (f"?{u.query}" if u.query else ""), None
            provider = ""
            headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP and k.lower() != "proxy-connection"}
        else:
            provider, _, rest = self.path.lstrip("/").partition("/")
            if provider not in PROVIDERS:
                self._refuse(404, "vvbuilder: provedor desconhecido")
                return
            rest_path, _, query = rest.partition("?")
            headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP}
            headers, query, job = _swap_auth(provider, headers, query)
            if job is None:
                self._refuse(401, "vvbuilder: token do job inválido ou vencido")
                return
            if real_key(provider, job) is None:
                e = escopo(job)
                self._refuse(502, f"vvbuilder: o cliente {e['cliente']} só usa a chave dele e não tem chave de {provider}"
                             if e.get("so_propria") else f"vvbuilder: o worker não tem chave de {provider}")
                return
            origin_url, path = origin(provider), "/" + rest_path + (f"?{query}" if query else "")
            if (espera := esperar_vez(provider)) > 1:
                print(f"[gateway] {provider}: pedido segurado {espera:.0f} s pelo limite de {ritmo(provider)} por minuto", flush=True)
            if medidor.ligado(job):
                # Job medido pelo portão (externo.py): a resposta vem sem compressão, para o medidor ler o uso nela.
                headers = {k: v for k, v in headers.items() if k.lower() != "accept-encoding"}
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        if body and job is not None and filtro_saida.ligado(job) and not self.headers.get("Content-Encoding"):
            # Mecanismo filtro_saida (filtro_saida.py): o resultado grande de ferramenta vai com começo, fim e resumo.
            # O Content-Length sai com os HOP e o http.client põe o do corpo novo.
            body = filtro_saida.aplicar(job, body)
        tentativa, esperou = 0, 0.0
        while True:
            try:
                conn = _upstream_connection(origin_url, timeout=600)
                conn.request(self.command, path, body=body, headers=headers)
                res = conn.getresponse()
            except OSError as e:
                self._refuse(502, f"vvbuilder: {origin_url} não respondeu: {e}")
                return
            espera = espera_429(tentativa, res.getheader("Retry-After"), esperou) if res.status == 429 and job is not None \
                and ritmo(provider) > 0 else None
            if espera is None:
                break
            res.read()
            conn.close()
            tentativa, esperou = tentativa + 1, esperou + espera
            print(f"[gateway] {provider}: 429 do provedor; o pedido se repete em {espera:.0f} s ({tentativa} de "
                  f"{len(ESPERAS_429)}), e os outros pedidos deste worker esperam junto", flush=True)
            pausar(provider, espera)
            esperar_vez(provider)
        if provider and res.status != 429:
            limites.da_resposta(provider, res.status, res.getheaders())  # a janela do plano e o reset (limites.py)
        corpo_429 = bytearray()
        self.send_response(res.status, res.reason)
        for k, v in res.getheaders():
            if k.lower() not in HOP:
                self.send_header(k, v)
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        captura = medidor.Captura() if medidor.ligado(job) else None
        try:
            while True:
                chunk = res.read1(65536) if hasattr(res, "read1") else res.read(65536)
                if not chunk:
                    break
                if captura is not None:
                    captura.add(chunk)
                if res.status == 429 and len(corpo_429) < 8192:
                    corpo_429 += chunk[:8192 - len(corpo_429)]
                self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
        except OSError:
            self.close_connection = True
        finally:
            conn.close()
            if provider and res.status == 429:
                limites.da_resposta(provider, 429, res.getheaders(), corpo_429.decode("utf-8", "replace"))
            if captura is not None and job is not None:
                medidor.registrar(job, captura, res.getheader("Content-Type") or "", res.getheader("Content-Encoding") or "")

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = _forward


def _chamar_provedor(provider: str, path: str, headers: dict, body: dict, job: int | None = None) -> tuple[int, object]:
    """Um pedido do próprio portão a um provedor (a visão), com a chave real do worker para o job."""
    # Na Anthropic, só a chave de API (o token do Claude Code é da CLI, não de chamadas avulsas).
    e = escopo(job)
    key = agent_keys.chave("ANTHROPIC_API_KEY", e.get("conta"), e.get("cliente"), e.get("so_propria", False)) if provider == "anthropic" \
        else real_key(provider, job) if provider in PROVIDERS else None
    if not key:
        return 502, f"o worker não tem chave de API de {provider}"
    headers = {**headers, "Content-Type": "application/json"}
    if provider == "anthropic":
        headers["x-api-key"] = key
    else:
        headers["Authorization"] = f"Bearer {key}"
    # A visão na NVIDIA divide a chave e o limite por minuto com os agentes: entra na mesma fila (esperar_vez) e, no 429,
    # pausa o provedor e repete, como o pedido das CLIs.
    tentativa, esperou = 0, 0.0
    while True:
        esperar_vez(provider)
        try:
            conn = _upstream_connection(origin(provider), timeout=120)
            conn.request("POST", path, body=json.dumps(body).encode(), headers=headers)
            res = conn.getresponse()
            raw = res.read()
            conn.close()
        except OSError as e:
            return 502, str(e)
        if res.status != 429 or ritmo(provider) <= 0 or (espera := espera_429(tentativa, res.getheader("Retry-After"), esperou)) is None:
            break
        pausar(provider, espera)
        tentativa, esperou = tentativa + 1, esperou + espera
    try:
        return res.status, json.loads(raw)
    except ValueError:
        return res.status, raw[:300].decode("utf-8", "replace")


def _pedir_bruto(url: str, metodo: str, headers: dict, body: bytes | None, timeout: float) -> tuple[int, str, bytes]:
    """Um pedido do próprio portão a um endereço https completo (o áudio), com os cabeçalhos que quem chama montou (a chave
    vai neles, nunca na URL). (status, content-type, bytes)."""
    u = urllib.parse.urlsplit(url)
    if u.scheme != "https" or not u.hostname:
        raise OSError("só https")
    conn = _upstream_connection(f"https://{u.netloc}", timeout=timeout)
    caminho = (u.path or "/") + (f"?{u.query}" if u.query else "")
    conn.request(metodo, caminho, body=body, headers=headers)
    res = conn.getresponse()
    raw = res.read()
    conn.close()
    return res.status, res.getheader("Content-Type") or "", raw


def _tunnel(host: str, port: int) -> socket.socket:
    """Conexão TCP até o host, passando pelo proxy da própria máquina quando há um (HTTPS_PROXY)."""
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    if proxy and not _no_proxy(host):
        p = urllib.parse.urlsplit(proxy)
        s = socket.create_connection((p.hostname, p.port or 3128), timeout=30)
        auth = ""
        if p.username:
            import base64
            cred = base64.b64encode(f"{urllib.parse.unquote(p.username)}:{urllib.parse.unquote(p.password or '')}".encode()).decode()
            auth = f"Proxy-Authorization: Basic {cred}\r\n"
        s.sendall(f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n{auth}\r\n".encode())
        head = b""
        while b"\r\n\r\n" not in head:
            data = s.recv(4096)
            if not data:
                raise OSError("proxy fechou a conexão")
            head += data
        if b" 200 " not in head.split(b"\r\n", 1)[0]:
            raise OSError(head.split(b"\r\n", 1)[0].decode(errors="replace"))
        s.settimeout(None)
        return s
    s = socket.create_connection((host, port), timeout=30)
    s.settimeout(None)
    return s


def _pipe(a: socket.socket, b: socket.socket) -> None:
    try:
        while True:
            ready, _, _ = select.select([a, b], [], [], 300)
            if not ready:
                return
            for s in ready:
                data = s.recv(65536)
                if not data:
                    return
                (b if s is a else a).sendall(data)
    except OSError:
        pass
    finally:
        b.close()


def start(port: int = PORT) -> ThreadingHTTPServer:
    """Sobe o portão (uma vez por processo) em todas as interfaces: os sandboxes chegam pela rede deles."""
    global _server
    if _server is None:
        ThreadingHTTPServer.daemon_threads = True
        _server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
        threading.Thread(target=_server.serve_forever, daemon=True, name="gateway").start()
    return _server
