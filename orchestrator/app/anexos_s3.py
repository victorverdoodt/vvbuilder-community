"""Os bytes dos anexos do canal (canal.py) num bucket S3: o object storage do VVCloud, que fala S3, ou qualquer outro.

Configurado no painel (PUT /api/anexos/armazenamento: endereço, bucket e a chave do bucket), o canal grava e lê lá
(`<sha256[:2]>/<sha256>`); sem ele, no volume do orquestrador. O bucket do VVCloud traz o que o volume não tem: a
camada externa, o ciclo de vida (a retenção) e o backup dele. A chave fica cifrada no banco como as das conexões
(VVBUILDER_SECRET_KEY) e nunca volta pela API.

Só o que o canal usa (PUT, GET, HEAD e DELETE de um objeto), assinado com SigV4 por cabeçalho e o endereço por caminho
(https://s3.dominio/bucket/chave), sem dependência nova.
"""

from __future__ import annotations

import datetime
import hashlib
import hmac
import time
import urllib.error
import urllib.parse
import urllib.request

from . import db, github

KIND = "anexos"
REGIAO = "us-east-1"
TIMEOUT_S = 300
CACHE_S = 30


_cache: dict = {"em": 0.0, "cfg": None}


def config() -> dict | None:
    """{url, bucket, access_key, secret_key} da conexão "anexos" (o segredo cifrado no banco), ou None: o volume."""
    if time.monotonic() - _cache["em"] < CACHE_S:
        return _cache["cfg"]
    row = db.one("SELECT config, secret FROM connections WHERE kind = %s ORDER BY id DESC LIMIT 1", KIND)
    cfg = {**row["config"], **github.unseal(row["secret"])} if row else None
    _cache.update(em=time.monotonic(), cfg=cfg)
    return cfg


def esquecer() -> None:
    _cache.update(em=0.0, cfg=None)


def configurado() -> bool:
    return config() is not None


def _h(chave: bytes, texto: str) -> bytes:
    return hmac.new(chave, texto.encode(), hashlib.sha256).digest()


def assinar(metodo: str, url: str, cabecalhos: dict[str, str], payload_sha: str, acesso: str, segredo: str,
            agora: datetime.datetime, regiao: str = REGIAO) -> dict[str, str]:
    """Os cabeçalhos do pedido com a assinatura SigV4 (Authorization, x-amz-date, x-amz-content-sha256)."""
    partes = urllib.parse.urlsplit(url)
    data, instante = agora.strftime("%Y%m%d"), agora.strftime("%Y%m%dT%H%M%SZ")
    todos = {**{k.lower(): v.strip() for k, v in cabecalhos.items()}, "host": partes.netloc,
             "x-amz-content-sha256": payload_sha, "x-amz-date": instante}
    assinados = ";".join(sorted(todos))
    query = "&".join(f"{urllib.parse.quote(k, safe='-_.~')}={urllib.parse.quote(v, safe='-_.~')}"
                     for k, v in sorted(urllib.parse.parse_qsl(partes.query, keep_blank_values=True)))
    canonico = "\n".join([metodo, urllib.parse.quote(partes.path or "/", safe="/-_.~"), query,
                          "".join(f"{k}:{todos[k]}\n" for k in sorted(todos)), assinados, payload_sha])
    escopo = f"{data}/{regiao}/s3/aws4_request"
    texto = "\n".join(["AWS4-HMAC-SHA256", instante, escopo, hashlib.sha256(canonico.encode()).hexdigest()])
    chave = _h(_h(_h(_h(("AWS4" + segredo).encode(), data), regiao), "s3"), "aws4_request")
    assinatura = hmac.new(chave, texto.encode(), hashlib.sha256).hexdigest()
    return {**{k: v for k, v in todos.items() if k != "host"},
            "authorization": f"AWS4-HMAC-SHA256 Credential={acesso}/{escopo}, SignedHeaders={assinados}, Signature={assinatura}"}


def _pedido(metodo: str, chave: str, corpo: bytes = b"", tipo: str | None = None, cfg: dict | None = None) -> bytes | None:
    cfg = cfg or config() or {}
    url = f"{cfg['url'].rstrip('/')}/{cfg['bucket']}/{chave}"
    cabecalhos = {"content-type": tipo} if tipo else {}
    assinados = assinar(metodo, url, cabecalhos, hashlib.sha256(corpo).hexdigest(), cfg["access_key"], cfg["secret_key"],
                        datetime.datetime.now(datetime.timezone.utc))
    req = urllib.request.Request(url, data=corpo if metodo == "PUT" else None, method=metodo, headers=assinados)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as res:
            return res.read()
    except urllib.error.HTTPError as erro:
        if erro.code == 404:
            return None
        raise OSError(f"S3 dos anexos: {metodo} {chave[:20]} respondeu {erro.code}: {erro.read()[:300]!r}") from None


def existe(chave: str) -> bool:
    return _pedido("HEAD", chave) is not None


def gravar(chave: str, conteudo: bytes, tipo: str) -> None:
    _pedido("PUT", chave, conteudo, tipo)


def ler(chave: str) -> bytes | None:
    return _pedido("GET", chave)


def apagar(chave: str) -> None:
    """A retenção do canal (canal_retencao.py) solta os bytes; o objeto que já não existe não é erro."""
    _pedido("DELETE", chave)
