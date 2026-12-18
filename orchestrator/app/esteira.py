"""A esteira de cada cliente num arquivo: esteira.yaml.

O arquivo descreve, para cada repositório do cliente, a esteira inteira, como um workflow do GitHub Actions: o que
dispara um job (gatilho), as etapas em ordem (desenvolver, staging, promover, aprovar, produção, tag), quem aprova
o código (humano ou automático a partir de um score) e o que os sinais do VVCloud viram (análise ou nada; defeito vira
desenvolvimento ou só issue; problema de operação vira alerta ou fica no painel). Aplicar o arquivo grava tudo isso
nos repositórios do VVBuilder; exportar devolve o arquivo da configuração que está valendo, com cada etapa explicada
num comentário. O mesmo arquivo serve aos dois modos: com "cliente" (1xN, ou 1x1 com cliente cadastrado) ou sem ele
(1x1 sem cadastro, os repositórios sem cliente).

    GET /api/esteira.yaml?cliente=acme                     o arquivo da esteira que está valendo
    PUT /api/esteira?simular=true   (corpo: o arquivo)       o que mudaria, sem gravar
    PUT /api/esteira                (corpo: o arquivo)       aplica; tudo ou nada

Só algumas sequências de etapas existem no código (pipeline.py e graph.py); as outras são recusadas com a lista das
que valem. JSON também é YAML, então o arquivo pode ser .json.

Este arquivo tem as constantes e as regras efetivas de cada repositório; a validação mora no esteira_validacao, o
caminho entre o arquivo e o banco (com a explicação e o YAML) no esteira_arquivo e o aplicar com as rotas no
esteira_aplicar. Tudo volta para cá no fim do arquivo, e eles chamam um ao outro por esteira.X, como no graph.py.
"""

from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter

from . import db, github, roteador  # noqa: F401 - os testes trocam esteira.X

router = APIRouter()

SCHEMA = """
-- Regras da esteira por repositório (esteira.yaml): {"regras": {default_agent, max_fixes, require_approval,
-- auto_approve_score}, "sinais": {...}}. Sem a chave, valem as regras do painel e os sinais padrão.
ALTER TABLE repos ADD COLUMN IF NOT EXISTS esteira jsonb;
-- O que a esteira tem do cliente inteiro (hoje, os limites da telemetria do VVCloud dele). cliente '' = sem cliente.
CREATE TABLE IF NOT EXISTS esteiras (
  cliente text PRIMARY KEY,
  doc jsonb NOT NULL DEFAULT '{}',
  updated_at timestamptz NOT NULL DEFAULT now()
);
"""

def init() -> None:
    db.script(SCHEMA)


DAILY_MAX = 10
OPS_LABEL = os.environ.get("VVBUILDER_OPS_LABEL", "vvbuilder-operacao").strip()

NAME = re.compile(r"^[a-z][a-z0-9-]{0,40}$")
BRANCH = re.compile(r"^[\w./-]{1,100}$")
REPO = re.compile(r"^[\w.-]+/[\w.-]+$")

ETAPAS = ("desenvolver", "staging", "promover", "aprovar", "producao", "tag")
# As esteiras que o código sabe rodar, pela sequência de etapas.
SEQUENCIAS = {
    ("desenvolver",): "só o PR",
    ("desenvolver", "staging", "aprovar", "producao"): "serviço no VVCloud (produção pelo PR do job) ou no Kubernetes (a imagem testada)",
    ("desenvolver", "staging", "promover", "aprovar", "producao"): "serviço com deploy por branch (VVCloud ou GitHub Actions)",
    ("desenvolver", "tag"): "app de celular, tag direto na branch de trabalho",
    ("desenvolver", "aprovar", "tag"): "app de celular com aprovação, sem promoção",
    ("desenvolver", "promover", "tag"): "app de celular, tag direto",
    ("desenvolver", "promover", "aprovar", "tag"): "app de celular com aprovação no VVCloud",
}
SINAIS = ("incidente", "erro_de_log", "telemetria")
# O que fazer com um sinal: analisar (o agente lê o sinal e o código e decide entre defeito, operação e nada), alerta
# (vai direto para a operação, sem agente) ou ignorar (fica só no painel do VVCloud).
ACOES = ("analisar", "alerta", "ignorar")
# Os tipos de alerta da telemetria do VVCloud (Telemetry.cs), pelo nome do arquivo.
TELEMETRIA = {"fora_do_ar": "health", "lentidao": "latency", "memoria": "memory", "conexoes": "connections", "bloqueios": "locks",
              "consulta_longa": "long_query", "consulta_lenta": "slow_query", "rota_lenta": "route_latency", "rota_com_erros": "route_errors"}
