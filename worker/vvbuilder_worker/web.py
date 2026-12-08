"""A leitura da web pelo portão, segura e sem ninguém liberar: o agente lê páginas e busca na internet sem o sandbox ganhar
saída. É o mecanismo "web" (desligado por padrão, braço "web" da campanha); o MCP web (web_mcp.py) chama a rota
/web/<token do job> do portão (gateway.py), que faz o pedido daqui, com as regras:

    só GET, sem cookie, sem cabeçalho de autenticação e sem corpo
    http ou https; o nome resolve só para endereços públicos (nada de rede interna, loopback, link-local, metadados da
    nuvem), e a conexão vai ao endereço conferido (o DNS não troca depois da conferência); cada redirecionamento é
    conferido de novo, até REDIRECIONAMENTOS
    a URL que carrega uma chave do worker ou o token do job é recusada: a leitura não serve para vazar segredo
    até MAX_BYTES baixados; HTML vira texto (sem script e estilo), cortado em MAX_CHARS com o aviso
    cada URL fica no registro do job (lidas), e o resultado do passo traz a lista

A busca (buscar) usa a página HTML do DuckDuckGo, sem chave, pelo mesmo caminho.
"""

from __future__ import annotations

import html
import http.client
import ipaddress
import re
import socket
import ssl
import threading
import time
import urllib.parse
from html.parser import HTMLParser
from typing import Callable

MAX_BYTES = 2 * 1024 * 1024
MAX_CHARS = 20000
MAX_URL = 2048
REDIRECIONAMENTOS = 3
TIMEOUT_S = 20
AGENTE = "vvbuilder-web/1 (leitura de agente; só GET)"
BUSCA = "https://html.duckduckgo.com/html/?q="

_lidas: dict[int, list[dict]] = {}
_lock = threading.Lock()


class Recusado(ValueError):
    pass


def publico(endereco: str) -> bool:
    try:
        ip = ipaddress.ip_address(endereco.split("%", 1)[0])
    except ValueError:
        return False
    return ip.is_global and not ip.is_multicast


def resolver(host: str, porta: int, resolve: Callable = socket.getaddrinfo) -> str:
    """O endereço público do host; recusa se algum endereço dele não for público (DNS que mistura é suspeito)."""
    try:
        infos = resolve(host, porta, type=socket.SOCK_STREAM)
    except OSError as e:
        raise Recusado(f"{host} não resolve: {e}")
    enderecos = [i[4][0] for i in infos]
    if not enderecos or not all(publico(a) for a in enderecos):
        raise Recusado(f"{host} aponta para endereço que não é público")
    return enderecos[0]


def conferir(url: str, segredos: list[str]) -> urllib.parse.SplitResult:
    if len(url) > MAX_URL:
        raise Recusado("URL longa demais")
    u = urllib.parse.urlsplit(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise Recusado("só http e https")
    if u.username or u.password:
        raise Recusado("URL com usuário e senha")
    cru = urllib.parse.unquote(url)
    if any(s and len(s) >= 8 and (s in url or s in cru) for s in segredos):
        raise Recusado("a URL carrega uma chave ou o token do job")
    return u


class _Texto(HTMLParser):
    FORA = {"script", "style", "noscript", "svg", "template", "head"}
    BLOCO = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "pre", "section", "article", "table"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.partes: list[str] = []
        self.fora = 0
        self.titulo = ""
        self._no_titulo = False

    def handle_starttag(self, tag, attrs):
        if tag in self.FORA:
            self.fora += 1
        if tag == "title":
            self._no_titulo = True
        if tag in self.BLOCO:
            self.partes.append("\n")

    def handle_endtag(self, tag):
        if tag in self.FORA and self.fora:
            self.fora -= 1
        if tag == "title":
            self._no_titulo = False

    def handle_data(self, data):
        if self._no_titulo:
            self.titulo += data
        elif not self.fora:
            self.partes.append(data)


def texto_de_html(corpo: str) -> tuple[str, str]:
    p = _Texto()
    try:
        p.feed(corpo)
    except Exception:  # HTML quebrado: fica o que deu
        pass
    texto = re.sub(r"[ \t\r\f\v]+", " ", "".join(p.partes))
    texto = re.sub(r"\n\s*\n+", "\n\n", texto).strip()
    return p.titulo.strip(), texto


def _pedir(u: urllib.parse.SplitResult, resolve: Callable) -> tuple[int, dict, bytes]:
    porta = u.port or (443 if u.scheme == "https" else 80)
    ip = resolver(u.hostname, porta, resolve)
    caminho = (u.path or "/") + (f"?{u.query}" if u.query else "")
    sock = socket.create_connection((ip, porta), timeout=TIMEOUT_S)
    try:
        if u.scheme == "https":
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=u.hostname)
        conn = http.client.HTTPConnection(u.hostname, porta, timeout=TIMEOUT_S)
        conn.sock = sock
        conn.request("GET", caminho, headers={"Host": u.netloc, "User-Agent": AGENTE, "Accept": "text/html,text/plain,*/*;q=0.5",
                                             "Accept-Encoding": "identity"})
        r = conn.getresponse()
        corpo = r.read(MAX_BYTES + 1)
        return r.status, {k.lower(): v for k, v in r.getheaders()}, corpo
    finally:
        sock.close()


