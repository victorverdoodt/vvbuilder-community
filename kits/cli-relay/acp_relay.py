#!/usr/bin/env python3
"""Relay: um "agente" ACP (Agent Client Protocol) que não pensa. Ele publica o passo da esteira na fila do relay e
executa no repositório do job o que o chat (ChatGPT, Claude ou outro cliente MCP) pedir (ler, listar, buscar,
escrever, trocar trecho, rodar comando, usar os MCPs do passo), até o chat chamar `entregar`.

Entra no worker como qualquer CLI ACP (kits/cli-relay/kit.json, adaptador "acp"): o acp_cliente.py do worker
sobe este programa ao lado do passo e fala JSON-RPC pela entrada e saída padrão.

A fila mora no orquestrador do VVBuilder (orchestrator/app/relay_fila.py), não num serviço à parte: o chat chega a
ela pelo MCP do VVPost (o modo relay, com os comandos vvbuilder_* do plugin vvpost-vvbuilder), e este programa, pela
rota /relay do portão do worker (VVBUILDER_RELAY_URL, que o sandbox recebe com o token do job; o portão repassa ao
orquestrador com o job e o passo). Nenhum host de fora: o portão é o mesmo das chaves e do canal. RELAY_URL (um
servidor com as rotas /relay/tarefas...) fica só para os testes e o desenvolvimento. Só biblioteca padrão.

Sem o chat responder, o relay manda um "pensamento" a cada BATIMENTO_S para o worker não dar a CLI como travada
(agente_parado.py). O prazo do passo é a atividade do chat, não o relógio: o kit marca a CLI como "conduzido", e o worker
troca o tempo de parede pelo teto dela ("teto_s" no kit.json, 8 h). Cada ação do chat renova o prazo; o chat parado por
RELAY_OCIOSO_S (padrão 2 h, 0 desliga) encerra o passo, e a tarefa sai da fila (encerrar).

O entregar do chat pode trazer `resultado` (o JSON do passo do Revisor e da análise): ele vai no fim da resposta depois de
MARCA_RESULTADO, e o worker o usa no lugar de procurar o JSON no resumo.

O ler de um arquivo binário (o .glb e o .fbx que o Blender do kit grava, um .zip) não devolve o conteúdo: diz o tamanho e o
sha256, e que o arquivo fica no repositório do job e vai na entrega. O de uma imagem (PNG, JPEG, WebP, GIF, até IMAGEM_MAX)
volta para o chat ver o render: depois da linha que a descreve, MARCA_IMAGEM e a imagem em data: base64, que o plugin
vvpost-vvbuilder tira do texto e o MCP do VVPost manda como imagem. O orquestrador de agora já o põe no resumo, com
a marca, e não manda `resultado`; o campo fica para um orquestrador mais antigo.
"""

import base64
import hashlib
import json
import os
import queue
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid

VERSAO = 1
VERSAO_RELAY = "0.5.0"
ESPERA_S = 25
BATIMENTO_S = 300
SAIDA_MAX = 60_000
LEITURA_MAX = 200_000
# A imagem que o ler devolve ao chat (em base64 cresce um terço; a fila do orquestrador guarda até 1,5 MB com a marca).
IMAGEM_MAX = 1_000_000
IMAGENS = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}
MARCA_IMAGEM = "[vvrelay:imagem]"
RODAR_MAX_S = 600
# O prazo de cada chamada a um MCP do passo (o do worker para o servidor, VVBUILDER_MCP_PRAZOS, que tempo_s só alonga;
# sem ele, RELAY_MCP_TIMEOUT_S ou tempo_s na própria chamada, até o teto; prazo_da_chamada), e o
# da partida do servidor (initialize e tools/list). Passou, o chat recebe o erro em vez de esperar sem fim.
CHAMADA_MCP_S = 180
CHAMADA_MCP_MAX_S = 3700  # acima do prazo maior de um kit (kits.py, PRAZO_TETO_S) e da folga do worker
PARTIDA_MCP_S = 60
# O chat sem pedir nada por tanto tempo (desde a publicação ou a última ação) encerra o passo. Uma ação rodando não conta.
OCIOSO_S = 2 * 3600
# Enquanto uma ação roda, o relay avisa o worker de tempos em tempos (o log mostra, e o agente_parado não a dá por presa).
AINDA_RODANDO_S = 60

_saida = threading.Lock()
cancelado = threading.Event()