SINAIS_PADRAO = {"incidente": "analisar", "erro_de_log": "analisar", "telemetria": {k: "analisar" for k in TELEMETRIA},
                 "ambientes": None, "limite_por_dia": DAILY_MAX, "defeito": "desenvolver", "operacao": "issue"}
# Limites da telemetria do VVCloud do cliente (esteira: telemetria.limites) e a variável de cada um no VVCloud. Quem os
# aplica é o Terraform do VVCloud do cliente (extra_env), que lê o mesmo arquivo; o VVBuilder só valida e guarda.
LIMITES = {"lentidao_ms": ("VVCLOUD_TELEMETRY_SLOW_MS", 2000), "memoria": ("VVCLOUD_TELEMETRY_MEMORY", 0.9),
           "conexoes": ("VVCLOUD_TELEMETRY_CONNECTIONS", 0.8), "bloqueios": ("VVCLOUD_TELEMETRY_LOCKS", 5),
           "consulta_longa_s": ("VVCLOUD_TELEMETRY_LONG_QUERY_S", 300), "consulta_lenta_ms": ("VVCLOUD_TELEMETRY_SLOW_QUERY_MS", 500),
           "consulta_lenta_execucoes": ("VVCLOUD_TELEMETRY_SLOW_QUERY_CALLS", 10), "rota_p95_ms": ("VVCLOUD_TELEMETRY_ROUTE_P95_MS", 1000),
           "rota_erros": ("VVCLOUD_TELEMETRY_ROUTE_ERRORS", 0.05), "rota_min_requisicoes": ("VVCLOUD_TELEMETRY_ROUTE_MIN_REQUESTS", 20),
           "intervalo_s": ("VVCLOUD_TELEMETRY_INTERVAL_S", 60),
           # Guarda depois do deploy de produção (VVCloud DeployGuard.cs): minutos de observação (0 desliga), erros de log
           # novos que revertem e quantas vezes o 5xx ou o p95 de antes.
           "reverter_min": ("VVCLOUD_DEPLOY_GUARD_MIN", 15), "reverter_erros": ("VVCLOUD_DEPLOY_GUARD_ERRORS", 5),
           "reverter_fator": ("VVCLOUD_DEPLOY_GUARD_FACTOR", 2)}


# "auto": o roteador (roteador.py) escolhe a CLI e o modelo de cada passo pela dificuldade da tarefa.
CLIS = ("claude-code", "codex", "gemini", "opencode", "simulado", "auto")
# As CLIs que falam ACP, configuradas no worker (worker acp.py): o id é acp-<nome>.
ACP = re.compile(r"^acp-[a-z0-9][\w.-]{0,40}$")


def e_cli(nome: object) -> bool:
    return isinstance(nome, str) and (nome in CLIS or bool(ACP.match(nome)))