def ler(job: int, url: str, segredos: list[str], resolve: Callable = socket.getaddrinfo,
        pedir: Callable | None = None) -> dict:
    """A página como texto, pelas regras do módulo. Recusado vira {"erro"}; a leitura entra no registro do job."""
    pedir = pedir or _pedir
    atual, inicio = url, time.time()
    try:
        for _ in range(REDIRECIONAMENTOS + 1):
            u = conferir(atual, segredos)
            status, cab, corpo = pedir(u, resolve)
            if status in (301, 302, 303, 307, 308) and cab.get("location"):
                atual = urllib.parse.urljoin(atual, cab["location"])
                continue
            break
        else:
            raise Recusado("redirecionamentos demais")
    except Recusado as e:
        _registrar(job, url, None, str(e))
        return {"url": url, "erro": str(e)}
    except (OSError, http.client.HTTPException, ssl.SSLError) as e:
        _registrar(job, url, None, f"falhou: {e}")
        return {"url": url, "erro": f"não abriu: {e}"}
    cortado_bytes = len(corpo) > MAX_BYTES
    tipo = cab.get("content-type", "")
    bruto = corpo[:MAX_BYTES].decode(_charset(tipo), errors="replace")
    titulo, texto = texto_de_html(bruto) if "html" in tipo or bruto.lstrip()[:1] == "<" else ("", bruto)
    cortado = cortado_bytes or len(texto) > MAX_CHARS
    if len(texto) > MAX_CHARS:
        texto = texto[:MAX_CHARS] + f"\n\n[cortado: a página tem {len(texto)} caracteres; os primeiros {MAX_CHARS} acima]"
    _registrar(job, url, status, None, atual if atual != url else None, round(time.time() - inicio, 2))
    return {"url": atual, "status": status, "tipo": tipo.split(";")[0], "titulo": titulo, "texto": texto, "cortado": cortado}


def _charset(tipo: str) -> str:
    m = re.search(r"charset=([\w-]+)", tipo or "", re.I)
    return m.group(1) if m else "utf-8"


def resultados_da_busca(corpo: str, n: int = 8) -> list[dict]:
    """Os resultados da página HTML do DuckDuckGo: título, URL de destino e o trecho."""
    out = []
    blocos = re.findall(r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>(.*?)(?=<a[^>]+class="result__a"|$)', corpo, re.S)
    for href, titulo, resto in blocos:
        destino = urllib.parse.parse_qs(urllib.parse.urlsplit(html.unescape(href)).query).get("uddg", [html.unescape(href)])[0]
        trecho = re.search(r'class="result__snippet"[^>]*>(.*?)</a>', resto, re.S)
        limpa = lambda s: re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", s))).strip()  # noqa: E731
        out.append({"titulo": limpa(titulo), "url": destino, "trecho": limpa(trecho.group(1)) if trecho else ""})
        if len(out) >= n:
            break
    return out


def buscar(job: int, consulta: str, segredos: list[str], resolve: Callable = socket.getaddrinfo,
           pedir: Callable | None = None) -> dict:
    consulta = (consulta or "").strip()[:300]
    if not consulta:
        return {"erro": "consulta vazia"}
    pedir = pedir or _pedir
    url = BUSCA + urllib.parse.quote_plus(consulta)
    try:
        status, _, corpo = pedir(conferir(url, segredos), resolve)
    except Recusado as e:
        return {"consulta": consulta, "erro": str(e)}
    except (OSError, http.client.HTTPException, ssl.SSLError) as e:
        return {"consulta": consulta, "erro": f"a busca não respondeu: {e}"}
    _registrar(job, url, status, None)
    return {"consulta": consulta, "resultados": resultados_da_busca(corpo[:MAX_BYTES].decode("utf-8", errors="replace"))}


def _registrar(job: int, url: str, status: int | None, erro: str | None, final: str | None = None, s: float | None = None) -> None:
    with _lock:
        _lidas.setdefault(job, []).append({"t": round(time.time(), 1), "url": url[:300], **({"status": status} if status else {}),
                                           **({"erro": erro} if erro else {}), **({"final": final[:300]} if final else {}),
                                           **({"s": s} if s is not None else {})})
        del _lidas[job][:-200]


def lidas_desde(job: int, desde: float) -> list[dict]:
    with _lock:
        return [x for x in _lidas.get(job, []) if x["t"] >= desde]


def esquecer(job: int) -> None:
    with _lock:
        _lidas.pop(job, None)
