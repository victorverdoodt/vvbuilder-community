"""As formas de entrar de cada CLI (o "autenticacao" do manifesto, clis.py), e como o passo usa a da conta escolhida.

Cada CLI aceita várias formas: a assinatura pelo login da própria CLI, um token longo, a chave de API, um gateway, a
nuvem (Bedrock, Vertex, Foundry)... O manifesto lista todas, e o painel do VVBuilder monta a tela de contas a partir
delas: uma conta é uma CLI, uma forma e o que a forma pede (a pasta de login, os segredos no cofre, os campos).

    {"id": "bedrock", "rotulo": "Amazon Bedrock (chave de API)", "forma": "direto", "cobranca": "nuvem",
     "descricao": "...", "gerar": "onde conseguir a credencial",
     "segredos": [{"var": "AWS_BEARER_TOKEN_BEDROCK", "rotulo": "Chave de API do Bedrock"}],
     "campos": [{"var": "AWS_REGION", "rotulo": "Região", "exemplo": "us-east-1"}],
     "fixos": {"CLAUDE_CODE_USE_BEDROCK": "1"}, "hosts": ["bedrock-runtime.*.amazonaws.com"], "janelas": [], "aviso": ""}

As formas:

- login: a pasta de login da conta, montada no sandbox; a CLI renova o token ali (login_cli.py). "entrar" é o comando
  que a pessoa roda uma vez no terminal da máquina, com {pasta} no lugar da pasta da conta.
- chave: o segredo fica no cofre (agent_keys.py, "VAR@conta") e passa pelo portão (gateway.py): a CLI recebe o token
  do job, nunca a chave. Só vale para as variáveis que o portão troca.
- direto: a CLI fala com o provedor sem o portão (a nuvem assina o pedido, ou o gateway é da pessoa). O segredo sai do
  cofre para o ambiente da CLI no passo daquela conta, e o sandbox alcança só os hosts da forma. O agente consegue ler
  o segredo: o painel avisa.

"campos" são valores sem segredo (região, projeto, URL), gravados na conta, no painel. "fixos" vão sempre. Um segredo
com "arquivo": true (a conta de serviço do Google) vira um arquivo só do passo, e a variável aponta para ele.
Só as variáveis declaradas aqui entram no ambiente: o painel não escolhe variável nenhuma.
"""

from __future__ import annotations

import os
import re
import tempfile
from urllib.parse import urlparse

FORMAS = ("login", "chave", "direto")
COBRANCAS = ("assinatura", "api", "nuvem", "gratis", "local")
ID = re.compile(r"^[a-z][a-z0-9-]{0,39}$")
VAR = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
HOST = re.compile(r"^[a-z0-9*][a-z0-9*.-]{0,252}$")
MAX_METODOS = 20


def _t(v, n: int = 300) -> str:
    return v.strip()[:n] if isinstance(v, str) else ""


def _vars(lista, com_arquivo: bool = False) -> list[dict]:
    out = []
    for x in lista if isinstance(lista, list) else []:
        x = {"var": x} if isinstance(x, str) else x
        if not isinstance(x, dict) or not VAR.match(str(x.get("var") or "")):
            continue
        item = {"var": x["var"], "rotulo": _t(x.get("rotulo"), 120) or x["var"]}
        if _t(x.get("exemplo"), 200):
            item["exemplo"] = _t(x["exemplo"], 200)
        if x.get("opcional"):
            item["opcional"] = True
        if com_arquivo and x.get("arquivo"):
            item["arquivo"] = True
        out.append(item)
    return out