MODELO = re.compile(r"^[\w.:/@-]{1,100}$")
# Passos do worker em que um agente roda, e o papel da esteira que diz qual agente é.
PAPEL = {"plan": "desenvolver", "code": "desenvolver", "fix": "desenvolver", "analyze": "analisar"}
# O mandato do agente, além da persona: cada um vira uma seção no começo fixo do prompt (o que vem antes do pedido).
MANDATO = {"comunicacao": "Como falar com quem pediu", "escopo": "O que é e o que não é seu", "entrega": "Como entregar"}
MANDATO_MAX = 1500
# Como o texto do agente entra no prompt de sistema da CLI (agentes.<nome>.prompt_sistema): por cima do da CLI ou no lugar.
PROMPT_SISTEMA = ("anexar", "substituir")
# "cli" fica com o prompt da CLI e desliga o prompt próprio do Coder (sistema_padrao) para o agente.
PROMPT_SISTEMA_CLI = "cli"
SISTEMA_MAX = 20000
# O prompt próprio do Coder (prompts/sistema_coder.md): no Claude Code, o code e o fix rodam com ele no lugar do prompt de
# código da CLI quando o agente da esteira não diz outra coisa. Medido em 14/12 (scripts/sistema_coder, Sonnet, 10 casos do
# benchmark × 3 rodadas): o mesmo acerto (30/30 nos dois), 11% mais barato, saída 16% menor, e 2 escritas pelo shell
# negadas contra 14. Mecanismo "sistema_coder" (mecanismos.py), ligado por padrão.
PASSOS_SISTEMA_CODER = ("code", "fix")
CLIS_SISTEMA_CODER = ("claude-code",)
MARCA_SISTEMA_CLI = "_sistema_cli"


class Invalido(Exception):
    pass


# ------------------------------------------------------------------ regras efetivas (usadas pelo resto do orquestrador)

def regras(repo: str | None) -> dict:
    """As regras do painel com as do repositório por cima (esteira.yaml, etapa desenvolver)."""
    s = db.settings()
    gravado = "default_agent" in s and s["default_agent"] != db.DEFAULT_SETTINGS["default_agent"]
    if repo:
        row = db.one("SELECT esteira FROM repos WHERE name = %s", repo)
        do_repo = ((row or {}).get("esteira") or {}).get("regras") or {}
        gravado = gravado or "default_agent" in do_repo
        s.update(do_repo)
    # agente_padrao: o "simulado" que ninguém escolheu (o padrão de fábrica) pode dar lugar a uma CLI pronta.
    s["_agente_de_fabrica"] = not gravado
    return s


# A ordem em que o padrão de fábrica ("simulado") dá lugar a uma CLI de verdade pronta num worker online.
PREFERIDAS = ("claude-code", "codex", "acp-copilot", "gemini", "opencode")


def agente_padrao(repo: str | None, s: dict | None = None) -> str:
    """O agente de um trabalho novo sem agente escolhido: o default_agent das regras. O "simulado" de fábrica (o painel
    não gravou outro agente e a esteira do repositório não declara um) dá lugar à primeira CLI pronta nos workers online:
    na instalação local com o login da CLI, "Agente padrão" rodava o simulado com o Claude Code pronto. Quem quer o
    simulado mesmo assim o escolhe na execução ou na esteira do repositório. Com o relay ativo (relay_modo.py) e o kit
    acp-relay pronto, o padrão de fábrica vira "acp-relay"."""
    s = s if s is not None else regras(repo)
    agente = s["default_agent"]
    if agente != "simulado" or not s.get("_agente_de_fabrica"):
        return agente
    workers = db.q("SELECT info FROM workers WHERE now() - last_seen < interval '30 seconds'")
    prontas = {c.get("id") for w in workers for c in ((w.get("info") or {}).get("capabilities") or [])
               if c.get("installed") and c.get("configured")}
    # Só o relay opera (relay_modo.py): com o relay ativo e o kit pronto, o trabalho sem agente vai para o chat.
    from . import relay_modo
    if relay_modo.RELAY in prontas and relay_modo.ativo():
        return relay_modo.RELAY
    return next((a for a in PREFERIDAS if a in prontas), agente)


