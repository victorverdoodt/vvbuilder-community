"""Pareamento da máquina: instalado pelo comando de um código (VVBUILDER_URL + VVBUILDER_PAIRING), o
worker gera uma chave (P-256) e manda o CSR; o orquestrador devolve o certificado de cliente e a CA, e daí
em diante tudo vai pelo canal mTLS (o certificado se renova sozinho antes de vencer). O worker também gera
um par X25519 e recebe de um worker que já roda as credenciais dos agentes cifradas para essa chave.
Tudo fica em /data (machine.json e machine/*.pem, no volume do worker).

Sem VVBUILDER_URL é o worker do Compose: usa ORCHESTRATOR_URL, WORKER_TOKEN e o .env, como antes.
"""

from __future__ import annotations

import json
import os
import ssl
import platform
import socket
import subprocess
import time

from .util import HttpError, http_json

DATA = os.environ.get("WORKER_DATA", "/data")
STATE = os.path.join(DATA, "machine.json")
TLS = os.path.join(DATA, "machine")
RENEW_BEFORE_S = 10 * 86400
_context: tuple[float, ssl.SSLContext] | None = None
SEAL = os.path.join(os.path.dirname(__file__), "seal.mjs")
# O que um worker passa para outro: as credenciais dos agentes. O tenant não vai: o segredo do client fica no servidor
# e a máquina pede ao orquestrador um access token curto (tenant.pelo_orquestrador). Endereços vêm do orquestrador.
SHARED = ["ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "OPENAI_API_KEY", "CODEX_API_KEY", "GEMINI_API_KEY",
          "OPENROUTER_API_KEY", "GOOGLE_GENERATIVE_AI_API_KEY", "DEEPSEEK_API_KEY", "OPENCODE_API_KEY", "NVIDIA_API_KEY",
          "OPENCODE_MODEL", "DEMO_API_TOKEN"]


def seal(cmd: str, payload: dict) -> dict:
    out = subprocess.run(["node", SEAL, cmd], input=json.dumps(payload), capture_output=True, text=True, timeout=30)
    if out.returncode != 0:
        raise RuntimeError(f"seal.mjs {cmd}: {out.stderr.strip()[-300:]}")
    return json.loads(out.stdout)


def _keypair() -> tuple[str, str]:
    """Chave P-256 nova e o CSR (CN qualquer: o orquestrador põe o nome da máquina). Devolve (chave, csr)."""
    key = subprocess.run(["openssl", "genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256"], capture_output=True, text=True, check=True).stdout
    csr = subprocess.run(["openssl", "req", "-new", "-key", "/dev/stdin", "-subj", "/CN=vvbuilder-worker"], input=key, capture_output=True, text=True, check=True).stdout
    return key, csr


def _write(name: str, content: str) -> None:
    os.makedirs(TLS, mode=0o700, exist_ok=True)
    tmp = os.path.join(TLS, name + ".tmp")
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        f.write(content)
    os.replace(tmp, os.path.join(TLS, name))


def context() -> ssl.SSLContext:
    """TLS do canal com o orquestrador: só confia na CA do VVBuilder e apresenta o certificado da máquina
    (relido quando o arquivo muda, depois de uma renovação)."""
    global _context
    mtime = os.path.getmtime(os.path.join(TLS, "cert.pem"))
    if _context is None or _context[0] != mtime:
        ctx = ssl.create_default_context(cafile=os.path.join(TLS, "ca.pem"))
        # O Python 3.13 (Debian trixie) liga o X509_STRICT no contexto padrão, que exige o identificador de chave na CA
        # e nos certificados. A CA dos orquestradores de antes da v0.18.1 não o tem: sem isto, a máquina não confia mais no
        # servidor. A confiança continua só na CA do VVBuilder; a CA nova (pki.py) já sai com os identificadores.
        ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(os.path.join(TLS, "cert.pem"), os.path.join(TLS, "key.pem"))
        _context = (mtime, ctx)
    return _context[1]


def installed() -> bool:
    return bool(os.environ.get("VVBUILDER_URL")) and os.path.exists(os.path.join(TLS, "cert.pem"))


def renew_if_needed(post) -> bool:
    """Renova o certificado quando faltam menos de 10 dias (chave nova; o anterior deixa de valer)."""
    cert = os.path.join(TLS, "cert.pem")
    if subprocess.run(["openssl", "x509", "-checkend", str(RENEW_BEFORE_S), "-noout", "-in", cert], capture_output=True).returncode == 0:
        return False
    key, csr = _keypair()
    got = post("/cert", {"csr": csr})
    _write("ca.pem", got["ca"])
    _write("key.pem", key)
    _write("cert.pem", got["cert"])  # por último: a mudança dele faz o context() recarregar
    print("[machine] certificado renovado", flush=True)
    return True


def _save(state: dict) -> None:
    tmp = STATE + ".tmp"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        json.dump(state, f)
    os.replace(tmp, STATE)


