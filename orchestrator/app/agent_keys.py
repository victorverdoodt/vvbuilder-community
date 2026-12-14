"""Chaves dos agentes coladas no painel, cifradas no navegador para cada worker.

O worker manda no heartbeat a chave pública X25519 dele e, com Node 24, a ML-KEM-768. O painel (static/envelope.js)
cifra a chave do modelo para cada worker com o mesmo envelope que as máquinas usam entre si (X25519 + HKDF-SHA256 +
AES-256-GCM, seal.mjs; v2 com o ML-KEM-768 junto, pós-quântico, quando o worker tem a chave) e manda só os envelopes. Aqui eles ficam guardados e voltam na resposta do heartbeat; o orquestrador não tem a chave privada de
nenhum worker e não consegue abrir. Um worker que aparecer depois (ou que não estava na lista quando a chave foi colada)
recebe a chave de um worker que já a tem: no heartbeat, o orquestrador diz a quem falta (repassar), o worker cifra a
chave para a chave pública de quem falta e devolve só o envelope (repassada_de). Colar uma vez vale para todas as
máquinas, sem o orquestrador ver a chave (pedido do Victor, 03/11: a ANTHROPIC_API_KEY só no operador).

Chave por conta e por cliente (cofre de chaves de IA, 09/12): o nome pode levar um escopo depois do "@".
"ANTHROPIC_API_KEY@empresa" é a chave da conta "empresa" (a conta do tipo chave em contas.py, ou uma conta de login de
WORKER_LOGIN_CONTAS que passa a usar a API), e "ANTHROPIC_API_KEY@cliente:acme" é a do cliente acme. O worker não põe a
chave com escopo no ambiente: o portão escolhe pelo passo, nesta ordem: a da conta da rota, a do cliente do job e a sem
escopo (a do .env ou a do painel). Com "so_chave_propria" nos tetos do cliente, o job dele não cai na sem escopo.
"""

from __future__ import annotations

import re

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from . import db, extensoes

router = APIRouter()

# As mesmas de worker/vvbuilder_worker/agent_keys.py.
VARS = ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "OPENAI_API_KEY", "CODEX_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY",
        "GOOGLE_GENERATIVE_AI_API_KEY", "DEEPSEEK_API_KEY", "OPENCODE_API_KEY", "NVIDIA_API_KEY", "OPENCODE_MODEL")
B64 = re.compile(r"[A-Za-z0-9+/=]+")
# O escopo depois do "@": a conta (o mesmo id de contas.ID) ou "cliente:<nome>" (clients.NAME).
ESCOPO = re.compile(r"^(?:[a-z0-9][a-z0-9._-]{0,39}|cliente:[a-z][a-z0-9-]{0,40})$")


def separar(nome: str) -> tuple[str, str | None]:
    """("ANTHROPIC_API_KEY", "empresa") de "ANTHROPIC_API_KEY@empresa"; sem "@", (nome, None)."""
    var, arroba, escopo = nome.partition("@")
    return var, (escopo if arroba else None)


def valido(nome: str) -> bool:
    """Uma variável de VARS, sozinha ou com um escopo de conta ou de cliente (o modelo do OpenCode não tem escopo); ou o
    segredo de uma forma de entrar das CLIs (Bedrock, Vertex, gateway..., autenticacao.py) com o escopo de uma conta."""
    var, escopo = separar(nome)
    if var in VARS:
        return escopo is None or (var != "OPENCODE_MODEL" and bool(ESCOPO.match(escopo)))
    from . import autenticacao
    return escopo is not None and not escopo.startswith("cliente:") and bool(ESCOPO.match(escopo)) and var in autenticacao.segredos_declarados()


def escopos() -> dict:
    """O que o painel oferece no escopo: as contas (cadastradas e geradas) e os clientes."""
    from . import contas  # aqui: contas importa o roteador, que carrega o resto
    try:
        ids = sorted({c["id"] for c in contas.todas()})
    except Exception:  # noqa: BLE001 - sem a lista, o painel aceita o escopo escrito
        ids = []
    return {"contas": ids, "clientes": [r["name"] for r in db.q("SELECT name FROM clients ORDER BY name")]}

SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_keys (
  worker text NOT NULL,
  var text NOT NULL,
  sealed jsonb NOT NULL,
  set_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (worker, var)
);
ALTER TABLE agent_keys ADD COLUMN IF NOT EXISTS repassada_de text;
"""


def init() -> None:
    with db.pool.connection() as c:
        c.execute(SCHEMA, prepare=False)


def recipients() -> list[dict]:
    """Os workers que mandaram chave pública e não foram revogados."""
    revogadas = extensoes.revogadas()  # as máquinas pareadas revogadas (nuvem); no motor sozinho, nenhuma
    return [w for w in db.q("""SELECT w.name, w.info->>'public_key' AS public_key, w.info->>'public_key_pq' AS public_key_pq, w.last_seen, coalesce(w.info->'chaves', '{}'::jsonb) AS chaves,
                                      coalesce(now() - w.last_seen < interval '30 seconds', false) AS online
                               FROM workers w WHERE coalesce(w.info->>'public_key', '') <> '' ORDER BY w.name""")
            if w["name"] not in revogadas]


def invalidas() -> list[dict]:
    """As chaves do painel que o provedor recusou (401, 403) no teste do worker, nos workers vistos na última hora."""
    out = []
    for w in db.q("""SELECT w.name, w.info->'chaves' AS chaves, array(SELECT var FROM agent_keys k WHERE k.worker = w.name) AS vars
                     FROM workers w WHERE w.last_seen > now() - interval '1 hour' ORDER BY w.name"""):
        for var, t in sorted((w["chaves"] or {}).items()):
            if var in (w["vars"] or []) and isinstance(t, dict) and t.get("ok") is False and not t.get("cota"):
                out.append({"worker": w["name"], "var": var, "erro": str(t.get("erro") or "")[:200], "em": t.get("em")})
    return out


def for_worker(name: str) -> dict[str, dict]:
    return {r["var"]: r["sealed"] for r in db.q("SELECT var, sealed FROM agent_keys WHERE worker = %s", name)}


def a_repassar(giver: str) -> list[dict]:
    """As chaves do painel que este worker tem e que faltam em outro worker com chave pública (e não revogado):
    [{name, public_key, vars}]. O worker cifra cada uma para a chave pública de quem falta."""
    tem = [r["var"] for r in db.q("SELECT var FROM agent_keys WHERE worker = %s ORDER BY var", giver)]
    if not tem:
        return []
    out = []
    for w in recipients():
        if w["name"] == giver:
            continue
        faltam = [v for v in tem if not db.one("SELECT 1 FROM agent_keys WHERE worker = %s AND var = %s", w["name"], v)]
        if faltam:
            # Com a chave ML-KEM de quem falta, o worker cifra no envelope v2 (pós-quântico).
            out.append({"name": w["name"], "public_key": w["public_key"], "vars": faltam,
                        **({"public_key_pq": w["public_key_pq"]} if w.get("public_key_pq") else {})})
    return out


def valid_envelope(e: object) -> bool:
    """v1: X25519; v2: X25519 + ML-KEM-768, com o texto cifrado do ML-KEM (1088 bytes) em ct (seal.mjs)."""
    if not isinstance(e, dict) or e.get("v") not in (1, 2):
        return False
    sizes = {"epk": 64, "iv": 32, "tag": 32, "data": 16384, **({"ct": 1452} if e["v"] == 2 else {})}
    return all(isinstance(e.get(k), str) and 0 < len(e[k]) <= n and B64.fullmatch(e[k]) for k, n in sizes.items())


@router.get("/api/agent-keys")
def list_keys():
    from . import autenticacao
    # vars_das_formas: os segredos das formas de entrar (só com o escopo de uma conta), para o painel oferecer.
    return {"vars": list(VARS), "vars_das_formas": sorted(autenticacao.segredos_declarados() - set(VARS)), "workers": recipients(), "escopos": escopos(),
            "keys": db.q("SELECT worker, var, set_at, repassada_de FROM agent_keys ORDER BY var, worker")}


class Sealed(BaseModel):
    # Worker -> envelope cifrado para a chave pública dele.
    sealed: dict[str, dict]


class Repasse(BaseModel):
    de: str = Field(max_length=200)
    sealed: dict


@router.post("/api/worker/agent-keys/{dest}/{var}")
def repassar(dest: str, var: str, body: Repasse, request: Request):
    """Um worker que tem a chave do painel a cifrou para outro que não tem. Só entra se o remetente tem a chave no
    painel e se ainda falta no destino (a colada no painel depois passa por cima)."""
    extensoes.conferir_nome(extensoes.identidade(request), body.de)
    if not valido(var):
        raise HTTPException(422, f"Variável desconhecida: {var}.")
    if not valid_envelope(body.sealed):
        raise HTTPException(422, "Envelope inválido.")
    if not db.one("SELECT 1 FROM agent_keys WHERE worker = %s AND var = %s", body.de, var):
        raise HTTPException(409, f"{body.de} não tem a chave {var} do painel.")
    if dest == body.de or dest not in {w["name"] for w in recipients()}:
        raise HTTPException(422, f"O worker {dest} não tem chave pública (ou foi revogado).")
    if not db.one("""INSERT INTO agent_keys (worker, var, sealed, repassada_de) VALUES (%s, %s, %s, %s)
                     ON CONFLICT (worker, var) DO NOTHING RETURNING worker""", dest, var, db.j(body.sealed), body.de):
        return {"ok": False}
    db.log("orchestrator", f"chave {var} do painel repassada de {body.de} para {dest} (cifrada para {dest}; o orquestrador não abre)")
    return {"ok": True}


@router.put("/api/agent-keys/{var}")
def set_key(var: str, body: Sealed):
    if not valido(var):
        raise HTTPException(422, f"Variável desconhecida: {var}. Use uma de {', '.join(VARS)}, com @<conta> ou "
                                 "@cliente:<nome> no fim para a chave de uma conta ou de um cliente.")
    if not body.sealed:
        raise HTTPException(422, "Nenhum worker para receber a chave.")
    known = {w["name"] for w in recipients()}
    for worker, envelope in body.sealed.items():
        if worker not in known:
            raise HTTPException(422, f"O worker {worker} não tem chave pública (ou foi revogado).")
        if not valid_envelope(envelope):
            raise HTTPException(422, f"Envelope inválido para {worker}: a chave tem que sair cifrada do navegador.")
    for worker, envelope in body.sealed.items():
        db.q("""INSERT INTO agent_keys (worker, var, sealed) VALUES (%s, %s, %s)
                ON CONFLICT (worker, var) DO UPDATE SET sealed = EXCLUDED.sealed, set_at = now(), repassada_de = NULL""",
             worker, var, db.j(envelope))
    db.log("orchestrator", f"chave {var} definida no painel, cifrada para {', '.join(sorted(body.sealed))}")
    return {"ok": True}


@router.delete("/api/agent-keys/{var}")
def delete_key(var: str):
    if not valido(var):
        raise HTTPException(422, f"Variável desconhecida: {var}.")
    db.q("DELETE FROM agent_keys WHERE var = %s", var)
    volta = "a sem escopo" if separar(var)[1] else "a do .env, se houver"
    db.log("orchestrator", f"chave {var} tirada do painel; os workers voltam para {volta}")
    return {"ok": True}
