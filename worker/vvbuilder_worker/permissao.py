"""Aprovar cada ferramenta na conversa do painel (orchestrator/app/conversa_permissoes.py): antes de mudar um arquivo ou
rodar um comando, a CLI pergunta, a pergunta vai à pessoa pelo portão do worker e o turno espera a resposta.

O passo da conversa liga a aprovação (ligada()) só durante a execução do agente; o adaptador de cada CLI a lê:

- Claude Code: um gancho PreToolUse (claude_settings, passado em --settings) para as ferramentas que mudam algo
  (MUDAM); o gancho é este módulo (main), que lê o pedido da CLI no stdin e responde allow ou deny. Leitura, busca e os
  MCPs não perguntam (os do VVPost seguem a política do agente do projeto).
- CLIs ACP: o session/request_permission do protocolo (acp_cliente.py, com o mesmo pedido por HTTP).
- Codex, Gemini e OpenCode não dão um ponto de pergunta por ferramenta no modo sem tela: o turno falha com o motivo
  (RECUSA), em vez de rodar sem a pessoa ver.

Sem resposta no prazo, sem o portão ou com erro, a ferramenta é negada: na dúvida, não muda nada.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import os
import sys
import time
import urllib.error
import urllib.request

_ATIVA: contextvars.ContextVar[bool] = contextvars.ContextVar("aprovar_ferramentas", default=False)
MUDAM = "Bash|Edit|Write|MultiEdit|NotebookEdit|WebFetch"
# Como o orquestrador (conversa_permissoes.PRAZO_S): o gancho do Claude Code ganha um pouco a mais.
PRAZO_S = 1800
ESPERA_S = 25
ENTRADA_MAX = 4000
RECUSA = ("a conversa pede aprovação de cada ferramenta, e a CLI {cli} não pergunta ferramenta por ferramenta no modo "
          "sem tela; abra a conversa com o Claude Code ou uma CLI ACP, ou sem a aprovação")


@contextlib.contextmanager
def ligada(ativa: bool = True):
    token = _ATIVA.set(bool(ativa))
    try:
        yield
    finally:
        _ATIVA.reset(token)


def ativa() -> bool:
    return _ATIVA.get()


def claude_settings() -> str:
    """O --settings do Claude Code com o gancho que pergunta à pessoa."""
    raiz = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    comando = f"PYTHONPATH={raiz} python3 -P -s -m vvbuilder_worker.permissao"
    return json.dumps({"hooks": {"PreToolUse": [{"matcher": MUDAM, "hooks": [{"type": "command", "command": comando, "timeout": PRAZO_S + 60}]}]}})


def resumo(ferramenta: str, entrada: object, pasta: str = "") -> str:
    """O que a pessoa lê para decidir: o comando, o arquivo e o trecho, ou a entrada inteira, até ENTRADA_MAX. O arquivo
    dentro da pasta do turno (o cwd do gancho) aparece relativo a ela, sem o caminho do sandbox."""
    if isinstance(entrada, dict):
        if ferramenta == "Bash" and entrada.get("command"):
            texto = str(entrada["command"])
        elif entrada.get("file_path") or entrada.get("notebook_path"):
            alvo = str(entrada.get("file_path") or entrada.get("notebook_path"))
            raiz = pasta.rstrip("/") + "/" if pasta else ""
            if raiz != "/" and raiz and alvo.startswith(raiz):
                alvo = alvo[len(raiz):]
            trecho = entrada.get("new_string") or entrada.get("content") or entrada.get("new_source") or ""
            if entrada.get("edits"):
                trecho = "\n---\n".join(str(e.get("new_string") or "") for e in entrada["edits"] if isinstance(e, dict))
            texto = f"{alvo}\n{trecho}".rstrip()
        else:
            texto = json.dumps(entrada, ensure_ascii=False)
    else:
        texto = str(entrada or "")
    return texto[:ENTRADA_MAX]


def _pedir(metodo: str, url: str, corpo: dict | None = None, timeout: float = 60) -> dict:
    dados = json.dumps(corpo).encode() if corpo is not None else None
    req = urllib.request.Request(url, data=dados, method=metodo, headers={"Content-Type": "application/json"})
    abrir = urllib.request.build_opener(urllib.request.ProxyHandler({})).open  # direto ao portão
    with abrir(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def pedir(ferramenta: str, entrada: str, base: str | None = None, prazo_s: float = PRAZO_S) -> tuple[bool, str]:
    """(aprovado, motivo). base: a rota /canal do job no portão (VVBUILDER_CANAL_URL)."""
    base = base or os.environ.get("VVBUILDER_CANAL_URL")
    if not base:
        return False, "sem o portão do worker (VVBUILDER_CANAL_URL): ninguém para aprovar"
    try:
        r = _pedir("POST", f"{base}/permissoes", {"ferramenta": ferramenta, "entrada": entrada})
        fim = time.monotonic() + prazo_s
        while r.get("estado") == "aberta" and r.get("id") and time.monotonic() < fim:
            r = _pedir("GET", f"{base}/permissoes/{int(r['id'])}?espera={ESPERA_S}", timeout=ESPERA_S + 35)
    except (OSError, ValueError, urllib.error.URLError) as e:
        return False, f"o pedido de aprovação falhou: {e}"
    estado = r.get("estado")
    if estado == "aprovada":
        return True, r.get("motivo") or "aprovada pela pessoa"
    motivo = r.get("motivo") or ("sem resposta no prazo" if estado == "aberta" else "")
    return False, f"a pessoa negou o uso de {ferramenta}" + (f": {motivo}" if motivo else "") + (
        "" if estado != "negada" else ". Não tente de outro jeito: pergunte na resposta o que ela prefere.")


def main() -> int:
    """O gancho PreToolUse do Claude Code: o pedido no stdin, a decisão no stdout."""
    try:
        pedido = json.loads(sys.stdin.read() or "{}")
        ferramenta = str(pedido.get("tool_name") or "?")
        ok, motivo = pedir(ferramenta, resumo(ferramenta, pedido.get("tool_input"), str(pedido.get("cwd") or "")))
    except Exception as e:  # noqa: BLE001 - na dúvida, nega
        ok, motivo = False, f"o gancho de aprovação falhou: {e}"
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow" if ok else "deny",
                                             "permissionDecisionReason": motivo}}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