def perfil(repo: str | None, papel: str) -> dict | None:
    """O agente declarado na esteira para o papel (desenvolver ou analisar): {nome, cli, modelo, persona, prompt_sistema,
    sistema}."""
    row = db.one("SELECT esteira FROM repos WHERE name = %s", repo) if repo else None
    return (((row or {}).get("esteira") or {}).get("agentes") or {}).get(papel)


def aplicar_perfil(job: dict, step: str, extra: dict) -> tuple[dict, dict]:
    """graph.dispatch: o modelo e a persona do agente da esteira entram no passo, se a CLI do job é a dele (quem
    escolheu outra CLI no painel roda a CLI pura)."""
    papel = PAPEL.get(step)
    p = perfil(job["repo"], papel) if papel else None
    if not p or p.get("cli") != job.get("agent"):
        return {}, extra
    extra = dict(extra)
    if p.get("prompt_sistema") == PROMPT_SISTEMA_CLI:
        extra[MARCA_SISTEMA_CLI] = True
    abertura = mandato(p)
    if p.get("prompt_sistema") in PROMPT_SISTEMA:
        # O texto e o mandato vão ao prompt de sistema da CLI (o worker aplica do jeito de cada uma, adaptadores.py), e o
        # pedido fica só com o trabalho.
        texto = "\n\n".join(t for t in (p.get("sistema"), abertura) if t)
        if texto:
            extra["sistema"] = {"modo": p["prompt_sistema"], "texto": texto}
    elif abertura and isinstance(extra.get("prompt"), str):
        extra["prompt"] = f"{abertura}\n\n---\n\n{extra['prompt']}"
    return ({"model": p["modelo"]} if p.get("modelo") else {}), extra


def sistema_padrao(job: dict, step: str, agente: str | None, extra: dict, ligado: bool = True) -> dict:
    """grafo_despacho.extra_do_passo: o prompt próprio do Coder no passo, quando a CLI final do passo é uma das medidas, o
    passo é o code ou o fix, nada mais pôs um prompt de sistema (o agente da esteira com anexar ou substituir), o agente
    não pediu o da CLI (prompt_sistema: cli) e o mecanismo está ligado. O braço puro do SWE-bench roda sem."""
    extra = dict(extra)
    # aplicar_perfil marca o agente que pediu o da CLI; a marca não vai ao worker.
    pediu_cli = extra.pop(MARCA_SISTEMA_CLI, False)
    if pediu_cli or not ligado or step not in PASSOS_SISTEMA_CODER or agente not in CLIS_SISTEMA_CODER or extra.get("sistema") or extra.get("puro"):
        return extra
    return {**extra, "sistema": {"modo": "substituir", "texto": sistema_coder()}}


@lru_cache(maxsize=1)
def sistema_coder() -> str:
    return (Path(__file__).parent / "prompts" / "sistema_coder.md").read_text(encoding="utf-8").strip()


def mandato(p: dict) -> str:
    """A abertura do prompt do agente: a persona e as seções do mandato que ele declara. Vem antes de tudo e não muda de
    um passo para outro, para o cache do provedor aproveitar."""
    partes = [f"## Quem você é nesta esteira\n\n{p['persona']}"] if p.get("persona") else []
    partes += [f"## {titulo}\n\n{p[k]}" for k, titulo in MANDATO.items() if p.get(k)]
    return "\n\n".join(partes)


def sinais(repo: str | None) -> dict:
    """O que os sinais do VVCloud viram nesse repositório (analysis.py)."""
    row = db.one("SELECT esteira FROM repos WHERE name = %s", repo) if repo else None
    return _sinais_norm(((row or {}).get("esteira") or {}).get("sinais") or {})


