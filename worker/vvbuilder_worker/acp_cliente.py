"""O cliente ACP (Agent Client Protocol) que roda ao lado da CLI: fala JSON-RPC com ela pela entrada e saída padrão e
escreve, uma por linha, os eventos que o worker lê (acp.AcpStream).

Só biblioteca padrão e sem import do pacote: o worker o roda com `python3 -c <este arquivo>`, inclusive no contêiner do
agente, que não tem o código do worker (agente_remoto.py). Argumentos: a configuração em JSON e o prompt.

    {"comando": [...], "cwd": "...", "mcp": {nome: {command, args, env}}, "modelo": "x" | null, "retomar": "sessão" | null}

O que ele faz: initialize (sem fs nem terminal do lado do cliente: a CLI usa as ferramentas dela), session/new com os
MCPs (ou session/load para continuar, quando a CLI sabe), session/set_model quando a CLI lista o modelo pedido, e
session/prompt. Pedido de permissão é aprovado (o passo já roda num sandbox); fs/* e terminal/* respondem "método não
existe". Sai com 0 quando o turno termina (end_turn, ou o teto de tokens e de turnos, que o evento "fim" diz) e com 1
quando a CLI recusa, cai ou responde erro.
"""

import json
import subprocess
import sys

VERSAO = 1
APROVAR = ("allow_always", "allow_once")


def emitir(**ev):
    print(json.dumps(ev, ensure_ascii=False), flush=True)


class Rpc:
    def __init__(self, proc):
        self.proc, self.n, self.carregando = proc, 0, False

    def enviar(self, msg):
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
        self.proc.stdin.flush()

    def pedir(self, metodo, params):
        """Manda o pedido e lê até a resposta dele, atendendo no caminho os avisos e os pedidos da CLI."""
        self.n += 1
        meu = self.n
        self.enviar({"id": meu, "method": metodo, "params": params})
        for linha in self.proc.stdout:
            try:
                msg = json.loads(linha)
            except ValueError:
                emitir(acp="log", texto=linha.rstrip()[:500])
                continue
            if not isinstance(msg, dict):
                continue
            if "method" in msg:
                self.chegou(msg)
            elif msg.get("id") == meu:
                if "error" in msg:
                    raise RuntimeError(f"{metodo}: {json.dumps(msg['error'], ensure_ascii=False)[:500]}")
                return msg.get("result") or {}
        raise RuntimeError(f"{metodo}: a CLI fechou a saída (código {self.proc.wait()})")

    def chegou(self, msg):
        metodo, params = msg["method"], msg.get("params") or {}
        if "id" in msg:  # pedido da CLI ao cliente
            if metodo == "session/request_permission":
                opcoes = params.get("options") or []
                escolha = next((o for k in APROVAR for o in opcoes if o.get("kind") == k), None)
                resposta = {"outcome": {"outcome": "selected", "optionId": escolha["optionId"]}} if escolha else {"outcome": {"outcome": "cancelled"}}
                self.enviar({"id": msg["id"], "result": resposta})
            else:
                self.enviar({"id": msg["id"], "error": {"code": -32601, "message": f"o cliente não oferece {metodo}"}})
            return
        if metodo == "session/update" and not self.carregando:
            atualizar(params.get("update") or {})


def _texto(conteudo):
    if isinstance(conteudo, dict):
        if conteudo.get("type") == "text":
            return str(conteudo.get("text") or "")
        if conteudo.get("type") == "content":
            return _texto(conteudo.get("content"))
        if conteudo.get("type") == "diff":
            return f"(diff em {conteudo.get('path')})"
        return ""
    if isinstance(conteudo, list):
        return "\n".join(t for t in (_texto(c) for c in conteudo) if t)
    return ""


def atualizar(u):
    tipo = u.get("sessionUpdate")
    if tipo == "agent_message_chunk":
        emitir(acp="texto", texto=_texto(u.get("content")))
    elif tipo == "agent_thought_chunk":
        emitir(acp="pensamento", texto=_texto(u.get("content")))
    elif tipo == "tool_call":
        emitir(acp="ferramenta", id=u.get("toolCallId"), nome=u.get("title") or u.get("kind") or "ferramenta", tipo=u.get("kind"),
               entrada=u.get("rawInput"), status=u.get("status"))
    elif tipo == "tool_call_update":
        emitir(acp="ferramenta_fim" if u.get("status") in ("completed", "failed") else "ferramenta_meio", id=u.get("toolCallId"),
               status=u.get("status"), saida=u.get("rawOutput") if u.get("rawOutput") is not None else _texto(u.get("content")),
               **({"nome": u["title"]} if u.get("title") else {}))
    elif tipo in ("usage_update", "usage"):
        emitir(acp="uso", uso=u)


def main(argv):
    cfg, prompt = json.loads(argv[1]), argv[2]
    proc = subprocess.Popen(cfg["comando"], cwd=cfg["cwd"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
    rpc = Rpc(proc)
    try:
        ini = rpc.pedir("initialize", {"protocolVersion": VERSAO, "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False},
                                                                                     "terminal": False}})
        mcp = [{"name": n, "command": s["command"], "args": list(s.get("args") or []),
                "env": [{"name": k, "value": str(v)} for k, v in (s.get("env") or {}).items()]} for n, s in (cfg.get("mcp") or {}).items()]
        sessao = None
        if cfg.get("retomar") and (ini.get("agentCapabilities") or {}).get("loadSession"):
            rpc.carregando = True  # a CLI repete a conversa antiga em avisos: fora do log
            try:
                r = rpc.pedir("session/load", {"sessionId": cfg["retomar"], "cwd": cfg["cwd"], "mcpServers": mcp})
                sessao = cfg["retomar"]
            except RuntimeError as e:
                emitir(acp="log", texto=f"a sessão {cfg['retomar']} não abriu ({e}); sessão nova")
            rpc.carregando = False
        if sessao is None:
            r = rpc.pedir("session/new", {"cwd": cfg["cwd"], "mcpServers": mcp})
            sessao = r["sessionId"]
        emitir(acp="sessao", id=sessao, agente=(ini.get("agentInfo") or {}).get("name"))
        modelos = [m.get("modelId") for m in ((r or {}).get("models") or {}).get("availableModels") or []]
        if cfg.get("modelo") and cfg["modelo"] in modelos:
            rpc.pedir("session/set_model", {"sessionId": sessao, "modelId": cfg["modelo"]})
        fim = rpc.pedir("session/prompt", {"sessionId": sessao, "prompt": [{"type": "text", "text": prompt}]})
    except (RuntimeError, KeyError, BrokenPipeError) as e:
        emitir(acp="erro", texto=str(e)[:1000])
        proc.kill()
        return 1
    emitir(acp="fim", motivo=fim.get("stopReason"), **({"uso": fim["usage"]} if isinstance(fim.get("usage"), dict) else {}))
    proc.stdin.close()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
    return 1 if fim.get("stopReason") in ("refusal", "cancelled") else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