def validar(lista) -> list[dict]:
    """Os métodos do manifesto que servem, normalizados; os que não servem ficam de fora."""
    out, ids = [], set()
    for m in (lista if isinstance(lista, list) else [])[:MAX_METODOS]:
        if not isinstance(m, dict) or not ID.match(str(m.get("id") or "")) or m["id"] in ids or m.get("forma") not in FORMAS:
            continue
        ids.add(m["id"])
        fixos = {k: _t(v, 200) for k, v in (m.get("fixos") or {}).items() if VAR.match(str(k)) and isinstance(v, str)} \
            if isinstance(m.get("fixos"), dict) else {}
        n = {"id": m["id"], "rotulo": _t(m.get("rotulo"), 120) or m["id"], "forma": m["forma"],
             "cobranca": m.get("cobranca") if m.get("cobranca") in COBRANCAS else "api",
             "descricao": _t(m.get("descricao"), 600), "segredos": _vars(m.get("segredos"), True), "campos": _vars(m.get("campos")),
             "fixos": fixos, "hosts": [h for h in (m.get("hosts") or []) if isinstance(h, str) and HOST.match(h)][:20],
             "janelas": [j for j in (m.get("janelas") or []) if isinstance(j, str) and len(j) <= 20][:6]}
        for k in ("entrar", "gerar", "aviso"):
            if _t(m.get(k), 600):
                n[k] = _t(m[k], 600)
        if isinstance(m.get("host_de"), str) and VAR.match(m["host_de"]):
            n["host_de"] = m["host_de"]
        if n["forma"] == "chave" and not n["segredos"]:
            continue
        out.append(n)
    return out


def metodo(cli: dict | None, mid: str | None) -> dict | None:
    return next((m for m in (cli or {}).get("autenticacao") or [] if m["id"] == mid), None)


def segredos_declarados(clis_: dict[str, dict]) -> set[str]:
    """As variáveis secretas de todas as formas das CLIs desta máquina: as que o cofre aceita com o escopo de uma conta."""
    return {s["var"] for c in clis_.values() for m in c.get("autenticacao") or [] for s in m["segredos"]}


def para_heartbeat(clis_: dict[str, dict]) -> dict[str, dict]:
    """O catálogo que o orquestrador mostra no painel: por CLI, o rótulo, se aceita várias contas de login e as formas."""
    return {cid: {"rotulo": c["rotulo"], "adaptador": c["adaptador"], "origem": c.get("origem", ""),
                  "varias_contas": bool(c.get("login") and c["login"].get("variavel")),
                  "pasta": (c.get("login") or {}).get("pasta"), "metodos": c.get("autenticacao") or []}
            for cid, c in clis_.items()}


def hosts(m: dict, config: dict) -> list[str]:
    """Os hosts que o sandbox alcança na forma direta: os da forma e o da URL do campo host_de."""
    out = list(m.get("hosts") or [])
    if (var := m.get("host_de")) and (h := urlparse(str(config.get(var) or "")).hostname):
        out.append(h)
    return out


def ambiente(m: dict, config: dict, segredo) -> tuple[dict[str, str], list[str]]:
    """O ambiente da CLI na forma direta: os fixos, os campos da conta e os segredos (segredo(var) -> valor, do cofre).
    Devolve também as variáveis que faltam (segredo ou campo obrigatório sem valor): com falta, a conta não está pronta."""
    env, faltam = dict(m.get("fixos") or {}), []
    for c in m.get("campos") or []:
        v = str(config.get(c["var"]) or "").strip()
        if v:
            env[c["var"]] = v
        elif not c.get("opcional"):
            faltam.append(c["var"])
    for s in m.get("segredos") or []:
        v = segredo(s["var"])
        if v:
            env[s["var"]] = v
        elif not s.get("opcional"):
            faltam.append(s["var"])
    return env, faltam


def materializar(m: dict, env: dict[str, str], pasta: str | None = None) -> dict[str, str]:
    """O segredo "arquivo" (a conta de serviço do Google) vai para um arquivo só do passo, legível só pelo dono, e a
    variável passa a apontar para ele."""
    out = dict(env)
    for s in m.get("segredos") or []:
        if s.get("arquivo") and out.get(s["var"]) and not os.path.isfile(out[s["var"]]):
            fd, caminho = tempfile.mkstemp(prefix="vvbuilder-cred-", suffix=".json", dir=pasta)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(out[s["var"]])
            os.chmod(caminho, 0o600)
            out[s["var"]] = caminho
    return out