def hub() -> str:
    """O endereço da fila, até a raiz das rotas tarefas/...: o do portão (VVBUILDER_RELAY_URL) ou, nos testes e no
    desenvolvimento, RELAY_URL (CHATGPT_RELAY_URL, o nome antigo) com /relay. Sem nenhum, não há fila: o passo falha
    com o motivo, em vez de esperar um chat que nunca o veria."""
    if url := os.environ.get("VVBUILDER_RELAY_URL"):
        return url.rstrip("/")
    if url := os.environ.get("RELAY_URL") or os.environ.get("CHATGPT_RELAY_URL"):
        return url.rstrip("/") + "/relay"
    raise RuntimeError("sem a fila do relay: o passo precisa rodar pelo worker do VVBuilder, que passa VVBUILDER_RELAY_URL "
                       "(o portão do job); fora dele, RELAY_URL aponta um servidor de teste")


def _http(metodo, caminho, corpo=None, timeout=60):
    req = urllib.request.Request(hub() + caminho, data=json.dumps(corpo).encode() if corpo is not None else None,
                                 method=metodo, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        dados = r.read()
        return json.loads(dados) if dados else None


def prazo_mcp() -> int:
    try:
        valor = os.environ.get("RELAY_MCP_TIMEOUT_S") or os.environ.get("CHATGPT_RELAY_MCP_TIMEOUT_S")
        return min(max(int(valor or CHAMADA_MCP_S), 5), CHAMADA_MCP_MAX_S)
    except ValueError:
        return CHAMADA_MCP_S


def prazo_ocioso() -> int:
    """RELAY_OCIOSO_S em segundos; 0 desliga (o passo fica só com o teto do worker)."""
    try:
        valor = int(os.environ.get("RELAY_OCIOSO_S") or OCIOSO_S)
        return 0 if valor <= 0 else valor
    except ValueError:
        return OCIOSO_S


def encerrar(tarefa, motivo):
    """Tira a tarefa da fila (o passo acabou sem entregar); falhar aqui não muda nada no passo."""
    try:
        _http("POST", f"/tarefas/{tarefa}/encerrar", {"motivo": motivo}, timeout=10)
    except (urllib.error.URLError, OSError, ValueError, RuntimeError):
        pass


def enviar(msg):
    with _saida:
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", **msg}, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def aviso(sessao, update):
    enviar({"method": "session/update", "params": {"sessionId": sessao, "update": update}})


def texto(sessao, t, tipo="agent_message_chunk"):
    aviso(sessao, {"sessionUpdate": tipo, "content": {"type": "text", "text": t}})


# ---- os MCPs do passo (o do VVPost, o canal...): o relay é o cliente deles e repassa ao chat ----------------------

SERVIDORES = {}  # nome -> {"command", "args", "env"} vindos do session/new
_clientes = {}


class McpCliente:
    """Cliente MCP por stdio, só o necessário: initialize, tools/list e tools/call, cada pedido com prazo.

    Uma linha própria lê a saída do servidor: a resposta vai para quem pediu, e o pedido que o servidor faz ao cliente
    (ping, roots/list, elicitation...) ganha resposta na hora. Sem isso, o servidor que pergunta algo ao cliente fica
    esperando para sempre, e a chamada do chat junto (job ca607c2a, 17/12: a consulta ao VVPost pendente por minutos).
    O pedido que passa do prazo mata o servidor (ele abre de novo na próxima chamada) e volta como erro ao chat.
    """

    def __init__(self, nome, cfg, raiz):
        self.nome, self.raiz = nome, raiz
        env = {**os.environ, **{str(e.get("name")): str(e.get("value")) for e in cfg.get("env") or [] if isinstance(e, dict)}}
        self.proc = subprocess.Popen([cfg["command"], *(cfg.get("args") or [])], cwd=raiz, env=env, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
        self.n = 0
        self._escrita = threading.Lock()
        self._esperando = {}  # id -> queue.Queue
        self._erros = []
        threading.Thread(target=self._ler, daemon=True).start()
        threading.Thread(target=self._ler_erros, daemon=True).start()
        try:
            self.pedir("initialize", {"protocolVersion": "2025-06-18", "capabilities": {"roots": {"listChanged": False}},
                                      "clientInfo": {"name": "acp-relay", "version": VERSAO_RELAY}}, PARTIDA_MCP_S)
            self._escrever({"jsonrpc": "2.0", "method": "notifications/initialized"})
            self.ferramentas = self.pedir("tools/list", {}, PARTIDA_MCP_S).get("tools") or []
        except Exception:
            self.fechar()
            raise

    def _escrever(self, msg):
        with self._escrita:
            self.proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()

    def _responder_servidor(self, msg):
        metodo, mid = msg.get("method"), msg.get("id")
        if metodo == "ping":
            resposta = {"result": {}}
        elif metodo == "roots/list":
            resposta = {"result": {"roots": [{"uri": "file://" + self.raiz, "name": os.path.basename(self.raiz) or "repo"}]}}
        else:  # sampling, elicitation...: o relay não tem quem responda, e o servidor precisa saber logo
            resposta = {"error": {"code": -32601, "message": f"o relay não atende {metodo}"}}
        try:
            self._escrever({"jsonrpc": "2.0", "id": mid, **resposta})
        except (OSError, ValueError):
            pass

    def _ler(self):
        for linha in self.proc.stdout:
            try:
                msg = json.loads(linha)
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            if "method" in msg:
                if "id" in msg:
                    self._responder_servidor(msg)
                continue  # aviso (progresso, log): nada a fazer
            fila = self._esperando.get(msg.get("id"))
            if fila is not None:
                fila.put(msg)
        for fila in list(self._esperando.values()):
            fila.put(None)

    def _ler_erros(self):
        for linha in self.proc.stderr:
            self._erros = (self._erros + [linha.rstrip()])[-20:]

    def erros(self):
        return " | ".join(x for x in self._erros[-5:] if x)[:600]

    def vivo(self):
        return self.proc.poll() is None

    def fechar(self):
        try:
            self.proc.kill()
        except OSError:
            pass

    def pedir(self, metodo, params, prazo):
        self.n += 1
        meu = self.n
        fila = queue.Queue()
        self._esperando[meu] = fila
        try:
            try:
                self._escrever({"jsonrpc": "2.0", "id": meu, "method": metodo, "params": params})
            except (OSError, ValueError):
                raise RuntimeError(f"o servidor MCP {self.nome} fechou (código {self.proc.poll()}){self._sufixo()}") from None
            try:
                msg = fila.get(timeout=prazo)
            except queue.Empty:
                self.fechar()
                raise TimeoutError(f"o servidor MCP {self.nome} não respondeu a {metodo} em {int(prazo)} s; parei o "
                                   f"servidor, que abre de novo na próxima chamada{self._sufixo()}") from None
            if msg is None:
                raise RuntimeError(f"o servidor MCP {self.nome} fechou (código {self.proc.wait()}){self._sufixo()}")
            if "error" in msg:
                raise RuntimeError(json.dumps(msg["error"], ensure_ascii=False)[:1000])
            return msg.get("result") or {}
        finally:
            self._esperando.pop(meu, None)

    def _sufixo(self):
        e = self.erros()
        return f". Saída de erro do servidor: {e}" if e else ""


def _cliente(nome, raiz):
    if nome not in SERVIDORES:
        raise ValueError(f"servidor MCP desconhecido: {nome}; os deste passo: {', '.join(SERVIDORES) or 'nenhum'}")
    if nome not in _clientes or not _clientes[nome].vivo():
        _clientes[nome] = McpCliente(nome, SERVIDORES[nome], raiz)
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


def _binario(alvo, caminho):
    """A resposta do ler para um arquivo que não é texto (None para o texto): a imagem para o chat ver, ou o tamanho e o
    sha256 do resto. Texto é o que não tem byte nulo no começo e não é uma imagem pela extensão."""
    with open(alvo, "rb") as f:
        inicio = f.read(8192)
    mime = IMAGENS.get(os.path.splitext(alvo)[1].lower())
    if mime is None and b"\0" not in inicio:
        return None
    with open(alvo, "rb") as f:
        dados = f.read()
    descricao = f"{caminho} ({len(dados)} bytes, sha256 {hashlib.sha256(dados).hexdigest()})"
    if mime and len(dados) <= IMAGEM_MAX:
        return f"imagem: {descricao}\n{MARCA_IMAGEM}data:{mime};base64,{base64.b64encode(dados).decode()}"
    if mime:
        return (f"imagem: {descricao}. Grande demais para voltar ao chat (até {IMAGEM_MAX // 1000} KB): grave uma versão "
                "menor (no Blender do kit, vv-blender render --tamanho 800,600) e leia essa. O arquivo fica no repositório "
                "do job e vai na entrega.")
    return f"binário: {descricao}. O conteúdo não volta ao chat; o arquivo fica no repositório do job e vai na entrega."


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
        binario = _binario(alvo, str(a.get("caminho") or ""))
        if binario is not None:
            return binario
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
        prazo = prazo_da_chamada(SERVIDORES.get(str(a.get("servidor") or "")) or {}, a.get("tempo_s"), argumentos)
        return _corta(_conteudo(c.pedir("tools/call", {"name": a.get("ferramenta"), "arguments": argumentos}, prazo)))
    raise ValueError(f"ação desconhecida: {tipo}")


# ---- o turno: publica o passo e atende o chat -------------------------------------------------------------------

def turno(sessao, raiz, prompt):
    # A tarefa tem o id da sessão: uma retomada (session/load) continua a mesma tarefa, com o que já foi feito.
    tarefa = _http("POST", "/tarefas", {"id": sessao, "prompt": prompt, "repo": os.path.basename(raiz),
                                              "mcps": list(SERVIDORES)})["id"]
    texto(sessao, f"Passo publicado na fila do relay como tarefa {tarefa}. Esperando o chat pegar.\n", "agent_thought_chunk")
    ultimo = atividade = time.monotonic()
    ocioso = prazo_ocioso()
    while not cancelado.is_set():
        if ocioso and time.monotonic() - atividade >= ocioso:
            quanto = f"{ocioso // 60} min" if ocioso >= 120 else f"{ocioso} s"
            encerrar(tarefa, f"o chat ficou {quanto} sem agir")
            texto(sessao, f"O chat ficou {quanto} sem agir no passo (RELAY_OCIOSO_S); o passo foi encerrado e pode ser "
                  "retomado na esteira.")
            return "refusal"
        try:
            acao = _http("GET", f"/tarefas/{tarefa}/acao?espera={ESPERA_S}", timeout=ESPERA_S + 30)
        except urllib.error.HTTPError as e:
            acao = None
            if e.code == 404:  # a fila não conhece a tarefa (limpa, ou o servidor de teste reiniciou): publica de novo
                _http("POST", "/tarefas", {"id": sessao, "prompt": prompt, "repo": os.path.basename(raiz),
                                           "mcps": list(SERVIDORES)})
                texto(sessao, "a fila não tinha a tarefa; passo publicado de novo\n", "agent_thought_chunk")
            else:
                time.sleep(5)
        except (urllib.error.URLError, OSError, ValueError) as e:
            acao = None
            texto(sessao, f"a fila do relay não respondeu ({e}); tentando de novo\n", "agent_thought_chunk")
            time.sleep(5)
        if not acao:
            if time.monotonic() - ultimo >= BATIMENTO_S:
                texto(sessao, "ainda esperando o chat\n", "agent_thought_chunk")
                ultimo = time.monotonic()
            continue
        ultimo = atividade = time.monotonic()
        if acao.get("tipo") == "entregar":
            resumo = str((acao.get("args") or {}).get("resumo") or "")
            _http("POST", f"/tarefas/{tarefa}/resultado", {"acao": acao["id"], "ok": True, "saida": "entregue"})
            texto(sessao, resumo + resultado_do_chat((acao.get("args") or {}).get("resultado")))
            return "end_turn"
        if acao.get("tipo") == "desistir":
            _http("POST", f"/tarefas/{tarefa}/resultado", {"acao": acao["id"], "ok": True, "saida": "encerrado"})
            texto(sessao, "O chat desistiu do passo: " + str((acao.get("args") or {}).get("motivo") or ""))
            return "refusal"
        chamada = str(acao["id"])
        aviso(sessao, {"sessionUpdate": "tool_call", "toolCallId": chamada, "title": titulo(acao), "kind":
                       "edit" if acao.get("tipo") in ("escrever", "trocar") else "execute" if acao.get("tipo") in ("rodar", "mcp_chamar") else "read",
                       "status": "in_progress", "rawInput": acao.get("args")})
        saida, ok = executar_avisando(sessao, raiz, acao)
        aviso(sessao, {"sessionUpdate": "tool_call_update", "toolCallId": chamada, "status": "completed" if ok else "failed",
                       "rawOutput": saida[:2000]})
        try:
            _http("POST", f"/tarefas/{tarefa}/resultado", {"acao": acao["id"], "ok": ok, "saida": saida})
        except (urllib.error.URLError, OSError) as e:
            texto(sessao, f"não consegui devolver o resultado à fila do relay ({e})\n", "agent_thought_chunk")
        # O prazo conta a partir do fim da ação: o tempo que ela rodou não é o chat parado.
        ultimo = atividade = time.monotonic()
    encerrar(tarefa, "o passo foi cancelado na esteira")
    return "cancelled"


# O resultado do entregar (o JSON do passo, critique e analyze) vai no fim da resposta depois desta marca: o worker o usa no
# lugar do JSON que procuraria no resumo (passo_codigo.last_json, MARCA_RESULTADO_RELAY).
MARCA_RESULTADO = "[resultado do relay]"


def resultado_do_chat(resultado) -> str:
    return f"\n\n{MARCA_RESULTADO}\n{json.dumps(resultado, ensure_ascii=False)}" if isinstance(resultado, dict) else ""


def titulo(acao) -> str:
    """O nome da ação no log do passo, com o alvo: "ler src/app.py", "rodar npm test", "vvpost.consultar"."""
    tipo, a = str(acao.get("tipo") or "ação"), acao.get("args") or {}
    if tipo in ("mcp_chamar", "mcp_esquema"):
        alvo = f"{a.get('servidor') or '?'}.{a.get('ferramenta') or '?'}"
        return alvo if tipo == "mcp_chamar" else f"esquema {alvo}"
    if tipo == "mcp_listar":
        return "ferramentas " + str(a.get("servidor") or "dos MCPs do passo")
    alvo = a.get("caminho") or a.get("comando") or a.get("padrao") or ""
    return " ".join(f"{tipo} {alvo}".split())[:160]


def executar_avisando(sessao, raiz, acao):
    """Roda a ação numa linha própria e, enquanto ela não volta, avisa o worker a cada AINDA_RODANDO_S (o log mostra o
    que está demorando). Devolve (saída, ok); o erro vira texto para o chat, que decide."""
    pronto = {}

    def rodar():
        try:
            pronto["saida"], pronto["ok"] = executar(raiz, acao), True
        except Exception as e:  # noqa: BLE001 - o erro volta ao chat, que decide
            pronto["saida"], pronto["ok"] = f"erro: {e}", False

    linha = threading.Thread(target=rodar, daemon=True)
    inicio = time.monotonic()
    linha.start()
    while True:
        linha.join(AINDA_RODANDO_S)
        if not linha.is_alive():
            return pronto["saida"], pronto["ok"]
        if cancelado.is_set():
            return "erro: o passo foi cancelado no VVBuilder enquanto a ação rodava", False
        texto(sessao, f"{titulo(acao)}: rodando há {int(time.monotonic() - inicio)} s\n", "agent_thought_chunk")


def _prazos_do_worker() -> dict:
    """O prazo de cada MCP do passo (o timeout_s do catálogo, que o acp_cliente põe em VVBUILDER_MCP_PRAZOS)."""
    try:
        prazos = json.loads(os.environ.get("VVBUILDER_MCP_PRAZOS") or "{}")
    except ValueError:
        return {}
    return {str(n): int(v) for n, v in prazos.items() if isinstance(v, int) and not isinstance(v, bool) and v > 0} \
        if isinstance(prazos, dict) else {}


def _guardar_mcps(lista):
    """Os servidores MCP stdio que o worker deu ao passo (session/new): o relay os abre quando o chat pede."""
    prazos = _prazos_do_worker()
    for s in lista or []:
        if isinstance(s, dict) and s.get("name") and s.get("command"):
            nome = str(s["name"])
            SERVIDORES[nome] = {"command": s["command"], "args": list(s.get("args") or []), "env": s.get("env") or [],
                                **({"prazo_s": prazos[nome]} if nome in prazos else {})}


def prazo_da_chamada(servidor: dict, tempo_s, argumentos) -> int:
    """Quanto o relay espera uma chamada antes de matar o servidor. O prazo do servidor (o do worker: 900 s no kit, mais
    num kit com prazo_max_s) é o piso, porque matar o servidor mata a ferramenta no meio (um render perdido aos 5 minutos);
    tempo_s e o prazo_s dos argumentos só alongam. Sem prazo do servidor, tempo_s ou RELAY_MCP_TIMEOUT_S, como antes."""
    def inteiro(v):
        try:
            return max(int(v), 0) if v is not None and not isinstance(v, bool) else 0
        except (TypeError, ValueError):
            return 0
    piso = inteiro(servidor.get("prazo_s"))
    da_ferramenta = inteiro(argumentos.get("prazo_s")) if isinstance(argumentos, dict) else 0
    pedido = max(inteiro(tempo_s), da_ferramenta + 30 if da_ferramenta else 0)
    prazo = max(piso, pedido) if piso else (pedido or prazo_mcp())
    return min(max(prazo, 5), CHAMADA_MCP_MAX_S)


def _leitor(fila):
    """Lê a entrada numa linha própria: o session/cancel chega enquanto o turno espera o chat."""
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
                                          "agentInfo": {"name": "acp-relay", "version": VERSAO_RELAY}, "authMethods": []}})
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
        print("acp-relay " + VERSAO_RELAY)
        sys.exit(0)
    sys.exit(main())
