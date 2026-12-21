"""O MCP canal (stdio): o agente lê e escreve no canal do job (orchestrator/app/canal.py, decisão 2), com anexos.

Roda no lugar das ferramentas, iniciado pela CLI (mcps.CATALOGO["canal"]), e fala só com o portão do worker
(VVBUILDER_CANAL_URL, com o token do job), que repassa ao orquestrador dizendo de que passo vem a mensagem: o agente não
escolhe em nome de quem escreve nem em que job. Os anexos são caminhos na pasta do job (VVBUILDER_CANAL_RAIZ): sobem
pelo sha256 e nunca entram no git; o que desce vai para a pasta, por padrão em evidencias/midia/ (fora do git).
canal_perguntar espera a resposta de outro papel (orchestrator/app/canal_espera.py, fase 3), em pedidos de até 30 s.
canal_delegar pede a outro papel que faça uma tarefa numa cópia da pasta e espera; o diff que ela devolve desce para a
pasta (evidencias/midia/, fora do git), e o agente decide aplicar com git apply.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ANEXOS_MAX = 10
# Quanto a pergunta com espera espera, se o orquestrador não disser (orchestrator/app/canal_espera.py, ESPERA_MAX_S).
ESPERA_PADRAO_S = 600
# A tarefa delegada (orchestrator canal_espera.DELEGACAO_MAX_S).
DELEGACAO_PADRAO_S = 1200
# Cada pedido ao portão espera a resposta até isto; o MCP repete até a espera acabar.
ESPERA_CHAMADA_S = 30
DESTINO_PADRAO = "evidencias/midia"
TIPOS = ("texto", "pergunta", "achado", "passagem", "evidencia", "nota")
# O que canal_ler filtra, além do que o agente posta: a resposta e a tarefa delegada (canal_delegar).

FERRAMENTAS = [
    {"name": "engine_request",
     "description": ("Pede à Central uma operação no editor local (Godot, Unity ou Unreal). Use o commit que está no VVPost e "
                     "uma cena relativa ao projeto. inspect abre a cena no editor e conta objetos; test roda a suíte do "
                     "projeto; build gera o player só com a cena; capture devolve o SHA-256 de uma imagem; apply regrava a "
                     "cena e devolve a branch vvpost/editor/<id> com a mudança, sem tocar no checkout. Exige aprovação "
                     "local. Leia a resposta pelo canal, sem reenviar."),
     "inputSchema": {"type": "object", "additionalProperties": False,
                     "properties": {"revision": {"type": "string"}, "scene": {"type": "string"},
                                    "operation": {"type": "string", "enum": ["inspect", "test", "build", "capture", "apply"]}},
                     "required": ["revision", "scene", "operation"]}},
    {"name": "canal_ler",
     "description": ("As mensagens do canal do job, as mais novas por último: quem escreveu (planner, coder, gates, revisor, "
                     "fixer, pessoa), para quem, o tipo, o estado das perguntas e dos achados, e os anexos (nome e sha256)."),
     "inputSchema": {"type": "object", "additionalProperties": False,
                     "properties": {"desde": {"type": "integer", "description": "só as mensagens com id maior que este"},
                                    "tipo": {"type": "string", "enum": [*TIPOS, "resposta", "tarefa"]}}}},
    {"name": "canal_postar",
     "description": ("Escreve no canal do job, para os próximos passos e as pessoas. anexos são caminhos na pasta do job "
                     "(captura, GIF, log, JSON), que sobem pelo sha256 e não entram no git. Uma pergunta (tipo pergunta) fica "
                     "aberta até o papel a quem ela vai responder, no próximo passo dele."),
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["texto"],
                     "properties": {"texto": {"type": "string"},
                                    "para": {"type": "string", "description": "planner, coder, fixer, revisor, pessoa, central (a central do VVPost: decisão de produto, outro projeto, configuração), job:<n> (outra execução, pelo número: a resposta de lá volta a este canal) ou todos (padrão)"},
                                    "tipo": {"type": "string", "enum": list(TIPOS), "description": "padrão: texto"},
                                    "anexos": {"type": "array", "items": {"type": "string"}, "description": f"até {ANEXOS_MAX} caminhos na pasta do job"}}}},
    {"name": "canal_responder",
     "description": ("Responde uma mensagem do canal pelo id (uma pergunta ou um achado do Revisor), com o estado: "
                     "respondida, resolvida (com o que mudou) ou contestada (com o motivo e, se ajudar, um anexo)."),
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["id", "texto"],
                     "properties": {"id": {"type": "integer"}, "texto": {"type": "string"},
                                    "estado": {"type": "string", "enum": ["respondida", "resolvida", "contestada"]},
                                    "anexos": {"type": "array", "items": {"type": "string"}}}}},
    {"name": "canal_perguntar",
     "description": ("Pergunta a outro papel do job (planner, coder, fixer, revisor) e, com esperar (padrão), espera a resposta "
                     "até 10 minutos: o VVBuilder abre um agente daquele papel, em modo leitura, na pasta do job como estava "
                     "no último passo que mudou o código, e devolve o que ele responder. Use quando a resposta destrava o seu "
                     "trabalho (o que o plano quis dizer, por que o Revisor apontou algo); sem espera, ou passado o tempo, a "
                     "pergunta fica aberta no canal e vai no próximo passo do papel. Até 2 perguntas com espera por passo."),
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["para", "texto"],
                     "properties": {"para": {"type": "string", "enum": ["planner", "coder", "fixer", "revisor"]},
                                    "texto": {"type": "string"},
                                    "esperar": {"type": "boolean", "description": "padrão: true"},
                                    "anexos": {"type": "array", "items": {"type": "string"}, "description": f"até {ANEXOS_MAX} caminhos na pasta do job"}}}},
    {"name": "canal_delegar",
     "description": ("Pede a outro papel do job (planner, coder, fixer, revisor) que FAÇA uma tarefa e espera, até 20 minutos, "
                     "como um subagente: o VVBuilder abre um agente daquele papel, na CLI da etapa dele, numa cópia da pasta do "
                     "job como estava no último passo que mudou o código. Ele faz a tarefa e devolve o resumo e o diff, que "
                     "desce para a sua pasta como arquivo .patch (fora do git); você decide aplicar (git apply <arquivo>). Use "
                     "para um pedaço separável (os testes de uma parte, uma revisão com correção). O custo conta no teto do "
                     "job. Divide com canal_perguntar o limite de 2 por passo."),
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["para", "tarefa"],
                     "properties": {"para": {"type": "string", "enum": ["planner", "coder", "fixer", "revisor"]},
                                    "tarefa": {"type": "string", "description": "o que fazer, com o critério de pronto"},
                                    "anexos": {"type": "array", "items": {"type": "string"}, "description": f"até {ANEXOS_MAX} caminhos na pasta do job"}}}},
    {"name": "canal_anexo",
     "description": (f"Baixa um anexo do canal (pelo sha256) para a pasta do job. destino é uma pasta relativa à raiz do "
                     f"repositório (padrão {DESTINO_PADRAO}, fora do git); devolve o caminho."),
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["sha256"],
                     "properties": {"sha256": {"type": "string"}, "nome": {"type": "string", "description": "nome do arquivo (padrão: o sha256)"},
                                    "destino": {"type": "string"}}}},
]


def _url(rota: str) -> str:
    base = os.environ.get("VVBUILDER_CANAL_URL")
    if not base:
        raise ValueError("o canal não está ligado neste passo (sem VVBUILDER_CANAL_URL)")
    return f"{base}/{rota}"


def _pedir(metodo: str, rota: str, corpo: bytes | None = None, tipo: str = "application/json", timeout: float = 300) -> bytes:
    req = urllib.request.Request(_url(rota), data=corpo, method=metodo, headers={"Content-Type": tipo})
    abrir = urllib.request.build_opener(urllib.request.ProxyHandler({})).open  # direto ao portão
    try:
        with abrir(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        bruto = e.read()
        try:
            dados = json.loads(bruto)
            motivo = dados.get("erro") or dados.get("detail") or bruto.decode(errors="replace")
        except ValueError:
            motivo = bruto.decode(errors="replace") or str(e)
        raise ValueError(f"{e.code}: {motivo if isinstance(motivo, str) else json.dumps(motivo, ensure_ascii=False)[:500]}") from None


def dentro(raiz: str, caminho: str) -> str:
    alvo = os.path.realpath(os.path.join(raiz, caminho))
    if alvo != os.path.realpath(raiz) and not alvo.startswith(os.path.realpath(raiz) + os.sep):
        raise ValueError(f"{caminho}: fora da pasta do job")
    return alvo


def subir(raiz: str, caminhos: list) -> list[str]:
    if not isinstance(caminhos, list) or len(caminhos) > ANEXOS_MAX:
        raise ValueError(f"anexos: uma lista de até {ANEXOS_MAX} caminhos")
    shas = []
    for c in caminhos:
        alvo = dentro(raiz, str(c))
        if not os.path.isfile(alvo):
            raise ValueError(f"{c}: não é um arquivo da pasta do job")
        with open(alvo, "rb") as f:
            conteudo = f.read()
        out = json.loads(_pedir("POST", "anexos?" + urllib.parse.urlencode({"nome": os.path.basename(alvo)}), conteudo, "application/octet-stream"))
        if out.get("sha256") != hashlib.sha256(conteudo).hexdigest():
            raise ValueError(f"{c}: o canal guardou outro conteúdo")
        shas.append(out["sha256"])
    return shas


def ler(args: dict, raiz: str) -> str:
    q = {k: v for k, v in (("desde", args.get("desde")), ("tipo", args.get("tipo"))) if v not in (None, "")}
    ms = json.loads(_pedir("GET", "mensagens" + ("?" + urllib.parse.urlencode(q) if q else "")))
    if not ms:
        return "O canal do job está vazio" + (" depois desse id." if q.get("desde") else ".")
    linhas = []
    for m in ms:
        anexos = ", ".join(f"{a.get('nome', '?')} sha256={a['sha256']}" for a in m.get("anexos") or [])
        linhas.append(f"#{m['id']} {m['de']} → {m['para']} ({m['tipo']}{', ' + m['estado'] if m.get('estado') else ''}"
                      f"{', responde #' + str(m['responde_a']) if m.get('responde_a') else ''}) {m['criado_em'][:16]}: {m['texto']}"
                      f"{chr(10) + '  anexos: ' + anexos if anexos else ''}")
    return "\n".join(linhas)


def postar(args: dict, raiz: str) -> str:
    corpo = {"texto": str(args.get("texto") or ""), "para": str(args.get("para") or "todos"), "tipo": str(args.get("tipo") or "texto"),
             "anexos": subir(raiz, args.get("anexos") or [])}
    out = json.loads(_pedir("POST", "mensagens", json.dumps(corpo).encode()))
    return f"Postado no canal como #{out['id']}" + (f", com {len(corpo['anexos'])} anexo(s)." if corpo["anexos"] else ".")


def responder_mensagem(args: dict, raiz: str) -> str:
    corpo = {"texto": str(args.get("texto") or ""), "responde_a": int(args["id"]), "estado": args.get("estado") or "respondida",
             "anexos": subir(raiz, args.get("anexos") or [])}
    out = json.loads(_pedir("POST", "mensagens", json.dumps(corpo).encode()))
    return f"Respondido como #{out['id']}; a mensagem #{args['id']} ficou {corpo['estado']}."


def perguntar(args: dict, raiz: str, dormir=time.sleep, agora=time.monotonic, delegar: bool = False) -> str:
    para = str(args.get("para") or "")
    texto = str(args.get("tarefa") if delegar else args.get("texto") or "")
    corpo = {"texto": texto, "para": para, "esperar": delegar or args.get("esperar") is not False,
             "anexos": subir(raiz, args.get("anexos") or []), **({"delegar": True} if delegar else {})}
    out = json.loads(_pedir("POST", "perguntas", json.dumps(corpo).encode()))
    mid = int(out["id"])
    if not out.get("espera"):
        if delegar:
            return (f"A tarefa #{mid} não foi delegada ({out.get('motivo') or 'sem espera'}); ela fica aberta no canal para o "
                    f"próximo passo do {para}. Faça você mesmo o que precisar.")
        return f"Pergunta #{mid} postada para {para}; ela fica aberta no canal ({out.get('motivo') or 'sem espera'}) e vai no próximo passo do papel."
    fim = agora() + float(out.get("espera_max_s") or (DELEGACAO_PADRAO_S if delegar else ESPERA_PADRAO_S))
    while True:
        r = json.loads(_pedir("GET", f"mensagens/{mid}/resposta?espera={ESPERA_CHAMADA_S}", timeout=ESPERA_CHAMADA_S + 30))
        if r.get("resposta"):
            m = r["resposta"]
            if delegar:
                return resultado_da_tarefa(m, mid, para, raiz)
            return f"Resposta do {m.get('de') or para} à pergunta #{mid} (no canal como #{m['id']}):\n{m['texto']}"
        if r.get("status") in ("encerrada", "cancelled", "failed"):
            return f"O {para} não respondeu a pergunta #{mid} ({r.get('status')}); ela fica aberta no canal e vai no próximo passo do papel. Siga com o que tem."
        if agora() >= fim:
            return (f"A pergunta #{mid} passou do tempo de espera sem resposta; ela fica aberta no canal (a resposta que chegar fica lá, "
                    f"canal_ler a mostra) e vai no próximo passo do {para}. Siga com o que tem.")
        dormir(1)


def resultado_da_tarefa(m: dict, mid: int, para: str, raiz: str) -> str:
    """O resumo da tarefa delegada e, quando ela mudou algo, o diff baixado para a pasta."""
    texto = f"Resultado do {m.get('de') or para} para a tarefa #{mid} (no canal como #{m['id']}):\n{m['texto']}"
    for sha in m.get("anexos") or []:
        try:
            onde = baixar({"sha256": sha, "nome": f"tarefa-{mid}.patch"}, raiz)
        except Exception as e:  # noqa: BLE001 - o resumo ainda serve; o diff fica no canal
            return f"{texto}\n\nO diff (anexo {sha}) não desceu: {e}. canal_anexo tenta de novo."
        caminho = onde.split(" em ", 1)[-1].split(" (", 1)[0]
        return (f"{texto}\n\nO diff do que ele fez está em {caminho}. Confira e aplique com `git apply {caminho}` "
                "(ou `git apply --3way` se a pasta mudou desde então); nada entra na sua pasta sem você.")
    return texto


def baixar(args: dict, raiz: str) -> str:
    sha = str(args.get("sha256") or "").strip().lower()
    if len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha):
        raise ValueError("sha256: os 64 caracteres hexadecimais do anexo (canal_ler mostra)")
    conteudo = _pedir("GET", f"anexos/{sha}")
    if hashlib.sha256(conteudo).hexdigest() != sha:
        raise ValueError("o anexo veio com outro conteúdo")
    nome = os.path.basename(str(args.get("nome") or "")) or sha
    pasta = dentro(raiz, str(args.get("destino") or DESTINO_PADRAO))
    os.makedirs(pasta, exist_ok=True)
    alvo = dentro(raiz, os.path.relpath(os.path.join(pasta, nome), raiz))
    with open(alvo, "wb") as f:
        f.write(conteudo)
    return f"Baixado em {os.path.relpath(alvo, raiz)} ({len(conteudo)} bytes)."


def delegar(args: dict, raiz: str) -> str:
    return perguntar(args, raiz, delegar=True)


def solicitar_editor(args: dict, raiz: str) -> str:
    import re
    cena = args.get("scene")
    if (not isinstance(cena, str) or not cena or len(cena) > 360 or
            any(c in cena for c in ("\\", ":", "\n", "\r")) or ".." in cena.split("/") or cena.startswith("/") or
            not re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", str(args.get("revision"))) or
            args.get("operation") not in ("inspect", "test", "build", "capture", "apply") or
            set(args) != {"scene", "operation", "revision"}):
        raise ValueError("Pedido de editor inválido")
    return perguntar({"para": "central", "texto": "VVPOST_EDITOR_V1 " + json.dumps(args),
                      "esperar": False}, raiz)


ACOES = {"engine_request": solicitar_editor, "canal_ler": ler, "canal_postar": postar, "canal_responder": responder_mensagem, "canal_perguntar": perguntar,
         "canal_delegar": delegar, "canal_anexo": baixar}


def responder(msg: dict, raiz: str) -> dict | None:
    metodo, mid = msg.get("method"), msg.get("id")
    if mid is None:
        return None
    if metodo == "initialize":
        versao = (msg.get("params") or {}).get("protocolVersion") or "2025-06-18"
        res = {"protocolVersion": versao, "capabilities": {"tools": {}}, "serverInfo": {"name": "canal", "version": "1"}}
    elif metodo == "tools/list":
        res = {"tools": FERRAMENTAS}
    elif metodo == "tools/call":
        p = msg.get("params") or {}
        acao = ACOES.get(p.get("name"))
        if acao is None:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"ferramenta desconhecida: {p.get('name')}"}}
        try:
            res = {"content": [{"type": "text", "text": acao(p.get("arguments") or {}, raiz)}]}
        except (ValueError, OSError, KeyError, TypeError) as e:
            res = {"content": [{"type": "text", "text": f"{p.get('name')}: {e}"}], "isError": True}
    elif metodo == "ping":
        res = {}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"método desconhecido: {metodo}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": res}


def main() -> None:
    raiz = os.environ.get("VVBUILDER_CANAL_RAIZ") or os.getcwd()
    for linha in sys.stdin:
        if not linha.strip():
            continue
        try:
            msg = json.loads(linha)
        except ValueError:
            continue
        if isinstance(msg, dict) and (resposta := responder(msg, raiz)) is not None:
            sys.stdout.write(json.dumps(resposta) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