def _retry(what: str, fn):
    delay = 2
    while True:
        try:
            return fn()
        except HttpError as e:
            if e.status in (401, 403, 422):
                raise
            print(f"[machine] {what}: {e}; tentando de novo em {delay}s", flush=True)
        except OSError as e:
            print(f"[machine] {what}: orquestrador indisponível ({e}); tentando de novo em {delay}s", flush=True)
        time.sleep(delay)
        delay = min(delay * 2, 30)


def setup() -> None:
    """Prepara o ambiente do processo antes do worker subir (só no modo instalado)."""
    url = os.environ.get("VVBUILDER_URL", "").rstrip("/")
    if not url:
        return
    state = json.load(open(STATE, encoding="utf-8")) if os.path.exists(STATE) else None
    if state is not None and not os.path.exists(os.path.join(TLS, "cert.pem")):
        raise SystemExit("Pareamento antigo (sem certificado): gere um código no painel e rode o comando de instalação de novo.")
    if state is None:
        code = os.environ.get("VVBUILDER_PAIRING", "").strip()
        if not code:
            raise SystemExit("Máquina sem pareamento: rode o comando de instalação com um código gerado no painel (Máquinas → Adicionar).")
        keys = seal("keygen", {})
        tls_key, csr = _keypair()
        name = os.environ.get("WORKER_NAME") or socket.gethostname()
        host = {"hostname": socket.gethostname(), "os": platform.platform(), "cpus": os.cpu_count()}
        got = _retry("pareamento", lambda: http_json("POST", f"{url}/api/worker/enroll",
                                                     {"code": code, "name": name, "public_key": keys["publicKey"],
                                                      **({"public_key_pq": keys["publicKeyPq"]} if keys.get("publicKeyPq") else {}),
                                                      "csr": csr, "host": host}, timeout=30))
        _write("key.pem", tls_key)
        _write("cert.pem", got["cert"])
        _write("ca.pem", got["ca"])
        state = {"name": got["name"], "mtls_url": got["mtls_url"], **keys, "credentials": None}
        _save(state)
        print(f"[machine] pareada como {state['name']}; canal mTLS {state['mtls_url']}", flush=True)
    os.environ["WORKER_NAME"] = state["name"]
    os.environ["ORCHESTRATOR_URL"] = state["mtls_url"]
    os.environ.pop("WORKER_TOKEN", None)
    cfg = _retry("configuração", lambda: _get("/api/worker/config", state))
    if cfg.get("credentials"):
        state["credentials"] = cfg["credentials"]  # continua cifrado no disco, aberto só em memória
        _save(state)
        _retry("confirmação", lambda: _post("/api/worker/config/received", {}, state))
        print(f"[machine] credenciais dos agentes recebidas de {cfg.get('from')}", flush=True)
    apply(cfg.get("env") or {}, state)


def _get(path: str, state: dict):
    return http_json("GET", f"{state['mtls_url']}{path}", context=context())


def _post(path: str, body: dict, state: dict):
    return http_json("POST", f"{state['mtls_url']}{path}", body, context=context())


def apply(profile: dict, state: dict) -> None:
    # Prioridade: variável posta no contêiner > configuração do orquestrador > credenciais recebidas.
    explicit = set(os.environ)
    for k, v in profile.items():
        if k not in explicit:
            os.environ[k] = v
    if state.get("credentials"):
        for k, v in seal("open", {"privateKey": state["privateKey"], "privateKeyPq": state.get("privateKeyPq"), "sealed": state["credentials"]}).items():
            if k in SHARED and k not in explicit:
                os.environ[k] = v


def waiting_credentials() -> bool:
    """Máquina instalada que ainda não recebeu credenciais: tenta de novo a cada heartbeat."""
    if not os.environ.get("VVBUILDER_URL") or not os.path.exists(STATE):
        return False
    return json.load(open(STATE, encoding="utf-8")).get("credentials") is None


def refresh_credentials() -> bool:
    state = json.load(open(STATE, encoding="utf-8"))
    cfg = _get("/api/worker/config", state)
    if not cfg.get("credentials"):
        return False
    state["credentials"] = cfg["credentials"]
    _save(state)
    _post("/api/worker/config/received", {}, state)
    apply({}, state)
    print(f"[machine] credenciais dos agentes recebidas de {cfg.get('from')}", flush=True)
    return True


def give(handoffs: list[dict], send) -> None:
    """Cifra as credenciais deste worker para cada máquina recém-pareada (o orquestrador só repassa)."""
    plain = {k: os.environ[k] for k in SHARED if os.environ.get(k)}
    for h in handoffs:
        try:
            send(h["name"], seal("seal", {"publicKey": h["public_key"], "publicKeyPq": h.get("public_key_pq"), "plain": plain}))
            print(f"[machine] credenciais cifradas para {h['name']} ({len(plain)} chaves)", flush=True)
        except Exception as e:
            print(f"[machine] não consegui passar as credenciais para {h['name']}: {e}", flush=True)