def _sinais_norm(sig: dict) -> dict:
    out = {**SINAIS_PADRAO, **sig}
    if isinstance(out["telemetria"], str):
        out["telemetria"] = {k: out["telemetria"] for k in TELEMETRIA}
    else:
        out["telemetria"] = {**SINAIS_PADRAO["telemetria"], **out["telemetria"]}
    return out


def acao(repo: str | None, source: str, kind: str | None, env: str) -> str:
    """analysis.py: o que a esteira do repositório manda fazer com este sinal (analisar, alerta ou ignorar)."""
    sig = sinais(repo)
    if sig.get("ambientes") and env not in sig["ambientes"]:
        return "ignorar"
    if source in ("incident", "rollback"):  # o deploy revertido segue a regra do incidente
        return sig["incidente"]
    if source == "telemetry":
        nome = next((k for k, v in TELEMETRIA.items() if v == kind), None)
        return sig["telemetria"].get(nome, "analisar") if nome else "analisar"
    return sig["erro_de_log"]


# O limite da esteira que cada tipo de alerta usa, e o fator do threshold que o VVCloud manda no aviso (memória e 5xx
# chegam em %). Conexões chegam em número absoluto (max_connections × fração) e não dá para comparar.
LIMITE_DO_ALERTA = {"latency": ("lentidao_ms", 1), "memory": ("memoria", 100), "locks": ("bloqueios", 1),
                    "long_query": ("consulta_longa_s", 1), "slow_query": ("consulta_lenta_ms", 1),
                    "route_latency": ("rota_p95_ms", 1), "route_errors": ("rota_erros", 100)}


def limite_divergente(client_id: int | None, kind: str | None, threshold) -> str | None:
    """analysis.py: o alerta do VVCloud usou um limite diferente do telemetria.limites da esteira do cliente (ou do
    padrão, se a esteira não diz)? Quem leva os limites ao VVCloud é o Terraform do cliente: sem o apply, os dois
    divergem e o alerta abre com outra régua. Devolve o aviso, ou None se batem (ou não dá para comparar)."""
    if kind not in LIMITE_DO_ALERTA or not isinstance(threshold, (int, float)):
        return None
    chave, fator = LIMITE_DO_ALERTA[kind]
    cliente = (db.one("SELECT name FROM clients WHERE id = %s", client_id) or {}).get("name") if client_id else ""
    doc = (db.one("SELECT doc FROM esteiras WHERE cliente = %s", cliente or "") or {}).get("doc") or {}
    limites = (doc.get("telemetria") or {}).get("limites") or {}
    esperado = float(limites.get(chave, LIMITES[chave][1])) * fator
    if abs(float(threshold) - esperado) <= max(1e-6, abs(esperado) * 0.001):
        return None
    origem = "o telemetria.limites da esteira" if chave in limites else "o padrão (a esteira não define)"
    return (f"o VVCloud abriu o alerta com o limite {float(threshold):g}, e {origem} diz {esperado:g} ({chave}, "
            f"{LIMITES[chave][0]}): o VVCloud do cliente está com outra régua; rode o apply do Terraform do cliente (vvinfra, oci/).")


# O que mora nos submódulos volta para cá: quem chama esteira.X (e os testes que trocam esteira.X) acha X aqui,
# e o código dos submódulos chama esteira.X, então a troca vale para eles também.
from .esteira_validacao import (  # noqa: E402, F401
    _agente, _algum_abre_issue, _config_fonte, _desenvolver, _etapa, _quem_pode, _so, _texto, ler, validar,
    validar_agentes, validar_repo, validar_telemetria,
)
from .esteira_arquivo import (  # noqa: E402, F401
    _agentes_de, _esc, _fonte, _inline, _nome_agente, _quebra, _repos_do, campos, de_banco, explicar, exportar,
    para_yaml,
)
from .esteira_aplicar import (  # noqa: E402, F401
    _achar_no_github, _visivel, aplicar, get_esteira, get_esteira_yaml, put_esteira,
)
from .esteira_guia import get_regras  # noqa: E402, F401
