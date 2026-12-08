"""A ponte do tenant numa máquina pareada: o Control Plane do servidor no localhost:8080 da máquina.

O Control Plane fica na rede do servidor. Com TENANT_PONTE (configuração que vem do orquestrador, machines.profile),
o worker abre aqui um HTTP que repassa cada pedido ao orquestrador pelo canal mTLS (/api/worker/tenant/cp), e o
orquestrador leva ao Control Plane. O worker, o MCP do VVPost e os sandboxes (pelo encaminhamento de
VVBUILDER_SANDBOX_FORWARD) usam http://localhost:8080 como no servidor: o mesmo endereço que o módulo Enterprise
aceita em http. A ponte não põe credencial nenhuma: o pedido vai com o access token que quem chamou mandou, e o
Control Plane confere.
"""

from __future__ import annotations

import http.client
import os
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import machine

PORT = int(os.environ.get("VVBUILDER_TENANT_PONTE_PORT") or "8080")
REPASSA = ("authorization", "content-type", "accept")
_server: ThreadingHTTPServer | None = None


def ligada() -> bool:
    return (os.environ.get("TENANT_PONTE") or "").lower() == "true"


def destino() -> str:
    return (os.environ.get("ORCHESTRATOR_URL") or "").rstrip("/") + "/api/worker/tenant/cp"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "vvbuilder-ponte"

    def log_message(self, fmt: str, *args) -> None:
        pass

    def _responder(self, status: int, corpo: bytes, tipo: str | None) -> None:
        self.send_response(status)
        if tipo:
            self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(corpo)

    def _repassar(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        corpo = self.rfile.read(length) if length else None
        u = urllib.parse.urlsplit(destino())
        headers = {k: v for k, v in self.headers.items() if k.lower() in REPASSA}
        try:
            conn = http.client.HTTPSConnection(u.hostname, u.port or 443, timeout=120, context=machine.context()) \
                if u.scheme == "https" else http.client.HTTPConnection(u.hostname, u.port or 80, timeout=120)
            try:
                conn.request(self.command, u.path + self.path, body=corpo, headers=headers)
                res = conn.getresponse()
                self._responder(res.status, res.read(), res.getheader("Content-Type"))
            finally:
                conn.close()
        except OSError as e:
            self._responder(502, f"vvbuilder: o orquestrador não respondeu pela ponte do tenant: {e}\n".encode(), "text/plain; charset=utf-8")

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = _repassar


def start(port: int = PORT) -> ThreadingHTTPServer | None:
    """Abre a ponte (uma vez). Em todas as interfaces do contêiner: o sandbox do job chega por ela na rede do job."""
    global _server
    if _server is None:
        _server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
        _server.daemon_threads = True
        threading.Thread(target=_server.serve_forever, daemon=True, name="ponte-tenant").start()
    return _server


def forward() -> str:
    """O encaminhamento do sandbox: o localhost:8080 dele vai à ponte, no contêiner do worker."""
    regras = os.environ.get("VVBUILDER_SANDBOX_FORWARD", "")
    host = os.environ.get("VVBUILDER_SANDBOX_GATEWAY_HOST", "")
    if not ligada() or not host or any(r.strip().startswith(f"{PORT}=") for r in regras.split(",")):
        return regras
    return ",".join(filter(None, [regras, f"{PORT}={host}:{PORT}"]))
