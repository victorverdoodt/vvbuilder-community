"""O servidor do serviço do projeto (servico_projeto.py o sobe e derruba): roda no contêiner, sem rota para fora.

Ele só confere a chave, mantém a ponte dos MCPs que o núcleo pôs no serviço (ponte_mcp.py) e passa cada rota ao módulo
da extensão que a registrou. Os módulos vêm em SERVICO_MODULOS (separados por vírgula, achados pelo PYTHONPATH que o
worker monta com as pastas dos kits); cada um tem

    ROTAS = {"rota": atender(pedido, largou) -> dict}   largou(): o cliente desistiu (o pedido pode parar)
    estado() -> dict                                    opcional, entra no GET /estado

ValueError vira 400, com a mensagem; o resto, 500. A configuração das extensões chega em SERVICO_CONFIG
({nome da extensão: config}), e cada módulo lê a sua.

    GET  /estado
    POST /mcp/registrar  {"token", "servidores"}   os MCPs do job, abertos pela ponte na porta seguinte
    POST /mcp/remover    {"token"}
    POST /<rota>         a rota de um módulo
"""

from __future__ import annotations

import hmac
import importlib
import json
import os
import select
import socket
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

PORTA = int(os.environ.get("SERVICO_PORTA") or "8500")
PORTA_MCP = PORTA + 1
CHAVE = os.environ.get("SERVICO_CHAVE", "")
RAIZ = os.environ.get("ORACULO_RAIZ") or "/oraculo"
PEDIDO_MAX = 256 * 1024

ROTAS: dict[str, Callable[[dict, Callable[[], bool]], dict]] = {}
ESTADOS: list[Callable[[], dict]] = []
ANFITRIAO: dict = {}
contagem = {"erros": 0}


def carregar(nomes: str) -> None:
    """Importa os módulos das extensões; o que não abre fica de fora, com a linha no log."""
    for nome in [n.strip() for n in nomes.split(",") if n.strip()]:
        try:
            m = importlib.import_module(nome)
        except Exception as e:  # noqa: BLE001 - uma extensão quebrada não derruba o serviço
            print(f"[servico] o módulo {nome} não abriu ({e})", flush=True)
            continue
        ROTAS.update(getattr(m, "ROTAS", {}) or {})
        if callable(getattr(m, "estado", None)):
            ESTADOS.append(m.estado)


class Atendente(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # o log do pedido não leva o corpo
        print(f"[servico] {self.command} {self.path} {args[1] if len(args) > 1 else ''}", flush=True)

    def _json(self, status: int, data: dict) -> None:
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _autorizado(self) -> bool:
        if CHAVE and hmac.compare_digest(self.headers.get("X-Oraculo-Chave") or "", CHAVE):
            return True
        self._json(401, {"erro": "chave do serviço inválida"})
        return False

    def _largou(self) -> bool:
        """O cliente fechou a conexão enquanto o pedido rodava (o socket fica legível e não tem nada)."""
        try:
            pronto, _, _ = select.select([self.connection], [], [], 0)
            return bool(pronto) and self.connection.recv(1, socket.MSG_PEEK) == b""
        except (OSError, ValueError):
            return True

    def do_GET(self) -> None:
        if not self._autorizado():
            return
        if self.path == "/estado":
            out = {"ok": True, "rotas": sorted(ROTAS), "erros": contagem["erros"]}
            for f in ESTADOS:
                try:
                    out.update(f())
                except Exception as e:  # noqa: BLE001
                    out.setdefault("avisos", []).append(str(e)[-200:])
            self._json(200, out)
        else:
            self._json(404, {"erro": "rota desconhecida"})

    def do_POST(self) -> None:
        if not self._autorizado():
            return
        n = int(self.headers.get("Content-Length") or 0)
        if n > PEDIDO_MAX:
            self._json(413, {"erro": "pedido grande demais"})
            return
        try:
            pedido = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(pedido, dict):
                raise ValueError("o corpo deve ser um objeto JSON")
            if self.path == "/mcp/registrar":
                if not isinstance(pedido.get("servidores"), dict) or not isinstance(pedido.get("token"), str):
                    raise ValueError("token e servidores")
                os.makedirs(os.path.join(RAIZ, "mcp"), exist_ok=True)
                ANFITRIAO["ponte"].registrar(pedido["token"], pedido["servidores"], os.path.join(RAIZ, "mcp"))
                self._json(200, {"ok": True, "porta": PORTA_MCP})
            elif self.path == "/mcp/remover":
                ANFITRIAO["ponte"].remover(str(pedido.get("token") or ""))
                self._json(200, {"ok": True})
            elif (rota := ROTAS.get(self.path.lstrip("/"))) is not None:
                self._json(200, rota(pedido, self._largou))
            else:
                self._json(404, {"erro": "rota desconhecida"})
        except (ValueError, TypeError) as e:
            self._json(400, {"erro": str(e)})
        except Exception as e:  # noqa: BLE001
            contagem["erros"] += 1
            self._json(500, {"erro": str(e)[-2000:]})


def main() -> None:
    if not CHAVE:
        sys.exit("servico: sem SERVICO_CHAVE")
    os.makedirs(os.path.join(RAIZ, "tmp"), exist_ok=True)
    carregar(os.environ.get("SERVICO_MODULOS") or "")
    from . import ponte_mcp
    ANFITRIAO["ponte"] = ponte_mcp.Ponte({}, "", RAIZ, lambda linha: print(linha, flush=True), porta=PORTA_MCP)
    srv = ThreadingHTTPServer(("0.0.0.0", PORTA), Atendente)
    srv.daemon_threads = True
    print(f"[servico] no ar na porta {PORTA} (rotas: {', '.join(sorted(ROTAS)) or 'nenhuma'})", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
