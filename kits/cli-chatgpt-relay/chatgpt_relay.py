#!/usr/bin/env python3
"""Relay do ChatGPT: um "agente" ACP (Agent Client Protocol) que não pensa. Ele publica o passo da esteira num hub e
executa no repositório do job o que o ChatGPT pedir pelo MCP do hub (ler, listar, buscar, escrever, trocar trecho, rodar
comando), até o ChatGPT chamar `entregar`.

Entra no worker como qualquer CLI ACP (kits/cli-chatgpt-relay/kit.json, adaptador "acp"): o acp_cliente.py do worker
sobe este programa ao lado do passo e fala JSON-RPC pela entrada e saída padrão.

Só biblioteca padrão. O hub fica em CHATGPT_RELAY_URL (a forma "direto" do kit põe o endereço e libera o host no portão).
Sem o ChatGPT responder, o relay manda um "pensamento" a cada BATIMENTO_S para o worker não dar a CLI como travada
(agente_parado.py), e o passo continua sujeito ao tempo de parede da esteira (com retomada por session/load).
"""

import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid

VERSAO = 1
ESPERA_S = 25
BATIMENTO_S = 300
SAIDA_MAX = 60_000
LEITURA_MAX = 200_000
RODAR_MAX_S = 600

_saida = threading.Lock()
cancelado = threading.Event()


def hub() -> str:
    return (os.environ.get("CHATGPT_RELAY_URL") or "http://astra-hub:8080").rstrip("/")


