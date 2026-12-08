"""O MCP navegador (stdio): o agente sobe a aplicação do job no sandbox e a usa num Chromium do Playwright enquanto
trabalha (abrir, clicar, preencher, ler a página, tirar a tela, ver os erros do console), em vez de só ver as capturas
que os gates tiram no fim.

Roda dentro do sandbox, iniciado pela CLI do agente (mcps.CATALOGO["navegador"]), na pasta do job
(VVBUILDER_NAVEGADOR_RAIZ ou a pasta atual). subir_app usa o `app` do vvbuilder.json (manifest.py) como os gates: a
porta e os segredos gerados aqui, e a saúde no `health`; o que precisa do Postgres dos gates não sobe por aqui (o
agente sobe o banco dele pelo shell, se precisar, e abre a URL). O navegador é o navegador.mjs, um processo que fica
aberto entre as chamadas, com uma página só. Só abre endereço local: o sandbox não tem rede.

As telas ficam em .vvbuilder/navegador/ do job, fora do commit; com o MCP visao ligado, ver_frame as lê.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

from . import manifest
from .verificar_mcp import ambiente

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "navegador.mjs")
TELAS = os.path.join(".vvbuilder", "navegador")
ESPERA_S = 60
LOCAIS = ("localhost", "127.0.0.1", "0.0.0.0", "::1")

_SELETOR = {"type": "string", "description": "seletor do Playwright: css, text=Entrar, role=button[name=\"Salvar\"]"}
FERRAMENTAS = [
    {"name": "subir_app", "description": ("Sobe a aplicação do job (o app do vvbuilder.json) neste sandbox e espera a saúde. Devolve "
                                          "a URL base. Suba de novo depois de mudar o código do servidor."),
     "inputSchema": {"type": "object", "additionalProperties": False, "properties": {}}},
    {"name": "abrir", "description": "Abre um caminho da aplicação (/pacientes) ou uma URL local e devolve a página como árvore de acessibilidade.",
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["caminho"],
                     "properties": {"caminho": {"type": "string"}}}},
    {"name": "clicar", "description": "Clica no primeiro elemento do seletor e devolve a página depois.",
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["seletor"], "properties": {"seletor": _SELETOR}}},
    {"name": "preencher", "description": "Preenche um campo.",
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["seletor", "valor"],
                     "properties": {"seletor": _SELETOR, "valor": {"type": "string"}}}},
    {"name": "teclar", "description": "Aperta uma tecla (Enter, Tab, Escape) e devolve a página depois.",
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["tecla"], "properties": {"tecla": {"type": "string"}}}},
    {"name": "ler", "description": "A página (ou só o elemento do seletor) como árvore de acessibilidade, sem recarregar.",
     "inputSchema": {"type": "object", "additionalProperties": False, "properties": {"seletor": _SELETOR}}},
    {"name": "esperar", "description": "Espera um elemento aparecer (até 15 s) e devolve ele.",
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["seletor"], "properties": {"seletor": _SELETOR}}},
    {"name": "tela", "description": "Salva a tela (a página inteira ou um elemento) como PNG na pasta do job e devolve o caminho.",
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["nome"],
                     "properties": {"nome": {"type": "string", "description": "nome do arquivo, sem extensão"}, "seletor": _SELETOR}}},
    {"name": "avisos", "description": "Os erros do console, os erros da página e as requests que falharam (ou deram 4xx/5xx) desde a última chamada.",
     "inputSchema": {"type": "object", "additionalProperties": False, "properties": {}}},
]


class Navegador:
    def __init__(self, raiz: str):
        self.raiz = raiz
        self.base: str | None = None
        self.app: subprocess.Popen | None = None
        self.app_log: list[str] = []
        self.node: subprocess.Popen | None = None
        self.respostas: queue.Queue[str | None] = queue.Queue()
        self.seq = 0

    # A aplicação

    def subir(self) -> str:
        try:
            spec = manifest.load(self.raiz)
        except manifest.ManifestError as e:
            raise ValueError(str(e)) from None
        if spec.app is None:
            raise ValueError(f"o {manifest.FILE} não declara app: não há aplicação para subir; use abrir com uma URL ou um arquivo")
        if spec.services:
            raise ValueError(f"a aplicação precisa de {', '.join(spec.services)}, que só os gates sobem: suba o que faltar pelo "
                             "shell e use abrir com a URL local")
        self.parar()
        porta = _porta()
        ctx = manifest.Context(porta)
        try:
            cmd, env = ctx.command(spec.app), ctx.env(spec.app)
        except manifest.ManifestError as e:
            raise ValueError(str(e)) from None
        self.app_log = []
        self.app = subprocess.Popen(cmd, cwd=self.raiz, env={**ambiente(), **env}, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, errors="replace", start_new_session=True)
        threading.Thread(target=self._ler_app, daemon=True).start()
        base = f"http://127.0.0.1:{porta}"
        if not _saude(base + spec.health, lambda: self.app is not None and self.app.poll() is None, spec.start_timeout):
            fim = "\n".join(self.app_log[-30:])
            self.parar()
            raise ValueError(f"a aplicação não respondeu em {spec.health} em {spec.start_timeout} s:\n```\n{fim}\n```")
        self.base = base
        return f"a aplicação está no ar em {base} (saúde em {spec.health})"

    def _ler_app(self) -> None:
        for linha in self.app.stdout if self.app and self.app.stdout else []:
            self.app_log.append(linha.rstrip())
            del self.app_log[:-200]

    def parar(self) -> None:
        if self.app and self.app.poll() is None:
            try:
                os.killpg(self.app.pid, 15)
                self.app.wait(10)
            except (OSError, subprocess.TimeoutExpired):
                os.killpg(self.app.pid, 9)
        self.app, self.base = None, None

    # O navegador

    def pedir(self, acao: str, **campos) -> dict:
        if self.node is None or self.node.poll() is not None:
            self.node = subprocess.Popen(["node", SCRIPT], cwd=os.path.dirname(SCRIPT), env=ambiente(), stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace")
            self.node_erro: list[str] = []
            threading.Thread(target=lambda node=self.node, erro=self.node_erro: [erro.append(l.rstrip()) for l in node.stderr],
                             daemon=True).start()
            self.respostas = queue.Queue()
            threading.Thread(target=self._ler_node, args=(self.node, self.respostas), daemon=True).start()
        self.seq += 1
        self.node.stdin.write(json.dumps({"id": self.seq, "acao": acao, **campos}) + "\n")
        self.node.stdin.flush()
        fim = time.monotonic() + ESPERA_S
        while (resta := fim - time.monotonic()) > 0:
            try:
                linha = self.respostas.get(timeout=resta)
            except queue.Empty:
                break
            if linha is None:
                self.node.wait(5)
                fim_erro = "\n".join(self.node_erro[-8:])
                raise ValueError("o navegador fechou" + (f":\n```\n{fim_erro}\n```" if fim_erro else " (o Playwright está na imagem?)"))
            try:
                r = json.loads(linha)
            except ValueError:
                continue
            if r.get("id") == self.seq:
                if not r.get("ok"):
                    raise ValueError(r.get("erro") or "falhou")
                return r
        # Sem resposta, o navegador pode estar preso: o próximo pedido abre outro.
        self.node.kill()
        raise ValueError(f"o navegador não respondeu em {ESPERA_S} s")

    @staticmethod
    def _ler_node(node: subprocess.Popen, fila: queue.Queue) -> None:
        for linha in node.stdout:
            fila.put(linha)
        fila.put(None)

    def url(self, caminho: str) -> str:
        if caminho.startswith(("http://", "https://")):
            host = urllib.parse.urlsplit(caminho).hostname or ""
            if host not in LOCAIS:
                raise ValueError("só endereço local: o sandbox não tem rede")
            return caminho
        if not self.base:
            raise ValueError("a aplicação não está no ar: chame subir_app (ou passe a URL local inteira)")
        return self.base + ("" if caminho.startswith("/") else "/") + caminho


def _porta() -> int:
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _saude(url: str, vivo, timeout: int) -> bool:
    abrir = urllib.request.build_opener(urllib.request.ProxyHandler({})).open  # local, fora do proxy do portão
    fim = time.monotonic() + timeout
    while time.monotonic() < fim:
        try:
            abrir(url, timeout=2).close()
            return True
        except Exception:  # noqa: BLE001 - ainda subindo
            if not vivo():
                return False
            time.sleep(0.5)
    return False


def _pagina(r: dict) -> str:
    topo = " ".join(filter(None, [f"HTTP {r['status']}" if r.get("status") else "", r.get("url") or "",
                                  f"({r['titulo']})" if r.get("titulo") else ""]))
    return topo + (f"\n```\n{r['conteudo']}\n```" if r.get("conteudo") else "")


def chamar(nav: Navegador, nome: str, args: dict) -> str:
    if nome == "subir_app":
        return nav.subir()
    if nome == "abrir":
        return _pagina(nav.pedir("abrir", url=nav.url(str(args.get("caminho") or "/"))))
    if nome in ("clicar", "esperar", "ler"):
        return _pagina(nav.pedir(nome, seletor=args.get("seletor") or ""))
    if nome == "preencher":
        nav.pedir("preencher", seletor=args.get("seletor") or "", valor=str(args.get("valor") or ""))
        return "preenchido"
    if nome == "teclar":
        return _pagina(nav.pedir("teclar", tecla=str(args.get("tecla") or "Enter")))
    if nome == "tela":
        base = "".join(c for c in str(args.get("nome") or "tela") if c.isalnum() or c in "-_")[:60] or "tela"
        arquivo = os.path.join(os.path.realpath(nav.raiz), TELAS, base + ".png")
        nav.pedir("tela", arquivo=arquivo, seletor=args.get("seletor") or None)
        return f"tela salva em {os.path.join(TELAS, base + '.png')}"
    if nome == "avisos":
        avisos = nav.pedir("avisos").get("avisos") or []
        app = [l for l in nav.app_log[-20:] if any(p in l.lower() for p in ("error", "erro", "exception", "traceback"))]
        partes = avisos + ([f"servidor: {l}" for l in app] if app else [])
        return "\n".join(partes) or "nenhum aviso"
    raise KeyError(nome)


def responder(msg: dict, nav: Navegador) -> dict | None:
    metodo, mid = msg.get("method"), msg.get("id")
    if mid is None:
        return None
    if metodo == "initialize":
        versao = (msg.get("params") or {}).get("protocolVersion") or "2025-06-18"
        res = {"protocolVersion": versao, "capabilities": {"tools": {}}, "serverInfo": {"name": "navegador", "version": "1"}}
    elif metodo == "tools/list":
        res = {"tools": FERRAMENTAS}
    elif metodo == "tools/call":
        p = msg.get("params") or {}
        if p.get("name") not in {f["name"] for f in FERRAMENTAS}:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"ferramenta desconhecida: {p.get('name')}"}}
        try:
            res = {"content": [{"type": "text", "text": chamar(nav, p["name"], p.get("arguments") or {})}]}
        except (ValueError, OSError) as e:
            res = {"content": [{"type": "text", "text": f"{p.get('name')}: {e}"}], "isError": True}
    elif metodo == "ping":
        res = {}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"método desconhecido: {metodo}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": res}


def main() -> None:
    nav = Navegador(os.environ.get("VVBUILDER_NAVEGADOR_RAIZ") or os.getcwd())
    try:
        for linha in sys.stdin:
            if not linha.strip():
                continue
            try:
                msg = json.loads(linha)
            except ValueError:
                continue
            if isinstance(msg, dict) and (resposta := responder(msg, nav)) is not None:
                sys.stdout.write(json.dumps(resposta) + "\n")
                sys.stdout.flush()
    finally:
        nav.parar()
        if nav.node and nav.node.poll() is None:
            nav.node.kill()


if __name__ == "__main__":
    main()
