"""O processo principal do sandbox do job (sandbox.py): segura o contêiner de pé e abre os encaminhamentos de
VVBUILDER_SANDBOX_FORWARD ("8080=tenant-net:8080,8180=tenant-net:8180"). O Control Plane e o IdP do tenant ficam no
mesmo endereço de sempre (localhost), que é o emissor dos tokens e o único http que o módulo Enterprise aceita.
Os passos entram com docker exec (inside.py)."""

from __future__ import annotations

import os
import select
import signal
import socket
import sys
import threading


def pipe(a: socket.socket, b: socket.socket) -> None:
    try:
        while True:
            ready, _, _ = select.select([a, b], [], [], 600)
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
        a.close()
        b.close()


def forward(port: int, host: str, target: int) -> None:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", port))
    srv.listen(64)
    while True:
        conn, _ = srv.accept()
        try:
            up = socket.create_connection((host, target), timeout=10)
            up.settimeout(None)
        except OSError as e:
            print(f"[sandbox] {host}:{target} não respondeu: {e}", file=sys.stderr, flush=True)
            conn.close()
            continue
        threading.Thread(target=pipe, args=(conn, up), daemon=True).start()


def main() -> None:
    for rule in filter(None, (r.strip() for r in os.environ.get("VVBUILDER_SANDBOX_FORWARD", "").split(","))):
        local, _, remote = rule.partition("=")
        host, _, port = remote.rpartition(":")
        threading.Thread(target=forward, args=(int(local), host, int(port)), daemon=True).start()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    threading.Event().wait()


if __name__ == "__main__":
    main()
