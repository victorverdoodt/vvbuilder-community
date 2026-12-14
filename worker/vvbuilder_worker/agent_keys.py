"""Chaves dos agentes coladas no painel (Regras → CLIs de agente), sem passar pelo .env.

O navegador cifra a chave para a chave pública X25519 deste worker (o mesmo envelope de seal.mjs) e o orquestrador só
guarda e repassa o envelope no heartbeat: ele não consegue abrir. O worker abre em memória e põe a chave no ambiente
do processo, onde o portão (gateway.py) e a lista de CLIs prontas (agents.py) a encontram. A chave do painel vale mais
que a do .env; tirada no painel, volta a do .env.

A máquina pareada usa o par do pareamento (machine.json); o worker do Compose gera o dele em /data/agent-keys.json.

Chave com escopo (cofre de chaves de IA, 09/12): "VAR@<conta>" é a chave de uma conta e "VAR@cliente:<nome>" a de um
cliente. Ela não entra no ambiente do processo (valeria para todo job): fica em memória e o portão a pede por chave()
com a conta e o cliente do passo. A ordem é a conta, o cliente e a sem escopo; o cliente com "so_chave_propria" não
cai na sem escopo.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
import uuid

from . import limites, machine

# O que o painel pode definir: as chaves que o portão troca e o modelo do OpenCode.
VARS = ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "OPENAI_API_KEY", "CODEX_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY",
        "GOOGLE_GENERATIVE_AI_API_KEY", "DEEPSEEK_API_KEY", "OPENCODE_API_KEY", "NVIDIA_API_KEY", "OPENCODE_MODEL")
KEYPAIR = os.path.join(machine.DATA, "agent-keys.json")

_keys: dict[str, str] | None = None
# Variável -> envelope aplicado; e o valor que ela tinha antes do painel (None = não existia), para voltar.
_applied: dict[str, dict] = {}
_before: dict[str, str | None] = {}
# As chaves com escopo abertas ("VAR@conta" ou "VAR@cliente:nome" -> valor), só em memória.
_escopadas: dict[str, str] = {}


def separar(nome: str) -> tuple[str, str | None]:
    """("ANTHROPIC_API_KEY", "empresa") de "ANTHROPIC_API_KEY@empresa"; sem "@", (nome, None)."""
    var, arroba, escopo = nome.partition("@")
    return var, (escopo if arroba else None)


def _das_formas() -> set[str]:
    """Os segredos que as formas de entrar das CLIs desta máquina declaram (autenticacao.py): só com o escopo de uma conta."""
    try:
        from . import autenticacao, clis
        return autenticacao.segredos_declarados(clis.todas())
    except Exception:  # noqa: BLE001 - sem os manifestos, só as de VARS
        return set()


def valido(nome: str) -> bool:
    """Uma variável de VARS, sozinha ou com escopo; ou o segredo de uma forma de entrar (Bedrock, Vertex...) com o escopo
    de uma conta. Nunca outra variável sem escopo: o painel não põe PATH nem nada no ambiente do worker."""
    var, escopo = separar(nome)
    if escopo is not None and not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,39}|cliente:[a-z][a-z0-9-]{0,40}", escopo):
        return False
    if var in VARS:
        return escopo is None or var != "OPENCODE_MODEL"
    return escopo is not None and not escopo.startswith("cliente:") and var in _das_formas()


def chave(var: str, conta: str | None = None, cliente: str | None = None, so_propria: bool = False) -> str | None:
    """A chave da variável para um passo: a da conta, a do cliente e, se o cliente não exige a dele, a sem escopo (do
    painel ou do .env, no ambiente do processo)."""
    if conta and (v := _escopadas.get(f"{var}@{conta}")):
        return v
    if cliente and (v := _escopadas.get(f"{var}@cliente:{cliente}")):
        return v
    if cliente and so_propria:
        return None
    return os.environ.get(var) or None


def da_conta(var: str, conta: str | None) -> str | None:
    """Só a chave da conta ("VAR@conta"), sem cair na sem escopo: a forma direta de uma conta usa a credencial dela."""
    return _escopadas.get(f"{var}@{conta}") if conta else None


def escopadas() -> list[str]:
    """Os nomes das chaves com escopo deste worker (nunca o valor)."""
    return sorted(_escopadas)


def valores_escopados() -> list[str]:
    """Os valores, para o portão tirar de URL e de log (gateway.segredos)."""
    return [v for v in _escopadas.values() if v]


def contas_com_chave() -> dict[str, list[str]]:
    """Conta -> as variáveis que ela tem no cofre ("VAR@conta"; o escopo de cliente fica de fora)."""
    out: dict[str, list[str]] = {}
    for nome in _escopadas:
        var, escopo = separar(nome)
        if escopo and not escopo.startswith("cliente:"):
            out.setdefault(escopo, []).append(var)
    return {c: sorted(v) for c, v in sorted(out.items())}


PARES = ("publicKey", "privateKey", "publicKeyPq", "privateKeyPq")


def _gravar_par(keys: dict) -> None:
    os.makedirs(os.path.dirname(KEYPAIR), exist_ok=True)
    tmp = KEYPAIR + ".tmp"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        json.dump(keys, f)
    os.replace(tmp, KEYPAIR)


def keypair() -> dict[str, str]:
    """O par X25519 e, com Node 24, o ML-KEM-768 (envelope v2, pós-quântico). O par antigo, só X25519, ganha o ML-KEM
    na primeira leitura em que o Node o tiver."""
    global _keys
    if _keys is None:
        if machine.installed() and os.path.exists(machine.STATE):
            state = json.load(open(machine.STATE, encoding="utf-8"))
            if not state.get("publicKeyPq") and (pq := machine.seal("keygen-pq", {})):
                state.update(pq)
                machine._save(state)
            _keys = {k: state[k] for k in PARES if state.get(k)}
        elif os.path.exists(KEYPAIR):
            _keys = json.load(open(KEYPAIR, encoding="utf-8"))
            if not _keys.get("publicKeyPq") and (pq := machine.seal("keygen-pq", {})):
                _keys.update(pq)
                _gravar_par(_keys)
        else:
            _keys = machine.seal("keygen", {})
            _gravar_par(_keys)
    return _keys


def public_key() -> str | None:
    try:
        return keypair()["publicKey"]
    except Exception as e:
        print(f"[agent-keys] sem par X25519 ({e}): as chaves do painel não chegam a este worker", flush=True)
        return None


def public_key_pq() -> str | None:
    try:
        return keypair().get("publicKeyPq")
    except Exception:
        return None


def abrir(envelope: dict) -> dict:
    k = keypair()
    return machine.seal("open", {"privateKey": k["privateKey"], "privateKeyPq": k.get("privateKeyPq"), "sealed": envelope})


def apply(sealed: dict[str, dict]) -> list[str]:
    """Aplica os envelopes do heartbeat (variável -> envelope). Devolve as variáveis que mudaram."""
    changed: list[str] = []
    for var, envelope in sealed.items():
        if not valido(var) or _applied.get(var) == envelope:
            continue
        try:
            value = abrir(envelope).get(var)
        except Exception as e:
            print(f"[agent-keys] não consegui abrir a chave {var} do painel: {e}", flush=True)
            continue
        if not isinstance(value, str) or not value:
            continue
        if separar(var)[1] is not None:
            _escopadas[var] = value  # com escopo: só para o passo da conta ou do cliente (chave())
        else:
            if var not in _before:
                _before[var] = os.environ.get(var)
            os.environ[var] = value
        _applied[var] = envelope
        changed.append(var)
    for var in [v for v in _applied if v not in sealed]:
        if separar(var)[1] is not None:
            _escopadas.pop(var, None)
            del _applied[var]
            changed.append(var)
            continue
        previous = _before.pop(var)
        if previous is None:
            os.environ.pop(var, None)
        else:
            os.environ[var] = previous
        del _applied[var]
        changed.append(var)
    return changed


def repassar(pedidos: list[dict], enviar, log=print) -> int:
    """Cifra as chaves do painel que este worker tem para os workers em que elas faltam (o orquestrador diz quais, no
    heartbeat) e manda só o envelope: enviar(destino, variável, envelope). Só a chave que veio do painel vai, nunca a
    do .env da máquina. Devolve quantas foram."""
    n = 0
    for p in pedidos or []:
        for var in p.get("vars") or []:
            valor = _escopadas.get(var) if separar(var)[1] is not None else os.environ.get(var)
            if var not in _applied or not valor or not p.get("public_key"):
                continue
            try:
                enviar(p["name"], var, machine.seal("seal", {"publicKey": p["public_key"], "publicKeyPq": p.get("public_key_pq"), "plain": {var: valor}}))
                n += 1
                log(f"[agent-keys] chave {var} do painel cifrada para {p['name']}")
            except Exception as e:
                log(f"[agent-keys] não consegui repassar {var} para {p.get('name')}: {e}")
    return n


# Como testar cada chave colada no painel: uma chamada só de leitura ao provedor (a lista de modelos). 401 ou 403 é chave
# inválida; outra resposta (rede, 429, 5xx) fica "não testada". Sem regra (o token OAuth do Claude Code, a assinatura do
# OpenCode, o modelo), não testa. No DW3, a chave da DeepSeek colada no painel respondia 401 e ninguém via.
TESTES = {
    # O saldo, não a lista de modelos: a lista responde com o saldo zerado (DW3, 03/11: "Insufficient Balance" nos passos).
    "DEEPSEEK_API_KEY": ("https://api.deepseek.com/user/balance", lambda k: {"Authorization": f"Bearer {k}"}),
    "OPENAI_API_KEY": ("https://api.openai.com/v1/models", lambda k: {"Authorization": f"Bearer {k}"}),
    "CODEX_API_KEY": ("https://api.openai.com/v1/models", lambda k: {"Authorization": f"Bearer {k}"}),
    "GEMINI_API_KEY": ("https://generativelanguage.googleapis.com/v1beta/models", lambda k: {"x-goog-api-key": k}),
    "GOOGLE_GENERATIVE_AI_API_KEY": ("https://generativelanguage.googleapis.com/v1beta/models", lambda k: {"x-goog-api-key": k}),
    "OPENROUTER_API_KEY": ("https://openrouter.ai/api/v1/key", lambda k: {"Authorization": f"Bearer {k}"}),
}
# A variável da chave -> o provedor do portão (gateway.PROVIDERS), para as leituras de limites.py.
PROVEDOR_DA_VAR = {"DEEPSEEK_API_KEY": "deepseek", "OPENAI_API_KEY": "openai", "CODEX_API_KEY": "openai",
                   "GEMINI_API_KEY": "gemini", "GOOGLE_GENERATIVE_AI_API_KEY": "gemini", "OPENROUTER_API_KEY": "openrouter",
                   "OPENCODE_API_KEY": "opencode", "ANTHROPIC_API_KEY": "anthropic"}
# A chave da assinatura do OpenCode (Go) não tem lista de modelos com chave nem consulta de uso: o teste é uma chamada de
# 1 token ao modelo do OPENCODE_MODEL (opencode-go/<modelo>). Assim a chave inválida e a cota do Go esgotada aparecem
# no painel sem um passo precisar bater nelas (DW3, 03/11).
OPENCODE_GO = "https://opencode.ai/zen/go/v1"
# De quanto em quanto tempo as chaves do painel são testadas de novo (a cota volta, ou acaba, sem a chave mudar).
TESTE_S = 1800.0
# Variável -> {"ok": True | False | None, "status", "erro", "em", "cota"}: vai no heartbeat (nunca a chave).
testes: dict[str, dict] = {}
_ultimo_teste = [0.0]


def _mensagem(corpo: bytes, valor: str) -> str:
    try:
        dado = json.loads(corpo or b"{}")
        erro = dado.get("error") if isinstance(dado, dict) else None
        texto = (erro.get("message") if isinstance(erro, dict) else erro) or (dado.get("message") if isinstance(dado, dict) else "")
    except ValueError:
        texto = corpo.decode("utf-8", "replace")
    texto = " ".join(str(texto or "").split()).replace(valor, "***")
    return texto[:160]


def _modelo_go(abrir) -> str | None:
    """O modelo do Go para o teste: o do OPENCODE_MODEL (opencode-go/<modelo>) ou o primeiro da lista de modelos do Go
    (que não pede chave). O teste vale com o worker em outro modelo padrão."""
    modelo = os.environ.get("OPENCODE_MODEL") or ""
    if modelo.startswith("opencode-go/"):
        return modelo.split("/", 1)[1]
    try:
        with abrir(urllib.request.Request(f"{OPENCODE_GO.rstrip('/')}/models", headers={"User-Agent": "vvbuilder-worker"}), timeout=15) as r:
            dados = json.loads(r.read() or b"{}").get("data") or []
        return next((m["id"] for m in dados if isinstance(m, dict) and m.get("id")), None)
    except Exception:  # noqa: BLE001 - sem lista, sem teste
        return None


def _pedido_opencode(valor: str, abrir) -> urllib.request.Request | None:
    if not (modelo := _modelo_go(abrir)):
        return None
    corpo = json.dumps({"model": modelo, "messages": [{"role": "user", "content": "ok"}], "max_tokens": 1}).encode()
    # O Go recusa com 400 a chamada sem x-opencode-session (a CLI manda uma por sessão): uma por teste.
    return urllib.request.Request(f"{OPENCODE_GO.rstrip('/')}/chat/completions", data=corpo, method="POST",
                                  headers={"Authorization": f"Bearer {valor}", "Content-Type": "application/json",
                                           "x-opencode-session": str(uuid.uuid4())})


# A lista de modelos da Anthropic responde com o crédito zerado: o teste limpava a cota que o passo tinha registrado e o
# passo que esperava a cota rodava de novo só para ouvir "credit balance is too low" (DW3, 04/11). Uma chamada de 1 token
# ao modelo do OPENCODE_MODEL (anthropic/<modelo>) ou ao de ANTHROPIC_TESTE_MODELO vê o crédito.
ANTHROPIC_TESTE_MODELO = "claude-haiku-4-5"


def _pedido_anthropic(valor: str) -> urllib.request.Request:
    modelo = os.environ.get("OPENCODE_MODEL") or ""
    modelo = modelo.split("/", 1)[1] if modelo.startswith("anthropic/") else ANTHROPIC_TESTE_MODELO
    corpo = json.dumps({"model": modelo, "max_tokens": 1, "messages": [{"role": "user", "content": "ok"}]}).encode()
    return urllib.request.Request("https://api.anthropic.com/v1/messages", data=corpo, method="POST",
                                  headers={"x-api-key": valor, "anthropic-version": "2023-06-01", "Content-Type": "application/json"})


def testar(var: str, valor: str, abrir=urllib.request.urlopen, registrar: bool = True) -> dict | None:
    """Testa a chave no provedor; None quando a variável não tem teste. registrar=False (a chave de uma conta ou de um
    cliente) não grava a janela do plano em limites.py, que é da chave sem escopo."""
    var = separar(var)[0]
    if not valor:
        return None
    if var == "OPENCODE_API_KEY":
        if (pedido := _pedido_opencode(valor, abrir)) is None:
            return None
        pedido.add_header("User-Agent", "vvbuilder-worker")
    elif var == "ANTHROPIC_API_KEY":
        pedido = _pedido_anthropic(valor)
        pedido.add_header("User-Agent", "vvbuilder-worker")
    elif var in TESTES:
        url, cabecalhos = TESTES[var]
        pedido = urllib.request.Request(url, headers={**cabecalhos(valor), "User-Agent": "vvbuilder-worker"})
    else:
        return None
    em = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    prov = PROVEDOR_DA_VAR.get(var)
    lim = prov if registrar else None
    try:
        with abrir(pedido, timeout=30) as r:
            status = getattr(r, "status", 200)
            if lim:
                limites.da_resposta(prov, status, getattr(r, "headers", None) or {})
            if prov in ("deepseek", "openrouter"):
                # O saldo e o crédito do plano (limites.py): a DeepSeek sem saldo é a cota esgotada.
                saldo = limites.do_saldo(prov, _ler(r))
                if lim:
                    limites.registrar(saldo)
                if prov == "deepseek" and any(l["bloqueado"] for l in saldo):
                    return {"ok": False, "cota": True, "status": status, "erro": "cota esgotada (saldo da DeepSeek indisponível)", "em": em}
            return {"ok": True, "status": status, "erro": None, "em": em}
    except urllib.error.HTTPError as e:
        corpo = e.read() if hasattr(e, "read") else b""
        if lim:
            limites.da_resposta(prov, e.code, getattr(e, "headers", None) or {}, corpo.decode("utf-8", "replace"))
        from .agents import COTA  # aqui: o agents carrega o resto do worker

        if COTA.search(corpo.decode("utf-8", "replace")):
            return {"ok": False, "cota": True, "status": e.code, "erro": f"cota esgotada ({e.code}: {_mensagem(corpo, valor)})", "em": em}
        if e.code in (401, 403):
            return {"ok": False, "status": e.code, "erro": f"inválida ({e.code}: {_mensagem(corpo, valor)})", "em": em}
        return {"ok": None, "status": e.code, "erro": f"não testada ({e.code}: {_mensagem(corpo, valor)})", "em": em}
    except Exception as e:  # noqa: BLE001 - rede fora: a chave fica sem veredito
        return {"ok": None, "status": None, "erro": f"não testada ({type(e).__name__})", "em": em}


def _ler(r) -> bytes:
    try:
        return r.read() or b""
    except (AttributeError, OSError):
        return b""


def testar_de_novo(log=print, agora: float | None = None) -> bool:
    """De TESTE_S em TESTE_S, testa de novo as chaves (testaveis: a cota acaba ou volta sem a chave mudar)."""
    agora = time.monotonic() if agora is None else agora
    if not (vars_ := testaveis()) or agora - _ultimo_teste[0] < TESTE_S:
        return False
    testar_mudadas(vars_, log)
    return True


def testaveis() -> list[str]:
    """As chaves do painel e as do ambiente do worker que têm teste: a cota da DEEPSEEK_API_KEY do env só saía de
    cotas.ativas depois de COTA_AVISO_H, mesmo com o saldo recarregado (DW3, 05/11)."""
    return sorted(set(_applied) | {v for v in (*TESTES, "OPENCODE_API_KEY", "ANTHROPIC_API_KEY") if os.environ.get(v)})


def testar_mudadas(changed: list[str], log=print) -> None:
    """Testa, em segundo plano, as chaves que o heartbeat acabou de aplicar; a tirada sai da lista."""
    _ultimo_teste[0] = time.monotonic()

    def rodar() -> None:
        for var in changed:
            escopo = separar(var)[1]
            valor = _escopadas.get(var) if escopo is not None else os.environ.get(var)
            if var not in _applied and not valor:
                testes.pop(var, None)
                continue
            if (t := testar(var, valor or "", registrar=escopo is None)) is not None:
                antes = testes.get(var) or {}
                testes[var] = t
                if t["ok"] is False and antes.get("erro") != t["erro"]:
                    log(f"[agent-keys] a chave {var} do painel foi recusada pelo provedor: {t['erro']}")
    threading.Thread(target=rodar, daemon=True).start()
