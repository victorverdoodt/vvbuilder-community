"""Uma conexão persistente por thread com o orquestrador, para o laço de claim das faixas (main.lane_loop).

Cada faixa pede passo a cada poucos segundos. Com o urllib, cada pedido abria uma conexão TCP (e um handshake mTLS) nova:
11 faixas no PC do Victor davam ~420 conexões por minuto, e o proxy de rede do Docker Desktop recusava algumas no caminho
(DW3, 07/12/2026: ~95 "Connection refused" por dia sem nenhum RST saindo do servidor). Aqui a conexão fica aberta e é
reaproveitada; ela é refeita quando ficou parada mais que OCIOSA_S (o uvicorn fecha a parada há 5 s), quando o certificado
da máquina foi renovado (outro contexto TLS) ou quando o servidor a fechou.

Só para pedidos que podem ser repetidos: se a conexão reaproveitada já estava fechada pelo servidor, o pedido é
reenviado uma vez numa conexão nova."""

from __future__ import annotations

import http.client
import json
import ssl
import threading
import time
import urllib.parse
from typing import Any

from .util import HttpError

OCIOSA_S = 4.0
# O OpenSSL 3.5 oferece por padrão, no TLS 1.3, a troca de chaves híbrida pós-quântica X25519MLKEM768. Com ele dos dois
# lados, o canal mTLS resiste a quem grava o tráfego hoje para decifrar quando houver computador quântico. A imagem do
# worker sobre o Debian trixie traz o 3.5; a de bookworm trazia o 3.0, só clássico (scripts/pq-check.mjs --python mede).
HIBRIDO_DESDE = (3, 5)


def tls_local(versao: str = ssl.OPENSSL_VERSION, info: tuple = ssl.OPENSSL_VERSION_INFO) -> dict:
    """O OpenSSL do Python desta máquina e se ele oferece o grupo híbrido (vai no heartbeat; o painel mostra)."""
    return {"openssl": versao, "hibrido": versao.startswith("OpenSSL ") and tuple(info[:2]) >= HIBRIDO_DESDE}

_local = threading.local()


def _abrir(partes: urllib.parse.SplitResult, timeout: float, context: ssl.SSLContext | None) -> http.client.HTTPConnection:
    if partes.scheme == "https":
        return http.client.HTTPSConnection(partes.hostname, partes.port or 443, timeout=timeout, context=context)
    return http.client.HTTPConnection(partes.hostname, partes.port or 80, timeout=timeout)


def fechar() -> None:
    """Fecha a conexão desta thread (a próxima chamada abre outra)."""
    atual = getattr(_local, "conexao", None)
    _local.conexao = None
    if atual:
        atual[1].close()


def pedir_json(method: str, url: str, body: Any = None, headers: dict[str, str] | None = None, timeout: float = 30,
               context: ssl.SSLContext | None = None) -> Any:
    """O mesmo contrato de util.http_json (JSON de volta, None no 204 ou corpo vazio, HttpError no status >= 400), numa
    conexão reaproveitada. Falha de rede sai como OSError, como no urllib."""
    partes = urllib.parse.urlsplit(url)
    chave = (partes.scheme, partes.hostname, partes.port, id(context))
    atual = getattr(_local, "conexao", None)
    if atual and (atual[0] != chave or time.monotonic() - atual[2] > OCIOSA_S):
        fechar()
        atual = None
    reaproveitada = atual is not None
    conn = atual[1] if atual else _abrir(partes, timeout, context)
    data = json.dumps(body).encode() if body is not None else None
    h = {"Accept": "application/json", **(headers or {})}
    if data is not None:
        h["Content-Type"] = "application/json"
    caminho = partes.path + (f"?{partes.query}" if partes.query else "")
    try:
        if reaproveitada and conn.sock is not None:
            conn.sock.settimeout(timeout)
        conn.request(method, caminho, body=data, headers=h)
        res = conn.getresponse()
        raw = res.read()
    except (OSError, http.client.HTTPException) as e:
        _local.conexao = None
        conn.close()
        # O servidor fechou a conexão parada antes de ler o pedido: vai de novo, numa conexão nova.
        if reaproveitada and isinstance(e, (http.client.RemoteDisconnected, BrokenPipeError, ConnectionResetError)):
            return pedir_json(method, url, body, headers, timeout, context)
        if isinstance(e, OSError):
            raise
        raise ConnectionError(f"{e.__class__.__name__}: {e}") from e
    if res.will_close:
        _local.conexao = None
        conn.close()
    else:
        _local.conexao = (chave, conn, time.monotonic())
    if res.status >= 400:
        raise HttpError(res.status, raw.decode(errors="replace"), url)
    texto = raw.decode() if res.status != 204 else ""
    return json.loads(texto) if texto else None
