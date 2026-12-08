"""Uma CLI ACP de mentira para tests/test_acp.py: responde o handshake, pede permissão, usa uma ferramenta e termina o
turno. Grava em $ACP_FALSO_LOG os pedidos que recebeu."""

import json
import os
import sys

LOG = os.environ.get("ACP_FALSO_LOG")


def enviar(msg):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
    sys.stdout.flush()


def ler():
    msg = json.loads(sys.stdin.readline())
    if LOG:
        with open(LOG, "a") as f:
            f.write(json.dumps(msg) + "\n")
    return msg


def aviso(update):
    enviar({"method": "session/update", "params": {"sessionId": "s1", "update": update}})


while True:
    linha = sys.stdin.readline()
    if not linha:
        break
    msg = json.loads(linha)
    if LOG:
        with open(LOG, "a") as f:
            f.write(json.dumps(msg) + "\n")
    m = msg.get("method")
    if m == "initialize":
        enviar({"id": msg["id"], "result": {"protocolVersion": 1, "agentCapabilities": {"loadSession": False}, "agentInfo": {"name": "falso"}}})
    elif m == "session/new":
        enviar({"id": msg["id"], "result": {"sessionId": "s1", "models": {"currentModelId": "a", "availableModels": [{"modelId": "a"}, {"modelId": "b"}]}}})
    elif m == "session/set_model":
        enviar({"id": msg["id"], "result": {}})
    elif m == "session/prompt":
        if "recuse" in msg["params"]["prompt"][0]["text"]:
            enviar({"id": msg["id"], "result": {"stopReason": "refusal"}})
            continue
        print("aviso que não é json", flush=True)
        aviso({"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "pensando"}})
        aviso({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Vou "}})
        aviso({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ler."}})
        aviso({"sessionUpdate": "tool_call", "toolCallId": "t1", "title": "Ler a.py", "kind": "read", "status": "pending", "rawInput": {"path": "a.py"}})
        enviar({"id": 99, "method": "session/request_permission", "params": {"sessionId": "s1", "toolCall": {"toolCallId": "t1"},
                "options": [{"optionId": "nao", "kind": "reject_once", "name": "Não"}, {"optionId": "sim", "kind": "allow_once", "name": "Sim"}]}})
        resposta = ler()
        ok = resposta.get("result", {}).get("outcome", {}).get("optionId") == "sim"
        enviar({"id": 98, "method": "fs/read_text_file", "params": {"sessionId": "s1", "path": "a.py"}})
        ler()
        aviso({"sessionUpdate": "tool_call_update", "toolCallId": "t1", "status": "completed" if ok else "failed",
               "content": [{"type": "content", "content": {"type": "text", "text": "x = 1"}}]})
        aviso({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Pronto: tudo certo."}})
        enviar({"id": msg["id"], "result": {"stopReason": "end_turn", "usage": {"inputTokens": 100, "outputTokens": 20, "cachedReadTokens": 50}}})