def _http(metodo, caminho, corpo=None, timeout=60):
    req = urllib.request.Request(hub() + caminho, data=json.dumps(corpo).encode() if corpo is not None else None,
                                 method=metodo, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        dados = r.read()
        return json.loads(dados) if dados else None


def enviar(msg):
    with _saida:
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", **msg}, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def aviso(sessao, update):
    enviar({"method": "session/update", "params": {"sessionId": sessao, "update": update}})


def texto(sessao, t, tipo="agent_message_chunk"):
    aviso(sessao, {"sessionUpdate": tipo, "content": {"type": "text", "text": t}})


# ---- os MCPs do passo (o do VVPost, o canal...): o relay é o cliente deles e repassa ao ChatGPT ----------------------

SERVIDORES = {}  # nome -> {"command", "args", "env"} vindos do session/new
_clientes = {}


class McpCliente:
    """Cliente MCP por stdio, só o necessário: initialize, tools/list e tools/call."""

    def __init__(self, cfg, raiz):
        env = {**os.environ, **{str(e.get("name")): str(e.get("value")) for e in cfg.get("env") or [] if isinstance(e, dict)}}
        self.proc = subprocess.Popen([cfg["command"], *(cfg.get("args") or [])], cwd=raiz, env=env, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
        self.n = 0
        self.pedir("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                  "clientInfo": {"name": "chatgpt-relay", "version": "0.1.0"}})
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        self.proc.stdin.flush()
        self.ferramentas = self.pedir("tools/list", {}).get("tools") or []

    def pedir(self, metodo, params):
        self.n += 1
        meu = self.n
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": meu, "method": metodo, "params": params}) + "\n")
        self.proc.stdin.flush()
        for linha in self.proc.stdout:
            try:
                msg = json.loads(linha)
            except ValueError:
                continue
            if isinstance(msg, dict) and msg.get("id") == meu and "method" not in msg:
                if "error" in msg:
                    raise RuntimeError(json.dumps(msg["error"], ensure_ascii=False)[:1000])
                return msg.get("result") or {}
        raise RuntimeError(f"o servidor MCP fechou (código {self.proc.wait()})")


def _cliente(nome, raiz):
    if nome not in SERVIDORES:
        raise ValueError(f"servidor MCP desconhecido: {nome}; os deste passo: {', '.join(SERVIDORES) or 'nenhum'}")
    if nome not in _clientes or _clientes[nome].proc.poll() is not None:
        _clientes[nome] = McpCliente(SERVIDORES[nome], raiz)
    return _clientes[nome]


def _conteudo(resultado):
    partes = []
    for c in resultado.get("content") or []:
        partes.append(str(c.get("text")) if c.get("type") == "text" else f"[{c.get('type')}]")
    if resultado.get("structuredContent") and not partes:
        partes.append(json.dumps(resultado["structuredContent"], ensure_ascii=False))
    return ("FALHOU: " if resultado.get("isError") else "") + "\n".join(partes)


# ---- as ações, executadas no repositório do job -------------------------------------------------------------------

def _dentro(raiz, caminho):
    alvo = os.path.realpath(os.path.join(raiz, caminho or "."))
    if alvo != raiz and not alvo.startswith(raiz + os.sep):
        raise ValueError("caminho fora do repositório")
    return alvo


def _corta(t, n=SAIDA_MAX):
    return t if len(t) <= n else t[:n] + f"\n[... cortado: {len(t) - n} caracteres a mais]"


def executar(raiz, acao):
    tipo, a = acao.get("tipo"), acao.get("args") or {}
    if tipo == "listar":
        alvo = _dentro(raiz, a.get("caminho"))
        itens = []
        for nome in sorted(os.listdir(alvo))[:500]:
            if nome == ".git":
                continue
            p = os.path.join(alvo, nome)
            itens.append(nome + ("/" if os.path.isdir(p) else f"  ({os.path.getsize(p)} bytes)"))
        return "\n".join(itens) or "(vazio)"
    if tipo == "ler":
        alvo = _dentro(raiz, a.get("caminho"))
        with open(alvo, encoding="utf-8", errors="replace") as f:
            linhas = f.read(LEITURA_MAX).splitlines()
        ini = max(int(a.get("de") or 1), 1)
        fim = min(int(a.get("ate") or len(linhas)), len(linhas))
        return _corta("\n".join(f"{i}\t{linhas[i - 1]}" for i in range(ini, fim + 1)) or "(arquivo vazio)")
    if tipo == "escrever":
        alvo = _dentro(raiz, a.get("caminho"))
        os.makedirs(os.path.dirname(alvo), exist_ok=True)
        with open(alvo, "w", encoding="utf-8", newline="") as f:
            f.write(str(a.get("conteudo") or ""))
        return f"gravado: {a.get('caminho')} ({os.path.getsize(alvo)} bytes)"
    if tipo == "trocar":
        alvo = _dentro(raiz, a.get("caminho"))
        with open(alvo, encoding="utf-8") as f:
            atual = f.read()
        antigo, novo = str(a.get("antigo") or ""), str(a.get("novo") or "")
        n = atual.count(antigo) if antigo else 0
        if n != 1:
            raise ValueError(f"o trecho antigo aparece {n} vez(es); ele precisa aparecer exatamente uma")
        with open(alvo, "w", encoding="utf-8", newline="") as f:
            f.write(atual.replace(antigo, novo, 1))
        return f"trocado em {a.get('caminho')}"
    if tipo == "buscar":
        r = subprocess.run(["grep", "-rIn", "--exclude-dir=.git", "-m", "50", "-e", str(a.get("padrao") or ""), "."],
                           cwd=raiz, capture_output=True, text=True, timeout=60)
        return _corta(r.stdout or "(nada encontrado)", 30_000)
    if tipo == "rodar":
        limite = min(max(int(a.get("tempo_s") or 120), 5), RODAR_MAX_S)
        try:
            r = subprocess.run(["bash", "-lc", str(a.get("comando") or "")], cwd=raiz, capture_output=True, text=True,
                               timeout=limite, stdin=subprocess.DEVNULL)
            return _corta(f"código de saída {r.returncode}\n--- saída\n{r.stdout}\n--- erros\n{r.stderr}")
        except subprocess.TimeoutExpired as e:
            return _corta(f"passou de {limite} s e foi parado\n--- saída\n{e.stdout or ''}\n--- erros\n{e.stderr or ''}")
    if tipo == "mcp_listar":
        nomes = [a["servidor"]] if a.get("servidor") else list(SERVIDORES)
        if not nomes:
            return "Este passo não tem servidores MCP."
        linhas = []
        for nome in nomes:
            try:
                c = _cliente(nome, raiz)
                linhas.append(f"## {nome}")
                linhas += [f"- {f.get('name')}: {' '.join(str(f.get('description') or '').split())[:250]}" for f in c.ferramentas]
            except Exception as e:  # noqa: BLE001
                linhas.append(f"## {nome}: não abriu ({e})")
        return _corta("\n".join(linhas), 40_000)
    if tipo == "mcp_esquema":
        c = _cliente(str(a.get("servidor") or ""), raiz)
        f = next((f for f in c.ferramentas if f.get("name") == a.get("ferramenta")), None)
        if f is None:
            raise ValueError("ferramenta desconhecida nesse servidor")
        return _corta(json.dumps({"description": f.get("description"), "inputSchema": f.get("inputSchema")}, ensure_ascii=False), 40_000)
    if tipo == "mcp_chamar":
        c = _cliente(str(a.get("servidor") or ""), raiz)
        argumentos = a.get("argumentos") or {}
        if isinstance(argumentos, str):
            argumentos = json.loads(argumentos or "{}")
        return _corta(_conteudo(c.pedir("tools/call", {"name": a.get("ferramenta"), "arguments": argumentos})))
    raise ValueError(f"ação desconhecida: {tipo}")


# ---- o turno: publica o passo e atende o ChatGPT -------------------------------------------------------------------

def turno(sessao, raiz, prompt):
    # A tarefa do hub tem o id da sessão: uma retomada (session/load) continua a mesma tarefa, com o que já foi feito.
    tarefa = _http("POST", "/relay/tarefas", {"id": sessao, "prompt": prompt, "repo": os.path.basename(raiz),
                                              "mcps": list(SERVIDORES)})["id"]
    texto(sessao, f"Passo publicado no hub como tarefa {tarefa}. Esperando o ChatGPT pegar.\n", "agent_thought_chunk")
    ultimo = time.monotonic()
    while not cancelado.is_set():
        try:
            acao = _http("GET", f"/relay/tarefas/{tarefa}/acao?espera={ESPERA_S}", timeout=ESPERA_S + 30)
        except urllib.error.HTTPError as e:
            acao = None
            if e.code == 404:  # o hub reiniciou e esqueceu a tarefa: publica de novo, com o mesmo id
                _http("POST", "/relay/tarefas", {"id": sessao, "prompt": prompt, "repo": os.path.basename(raiz),
                                                 "mcps": list(SERVIDORES)})
                texto(sessao, "o hub reiniciou; passo publicado de novo\n", "agent_thought_chunk")
            else:
                time.sleep(5)
        except (urllib.error.URLError, OSError, ValueError) as e:
            acao = None
            texto(sessao, f"o hub não respondeu ({e}); tentando de novo\n", "agent_thought_chunk")
            time.sleep(5)
        if not acao:
            if time.monotonic() - ultimo >= BATIMENTO_S:
                texto(sessao, "ainda esperando o ChatGPT\n", "agent_thought_chunk")
                ultimo = time.monotonic()
            continue
        ultimo = time.monotonic()
        if acao.get("tipo") == "entregar":
            resumo = str((acao.get("args") or {}).get("resumo") or "")
            _http("POST", f"/relay/tarefas/{tarefa}/resultado", {"acao": acao["id"], "ok": True, "saida": "entregue"})
            texto(sessao, resumo)
            return "end_turn"
        if acao.get("tipo") == "desistir":
            _http("POST", f"/relay/tarefas/{tarefa}/resultado", {"acao": acao["id"], "ok": True, "saida": "encerrado"})
            texto(sessao, "O ChatGPT desistiu do passo: " + str((acao.get("args") or {}).get("motivo") or ""))
            return "refusal"
        chamada = str(acao["id"])
        aviso(sessao, {"sessionUpdate": "tool_call", "toolCallId": chamada, "title": acao.get("tipo"), "kind":
                       "edit" if acao.get("tipo") in ("escrever", "trocar") else "execute" if acao.get("tipo") == "rodar" else "read",
                       "status": "in_progress", "rawInput": acao.get("args")})
        try:
            saida, ok = executar(raiz, acao), True
        except Exception as e:  # noqa: BLE001 - o erro volta ao ChatGPT, que decide
            saida, ok = f"erro: {e}", False
        aviso(sessao, {"sessionUpdate": "tool_call_update", "toolCallId": chamada, "status": "completed" if ok else "failed",
                       "rawOutput": saida[:2000]})
        try:
            _http("POST", f"/relay/tarefas/{tarefa}/resultado", {"acao": acao["id"], "ok": ok, "saida": saida})
        except (urllib.error.URLError, OSError) as e:
            texto(sessao, f"não consegui devolver o resultado ao hub ({e})\n", "agent_thought_chunk")
    return "cancelled"


def _guardar_mcps(lista):
    """Os servidores MCP stdio que o worker deu ao passo (session/new): o relay os abre quando o ChatGPT pede."""
    for s in lista or []:
        if isinstance(s, dict) and s.get("name") and s.get("command"):
            SERVIDORES[str(s["name"])] = {"command": s["command"], "args": list(s.get("args") or []), "env": s.get("env") or []}


def _leitor(fila):
    """Lê a entrada numa linha própria: o session/cancel chega enquanto o turno espera o ChatGPT."""
    for linha in sys.stdin:
        try:
            msg = json.loads(linha)
        except ValueError:
            continue
        if isinstance(msg, dict) and msg.get("method") == "session/cancel":
            cancelado.set()
        fila.put(msg)
    fila.put(None)


def main():
    import queue
    fila = queue.Queue()
    threading.Thread(target=_leitor, args=(fila,), daemon=True).start()
    sessoes = {}  # sessionId -> {"cwd"}
    while True:
        msg = fila.get()
        if msg is None:
            break
        if not isinstance(msg, dict):
            continue
        metodo, params, mid = msg.get("method"), msg.get("params") or {}, msg.get("id")
        if metodo == "initialize":
            enviar({"id": mid, "result": {"protocolVersion": VERSAO, "agentCapabilities": {"loadSession": True},
                                          "agentInfo": {"name": "chatgpt-relay", "version": "0.1.0"}, "authMethods": []}})
        elif metodo == "session/new":
            sid = uuid.uuid4().hex
            sessoes[sid] = {"cwd": os.path.realpath(params.get("cwd") or ".")}
            _guardar_mcps(params.get("mcpServers"))
            enviar({"id": mid, "result": {"sessionId": sid}})
        elif metodo == "session/load":
            sid = str(params.get("sessionId") or "")
            sessoes[sid] = {"cwd": os.path.realpath(params.get("cwd") or ".")}
            _guardar_mcps(params.get("mcpServers"))
            enviar({"id": mid, "result": {}})
        elif metodo == "session/prompt":
            sid = params.get("sessionId")
            s = sessoes.get(sid)
            if s is None:
                enviar({"id": mid, "error": {"code": -32602, "message": "sessão desconhecida"}})
                continue
            prompt = "\n".join(str(p.get("text") or "") for p in params.get("prompt") or [] if isinstance(p, dict))
            try:
                cancelado.clear()
                motivo = turno(sid, s["cwd"], prompt)
            except Exception as e:  # noqa: BLE001
                enviar({"id": mid, "error": {"code": -32000, "message": f"relay: {e}"[:500]}})
                continue
            enviar({"id": mid, "result": {"stopReason": motivo}})
        elif metodo == "session/cancel":
            cancelado.set()
        elif mid is not None:
            enviar({"id": mid, "error": {"code": -32601, "message": f"o relay não oferece {metodo}"}})
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--version"]:
        print("chatgpt-relay 0.1.0")
        sys.exit(0)
    sys.exit(main())
