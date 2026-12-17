"""Roteador de modelo: o job com o agente "auto" escolhe, a cada passo, a CLI e o modelo pela dificuldade da tarefa.

Tarefa simples vai para um modelo barato, complexa para um forte, e a correção que não sai sobe de nível. A escolha
não custa chamada de modelo: o sinal principal é o Planner, que já leu o código e fecha o plano com
"Complexidade: simples | média | complexa".

Nível do Coder, nesta ordem:
    1. etiqueta no ticket ou marcador no texto da issue: vvbuilder:simples, vvbuilder:media, vvbuilder:complexa
    2. job de conflito de merge: complexa
    3. a linha "Complexidade:" do plano
    4. sem plano (plan_step = nunca) ou sem a linha: o texto da issue (HEURISTICA_*), e "media" na dúvida

Os outros passos: Planner e Revisor em "media", análise de sinal do VVCloud em "complexa". O Fixer parte do nível do
Coder: tarefa simples que falhou nos gates sobe um nível já na primeira correção; da segunda correção em diante, sobe
um nível por rodada, até o teto (padrão "maxima"). O Revisor tem candidatos próprios, antes dos níveis (REVISOR_PADRAO:
o Sonnet e, sem ele, o DeepSeek v4-pro; chave "revisor" das regras), e prefere uma CLI diferente da que escreveu o
código e, sem outra, um modelo diferente. Vale também no job de projeto sem modelo_revisor no item nem no projeto.

Cada nível é uma lista de candidatos "cli:modelo" em ordem de preferência (NIVEIS_PADRAO; as regras do painel, chave
"roteador", e o agente da esteira com cli: auto trocam os níveis). Fallback: o candidato cuja CLI não está pronta no
worker do job (ou em nenhum worker vivo, antes de o job ter máquina), cujo provedor não tem chave ou, no OpenCode, cujo
modelo não está na lista de `opencode models` do worker, fica de fora; sem candidato no nível, vale o de cima até o
teto e depois o de baixo. O passo que falha porque a cota acabou ou a chave foi recusada ("provedor: ..." do worker)
roda de novo no próximo candidato (graph.dispatch), sem nenhum candidato da mesma conta; o que falha porque o modelo
não existe ("... recusou o modelo") tira só aquele candidato.

Etapas (pedido do Victor, 09/12: "isso da dificuldade é uma configuração, mas poderia ser definição ou uso de cota"):
"etapas" nas regras dá a cada etapa (plan, spec, code, fix, critique, conversa, analyze; a etapa é o começo da chave do
passo, fix-3 é fix) um modo de escolha:
    dificuldade   o de cima (o padrão de toda etapa sem entrada)
    fixo          os candidatos da etapa, na ordem; nenhum pronto, cai nos níveis, com o motivo
    cota          os mesmos candidatos, o com mais folga na janela do plano primeiro (limites.py: a janela mais cheia de
                  cada provedor; sem leitura, conta como USO_SEM_LEITURA)
Nos modos fixo e cota o Revisor usa a lista da etapa no lugar dos candidatos do Revisor e não prefere outra CLI: a pessoa
escolheu. A recusa do provedor no meio do passo continua trocando de candidato dentro da lista.

Esforço (W4 dos aprendizados do Claude Code): o candidato pode levar o esforço no fim, "cli:modelo@conta#esforço"
(low, medium, high, xhigh, max), e "esforco" nas regras dá o padrão por etapa ou por nível ({"plan": "high", "simples":
"low"}): o do candidato vale primeiro, depois o da etapa, depois o do nível. Vai ao worker em job.esforco, que vira o
--effort do Claude Code e o model_reasoning_effort do Codex; as outras CLIs ignoram. O override da frente passa por cima.
"""

from __future__ import annotations

import re
import time

from . import contas as contas_mod, cotas, db, limites, regras, relay_modo

AUTO = "auto"
NIVEIS = ("simples", "media", "complexa", "maxima")
NIVEIS_PADRAO: dict[str, list[str]] = {
    # O DeepSeek pela assinatura do OpenCode (Go) vem antes do mesmo modelo pela chave do DeepSeek: sem OPENCODE_API_KEY
    # no worker, o candidato do Go fica de fora e vale o de baixo.
    "simples": ["opencode:opencode-go/deepseek-v4.1-flash", "opencode:deepseek/deepseek-flash", "claude-code:claude-haiku-5-5"],
    # O DeepSeek também no médio: no DW3 (102 jobs de item, 31/10 a 04/11) o Sonnet custou US$ 6,54 por item entregue
    # contra US$ 0,87 a 0,95 do DeepSeek, sem entregar mais. O Sonnet fica de reserva do nível.
    "media": ["opencode:opencode-go/deepseek-v4-pro", "opencode:deepseek/deepseek-v4-pro", "claude-code:claude-sonnet-5-5"],
    "complexa": ["claude-code:claude-opus-5-5"],
    "maxima": ["claude-code:claude-fable-5-1"],
}
# Os candidatos do Revisor, antes dos níveis: um modelo forte que não escreveu o código. No DW3, o DeepSeek no Revisor
# deixou passar 6 aprovações erradas, pegas à mão; o Sonnet, nenhuma. Sem saldo ou sem chave do Sonnet, vale o v4-pro.
# Nenhum pronto: o nível médio, como antes.
REVISOR_PADRAO = ["claude-code:claude-sonnet-5-5", "opencode:deepseek/deepseek-v4-pro", "opencode:opencode-go/deepseek-v4-pro"]
CLIS = ("claude-code", "codex", "gemini", "opencode", "simulado")
CANDIDATO = re.compile(r"^(claude-code|codex|gemini|opencode|simulado|acp-[a-z0-9][\w.-]{0,40})(?::([\w.:/@-]{1,100}))?$")
# Passos em que o roteador escolhe. O Revisor (critique) escolhe pelo graph.reviewer_for.
PASSOS = ("plan", "code", "fix", "analyze", "conversa")
# As etapas que "etapas" configura (a chave do passo até o primeiro "-") e os modos de escolha.
ETAPAS = ("plan", "spec", "code", "fix", "critique", "conversa", "analyze")
MODOS = ("dificuldade", "fixo", "cota")
# O papel do canal (canal.papel) e a etapa em que ele roda: quem responde uma pergunta roda na CLI da etapa dele.
ETAPA_DO_PAPEL = {"planner": "plan", "coder": "code", "fixer": "fix", "revisor": "critique"}
# O uso de um provedor sem leitura do plano, no modo cota: no meio, nem na frente de quem tem folga, nem atrás do cheio.
USO_SEM_LEITURA = 50.0
ESFORCOS = ("low", "medium", "high", "xhigh", "max")
NIVEL_DO_PASSO = {"plan": "media", "critique": "media", "analyze": "complexa", "conversa": "media"}
# Provedor do modelo do OpenCode ("deepseek/deepseek-flash") e a chave que o worker precisa ter.
CHAVE_DO_PROVEDOR = {"deepseek": "DEEPSEEK_API_KEY", "anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY",
                     "openrouter": "OPENROUTER_API_KEY", "google": "GOOGLE_GENERATIVE_AI_API_KEY",
                     "opencode-go": "OPENCODE_API_KEY", "opencode": "OPENCODE_API_KEY", "nvidia": "NVIDIA_API_KEY"}

PLANO = re.compile(r"complexidade\s*[:=]\s*\**\s*(simples|m[ée]dia|complexa)", re.I)
MARCADOR = re.compile(r"\bvvbuilder:(simples|m[ée]dia|complexa)\b", re.I)
HEURISTICA_COMPLEXA = re.compile(
    r"seguran[çc]a|vulnerab|autentica|autoriza[çc]|permiss[õo]|criptograf|migra[çc][ãa]o|migration|concorr[êe]ncia|"
    r"race condition|deadlock|transa[çc][ãa]o|arquitetura|refator|desempenho|performance|v[áa]rios servi[çc]os|"
    r"multi-?tenant|vazamento|idempot", re.I)
HEURISTICA_SIMPLES = re.compile(
    r"\btypo\b|erro de digita[çc][ãa]o|ortografia|\btexto\b|r[óo]tulo|\blabel\b|renomear|\breadme\b|coment[áa]rio|"
    r"documenta[çc][ãa]o|\bcopy\b|tradu[çc][ãa]o|\bbump\b|\bcor\b|espa[çc]amento|\bícone\b", re.I)
# Issue grande demais para o modelo barato; pequena o bastante para ele, quando o texto também diz que é simples.
LONGA = 4000
CURTA = 800


class SemCandidato(Exception):
    pass


def _norm(nivel: str) -> str:
    n = nivel.lower().replace("é", "e")
    return n if n in NIVEIS else "media"


def _sobe(nivel: str, n: int, teto: str = "maxima") -> str:
    i = min(NIVEIS.index(nivel) + n, NIVEIS.index(teto))
    return NIVEIS[max(i, 0)]


# ------------------------------------------------------------------ configuração

def validar(cfg) -> dict:
    """{niveis: {nivel: ["cli:modelo", ...]}, teto: nivel, revisor: ["cli:modelo", ...]}; o que falta vale o padrão.
    ValueError com o motivo."""
    if cfg is None:
        return {}
    if not isinstance(cfg, dict):
        raise ValueError("roteador: {niveis: {simples, media, complexa, maxima}, teto}.")
    extra = set(cfg) - {"niveis", "teto", "revisor", "etapas", "regras", "grupos", "esforco"}
    if extra:
        raise ValueError(f"roteador: chave desconhecida {', '.join(sorted(extra))} (valem niveis, teto, revisor, etapas, regras, grupos e esforco).")
    out: dict = {}
    if "esforco" in cfg:
        es = cfg["esforco"]
        if not isinstance(es, dict) or set(es) - set(ETAPAS) - set(NIVEIS) or any(v not in ESFORCOS for v in es.values()):
            raise ValueError(f"roteador.esforco: {{etapa ou nível: esforço}}, esforço um de {', '.join(ESFORCOS)}.")
        out["esforco"] = dict(es)
    if "teto" in cfg:
        if cfg["teto"] not in NIVEIS:
            raise ValueError(f"roteador.teto: um de {', '.join(NIVEIS)}.")
        out["teto"] = cfg["teto"]
    if "niveis" in cfg:
        nv = cfg["niveis"]
        if not isinstance(nv, dict) or set(nv) - set(NIVEIS):
            raise ValueError(f"roteador.niveis: um objeto com {', '.join(NIVEIS)}.")
        out["niveis"] = {}
        for k, lista in nv.items():
            if not isinstance(lista, list) or not lista or len(lista) > 6:
                raise ValueError(f"roteador.niveis.{k}: de 1 a 6 candidatos \"cli:modelo\".")
            for c in lista:
                if not isinstance(c, str) or not valido(c.strip()):
                    raise ValueError(f"roteador.niveis.{k}: {c!r} não é \"cli:modelo\" (cli: {', '.join(CLIS)}).")
            out["niveis"][k] = [c.strip() for c in lista]
    if "revisor" in cfg:
        lista = cfg["revisor"]
        if not isinstance(lista, list) or len(lista) > 6:
            raise ValueError("roteador.revisor: até 6 candidatos \"cli:modelo\" ([] vai direto ao nível médio).")
        for c in lista:
            if not isinstance(c, str) or not valido(c.strip()):
                raise ValueError(f"roteador.revisor: {c!r} não é \"cli:modelo\" (cli: {', '.join(CLIS)}).")
        out["revisor"] = [c.strip() for c in lista]
    if "etapas" in cfg:
        out["etapas"] = _validar_etapas(cfg["etapas"])
    # As regras (regras.py): a lista única de quando, usar e como; os grupos são nomes para listas de candidatos.
    if "grupos" in cfg:
        out["grupos"] = regras.validar_grupos(cfg["grupos"])
    if "regras" in cfg:
        out["regras"] = regras.validar(cfg["regras"], out.get("grupos"))
    return out


def _validar_etapas(et) -> dict:
    if not isinstance(et, dict) or set(et) - set(ETAPAS):
        raise ValueError(f"roteador.etapas: um objeto com {', '.join(ETAPAS)}.")
    out: dict = {}
    for k, e in et.items():
        if isinstance(e, str):  # atalho: "plan": "codex:gpt-5" é o modo fixo com um candidato
            e = {"modo": "fixo", "candidatos": [e]}
        if not isinstance(e, dict) or set(e) - {"modo", "candidatos"}:
            raise ValueError(f"roteador.etapas.{k}: {{modo, candidatos}}.")
        modo = e.get("modo") or ("fixo" if e.get("candidatos") else "dificuldade")
        if modo not in MODOS:
            raise ValueError(f"roteador.etapas.{k}.modo: um de {', '.join(MODOS)}.")
        lista = e.get("candidatos") or []
        if not isinstance(lista, list) or len(lista) > 6:
            raise ValueError(f"roteador.etapas.{k}.candidatos: até 6 \"cli:modelo\".")
        for c in lista:
            if not isinstance(c, str) or not valido(c.strip()):
                raise ValueError(f"roteador.etapas.{k}: {c!r} não é \"cli:modelo\" (cli: {', '.join(CLIS)}).")
        if modo != "dificuldade" and not lista:
            raise ValueError(f"roteador.etapas.{k}: o modo {modo} precisa de candidatos.")
        out[k] = {"modo": modo, "candidatos": [c.strip() for c in lista]}
    return out


def etapa(key: str | None) -> str:
    """A etapa do passo pela chave: fix-3 e fix-3-r2 são fix, critique-2 é critique, turno-4 (conversa) é conversa."""
    e = str(key or "").split("-", 1)[0]
    return "conversa" if e in ("turno", "resposta") else e


def uso(cli: str, model: str | None, leituras: list[dict]) -> float:
    """O uso, em %, da janela mais cheia do plano do candidato que ainda não voltou; sem leitura, USO_SEM_LEITURA."""
    from datetime import datetime, timezone
    agora = datetime.now(timezone.utc)
    g = limites.portao(cotas.provedor(cli, model))
    usos = []
    for l in leituras:
        if l.get("provedor") != g:
            continue
        reset = limites._quando(l.get("reset"))
        if reset is not None and reset <= agora:
            continue
        usos.append(100.0 if l.get("bloqueado") else float(l["usado"]) if l.get("usado") is not None else None)
    usos = [u for u in usos if u is not None]
    return max(usos) if usos else USO_SEM_LEITURA


def _leituras() -> list[dict]:
    try:
        return limites.atuais()
    except Exception:  # noqa: BLE001 - sem a leitura, todos contam igual
        return []


def por_folga(lista: list[str], leituras: list[dict] | None = None) -> list[tuple[str, float]]:
    """O modo cota: os candidatos do menos usado para o mais usado (o empate fica na ordem da lista)."""
    leituras = _leituras() if leituras is None else leituras
    com_uso = [(t, uso(*candidato(t), leituras)) for t in lista]
    return sorted(com_uso, key=lambda x: x[1])


def config(repo: str | None, job_id: int | None = None) -> dict:
    """Os níveis que valem no repositório: o padrão, as regras do painel por cima e o agente da esteira (cli: auto) por cima.
    Job do benchmark (repositório bench-<caso>) com "roteador" no ticket: o da rodada por cima de tudo (o braço do
    autoajuste que testa outra ordem de candidatos)."""
    from . import esteira

    niveis = {k: list(v) for k, v in NIVEIS_PADRAO.items()}
    etapas: dict = {}
    esforco: dict = {}
    teto = "maxima"
    revisor = list(REVISOR_PADRAO)
    camadas = [db.settings().get("roteador") or {}]
    p = esteira.perfil(repo, "desenvolver")
    if p and p.get("cli") == AUTO:
        camadas.append(p.get("roteador") or {})
    if job_id is not None and str(repo or "").startswith("bench-"):
        ticket = (db.one("SELECT ticket FROM jobs WHERE id = %s", job_id) or {}).get("ticket") or {}
        if ticket.get("kind") == "benchmark" and isinstance(ticket.get("roteador"), dict):
            camadas.append(ticket["roteador"])
    lista_regras: list[dict] = []
    grupos: dict = {}
    for c in camadas:
        # A camada de cima (esteira, benchmark) vem antes na lista: a primeira regra que casa escolhe.
        lista_regras = [*(c.get("regras") or []), *lista_regras]
        grupos.update(c.get("grupos") or {})
        niveis.update(c.get("niveis") or {})
        teto = c.get("teto") or teto
        if isinstance(c.get("revisor"), list):
            revisor = list(c["revisor"])
        if isinstance(c.get("etapas"), dict):
            etapas.update(c["etapas"])
        if isinstance(c.get("esforco"), dict):
            esforco.update(c["esforco"])
    return {"niveis": niveis, "teto": teto, "revisor": revisor, "etapas": etapas, "grupos": grupos, "esforco": esforco,
            "regras": [*lista_regras, *regras.do_antigo(etapas)]}


# A conta no fim do candidato (cli:modelo@conta ou cli@conta): a conta a mais da CLI num worker (login_cli.py do worker,
# WORKER_LOGIN_CONTAS). Sem ela, a conta padrão da CLI.
CONTA = re.compile(r"^(.+?)@([a-z][a-z0-9._-]{0,39})$")
# O esforço no fim do candidato (cli:modelo@conta#esforço), antes da conta.
ESFORCO = re.compile(r"^(.+?)#(low|medium|high|xhigh|max)$")


def sem_esforco(texto: str) -> tuple[str, str | None]:
    """("cli:modelo@conta", esforço) de "cli:modelo@conta#esforço"; sem esforço, (texto, None)."""
    m = ESFORCO.match(texto.strip())
    return (m.group(1), m.group(2)) if m else (texto.strip(), None)


def esforco_de(texto: str) -> str | None:
    return sem_esforco(texto)[1]


def separar(texto: str) -> tuple[str, str | None]:
    """("cli:modelo", conta) de "cli:modelo@conta" (e do mesmo com "#esforço" no fim); sem conta, (texto, None)."""
    texto = sem_esforco(texto)[0]
    m = CONTA.match(texto)
    return (m.group(1), m.group(2)) if m and CANDIDATO.match(m.group(1)) else (texto, None)


def valido(texto: str) -> bool:
    return bool(CANDIDATO.match(separar(texto)[0]))


def conta_de(texto: str) -> str | None:
    return separar(texto)[1]


def candidato(texto: str) -> tuple[str, str | None]:
    """(cli, modelo), sem a conta (conta_de)."""
    m = CANDIDATO.match(separar(texto)[0])
    if not m:
        raise ValueError(texto)
    return m.group(1), m.group(2) or None


# ------------------------------------------------------------------ classificação

def classificar(job: dict, plano: str | None, ticket: dict | None = None) -> tuple[str, str]:
    """O nível do Coder e o motivo, para o evento do job."""
    ticket = ticket or {}
    labels = [str(l).lower() for l in ticket.get("labels") or []]
    for l in labels:
        if m := MARCADOR.fullmatch(l):
            return _norm(m.group(1)), f"etiqueta {l}"
    if m := MARCADOR.search(job.get("issue") or ""):
        return _norm(m.group(1)), f"marcador {m.group(0)} na issue"
    if ticket.get("kind") == "merge_conflict":
        return "complexa", "conflito de merge"
    achados = PLANO.findall(plano or "")
    if achados:
        return _norm(achados[-1]), "o Planner classificou"
    texto = f"{job.get('title') or ''}\n{job.get('issue') or ''}"
    if len(texto) > LONGA:
        return "complexa", f"issue longa ({len(texto)} caracteres)"
    if m := HEURISTICA_COMPLEXA.search(texto):
        return "complexa", f"a issue fala em \"{m.group(0)}\""
    if len(texto) < CURTA and (m := HEURISTICA_SIMPLES.search(texto)):
        return "simples", f"issue curta que fala em \"{m.group(0)}\""
    return "media", "sem sinal claro na issue"


def nivel_do_fix(base: str, rodada: int, teto: str = "maxima") -> tuple[str, str]:
    """O nível da rodada de correção (1, 2, ...) a partir do nível do Coder."""
    sobe = (rodada - 1) + (1 if base == "simples" else 0)
    nivel = _sobe(base, sobe, teto)
    if nivel == base:
        return nivel, f"correção {rodada}, mesmo nível do Coder"
    return nivel, f"correção {rodada}, sobe de {base} para {nivel}"


# ------------------------------------------------------------------ o que está pronto

def prontos(job_id: int | None) -> dict[str, dict]:
    """As CLIs prontas no worker do job (ou em qualquer worker vivo, se o job ainda não tem máquina): id → capability."""
    worker = (db.one("SELECT worker FROM jobs WHERE id = %s", job_id) or {}).get("worker") if job_id else None
    rows = db.q("SELECT name, info FROM workers WHERE last_seen > now() - interval '60 seconds'")
    if worker and any(r["name"] == worker for r in rows):
        rows = [r for r in rows if r["name"] == worker]
    out: dict[str, dict] = {}
    for r in rows:
        for c in (r["info"] or {}).get("capabilities", []):
            if c.get("installed") and c.get("configured"):
                out.setdefault(c["id"], c)
    return out


def cliente_do_job(job: dict, nome: str | None = None) -> dict | None:
    """{nome, so_propria} do cliente do job (o do job; sem ele, o do repositório; ou o nome dado), para as chaves do
    cofre por cliente (agent_keys.py)."""
    if nome:
        r = db.one("SELECT name, limits FROM clients WHERE name = %s", nome)
    elif job.get("id"):
        r = db.one("SELECT c.name, c.limits FROM jobs j JOIN clients c ON c.id = j.client_id WHERE j.id = %s", job["id"])
    elif job.get("repo"):
        r = db.one("SELECT c.name, c.limits FROM repos r JOIN clients c ON c.id = r.client_id WHERE r.name = %s", job["repo"])
    else:
        r = None
    return {"nome": r["name"], "so_propria": bool((r.get("limits") or {}).get("so_chave_propria"))} if r else None


def _pronto(cli: str, model: str | None, caps: dict[str, dict], conta_: str | None = None, cliente: dict | None = None) -> bool:
    cap = caps.get(cli)
    if cap is None:
        return False
    # A conta a mais (cli:modelo@conta) só está pronta num worker que tem a pasta dela ou a chave dela no cofre.
    if conta_ and conta_ not in (cap.get("contas") or []):
        return False
    # As chaves do cofre por conta e por cliente (agent_keys.py): sem a chave sem escopo nem login, a CLI só roda com uma
    # delas; o cliente que só usa a chave dele não roda com a do operador.
    escopos = cap.get("escopos") or {}
    proprias = [*(escopos.get(conta_) or [] if conta_ else []),
                *(escopos.get(f"cliente:{cliente['nome']}") or [] if cliente else [])]
    if cliente and cliente.get("so_propria") and not proprias:
        return False
    if cap.get("sem_escopo") is False and not proprias:
        return False
    keys = proprias if cliente and cliente.get("so_propria") else [*(cap.get("keys") or []), *proprias]
    # Claude pelo OpenCode só com a chave da API: a Anthropic proíbe a assinatura (o login) em ferramenta de terceiros.
    if cli == "opencode" and model and model.split("/", 1)[0] == "anthropic" and "keys" in cap and "ANTHROPIC_API_KEY" not in keys:
        return False
    if cli != "opencode" or not model or "/" not in model or "keys" not in cap or (cap.get("login") and not (cliente or {}).get("so_propria")):
        return True  # worker antigo (sem a lista de chaves) ou login do OpenCode: confia na CLI
    chave = CHAVE_DO_PROVEDOR.get(model.split("/", 1)[0])
    if chave is not None and chave not in keys:
        return False
    # Os modelos que o OpenCode do worker conhece (opencode models); worker antigo, sem a lista, confia no nome.
    return not cap.get("models") or model in cap["models"]


def conta(cli: str, model: str | None) -> str:
    """De quem é a cota: a chave da CLI, ou, no OpenCode, a do provedor do modelo (deepseek/..., anthropic/...); com a
    conta a mais no modelo ("modelo@conta", como nos recusados), a conta."""
    if model and (m := CONTA.match(model)):
        return "@" + m.group(2)
    if cli == "opencode" and model and "/" in model:
        return f"opencode:{model.split('/', 1)[0]}"
    return cli


def sem_cota() -> set[str]:
    """Os provedores com a cota esgotada agora (cotas.ativas: o passo que bateu nela ou o teste da chave no worker,
    até um teste seguinte passar)."""
    try:
        return {c["provedor"] for c in cotas.ativas()}
    except Exception:  # noqa: BLE001 - sem o aviso, o roteador segue a lista
        return set()


def _perto() -> dict[str, str]:
    try:
        return limites.perto()
    except Exception:  # noqa: BLE001 - sem a leitura, o roteador segue a lista
        return {}


def _outro_no_nivel(lista: list[str], texto: str, sem: set[str], perto: dict[str, str], evitar: set, caps: dict,
                    cliente: dict | None = None) -> bool:
    """O plano perto do limite só cede a vez a outro candidato pronto do mesmo nível: perto não é recusado, e descer de
    nível por isso trocaria o modelo que a tarefa pediu."""
    return any(t != texto and candidato(t) not in evitar and not esgotado(*candidato(t), sem, perto) and _pronto(*candidato(t), caps, conta_de(t), cliente)
               for t in lista)


def esgotado(cli: str, model: str | None, sem: set[str], perto: dict[str, str] | None = None) -> bool:
    """A cota do candidato acabou (sem) ou o provedor disse que a janela do plano está no limite ou perto (perto:
    limites.perto, pelo nome do portão)."""
    p = cotas.provedor(cli, model)
    return p in sem or bool(perto and limites.portao(p) in perto)


def escolher(job: dict, nivel: str, motivo: str, evitar: set | None = None, outra_cli: str | None = None,
             caps: dict[str, dict] | None = None, recusados: set | None = None, sem: set[str] | None = None,
             revisor: bool = False, etapa: str | None = None, leituras: list[dict] | None = None,
             chave: str | None = None, explica: list | None = None, teste: dict | None = None,
             ctx_extra: dict | None = None) -> dict:
    """O primeiro candidato pronto do nível; sem nenhum, o nível de cima até o teto e depois o de baixo. evitar:
    candidatos (cli, modelo) que ficam de fora. recusados: candidatos cujo provedor recusou a cota ou a chave; todos os
    da mesma conta ficam de fora; (cli, modelo, "modelo"), o modelo que não existe, tira só ele. outra_cli: prefere uma CLI diferente (o Revisor).
    revisor: os candidatos do Revisor (config "revisor") vêm antes dos níveis, com o nível "revisor" na rota.
    etapa: a etapa do passo; com o modo fixo ou cota em "etapas", a lista dela vem antes de tudo (nível "etapa" na rota,
    com o modo). leituras: as janelas dos planos para o modo cota (sem elas, limites.atuais).
    As regras (regras.py) entram aqui: a primeira que casa com o passo põe os candidatos dela antes dos níveis, e os
    "nunca" das regras que casaram tiram candidatos de tudo. chave: a chave do passo (a rodada do Fixer); explica: a
    lista que recebe o porquê de cada regra (o Simular); teste: regras e grupos que ainda não foram gravados, por cima;
    ctx_extra: {ticket, cliente} no lugar dos do banco."""
    caps = prontos(job.get("id")) if caps is None else caps
    # Só o relay opera (relay_modo.py): com o relay ativo e o kit pronto, o "auto" vai para o chat em todas as etapas. O
    # job com outra CLI (o Revisor do projeto passa por aqui com o agente do projeto) fica com os candidatos.
    if job.get("agent") in (AUTO, relay_modo.RELAY) and not teste and (relay_modo.RELAY, None) not in (evitar or set()) \
            and not any(r[0] == relay_modo.RELAY for r in recusados or ()) and relay_modo.automatico(caps):
        return {"agent": relay_modo.RELAY, "model": None, "nivel": _norm(nivel), "motivo": f"{motivo}; o relay está ativo (relay_modo)"}
    cfg = config(job.get("repo"), job.get("id"))
    if teste:
        cfg = {**cfg, "grupos": {**cfg["grupos"], **(teste.get("grupos") or {})},
               "regras": [*(teste.get("regras") or []), *cfg["regras"]]}
    recusados = recusados or set()
    contas = {conta(r[0], r[1]) for r in recusados if len(r) == 2}
    # O recusado com conta ("modelo@conta") tira só aquela conta; o sem conta, o candidato padrão.
    exatos = {(r[0], r[1]) for r in recusados}
    evitar = set(evitar or set())
    teto = cfg["teto"]
    nivel = _norm(nivel)
    if NIVEIS.index(nivel) > NIVEIS.index(teto):
        nivel, motivo = teto, f"{motivo}; limitado ao teto {teto}"
    i = NIVEIS.index(nivel)
    ordem = [*NIVEIS[i:NIVEIS.index(teto) + 1], *reversed(NIVEIS[:i])]
    listas = [(n, cfg["niveis"].get(n) or []) for n in ordem]
    if revisor and cfg.get("revisor"):
        listas.insert(0, ("revisor", cfg["revisor"]))
    lista_regras = cfg.get("regras") or []
    ticket, cliente = ({}, None)
    if ctx_extra:
        ticket, cliente = ctx_extra.get("ticket") or {}, ctx_extra.get("cliente")
    elif regras.precisa_do_banco(lista_regras):
        ticket, cliente = regras.do_banco(job)
    ctx = regras.contexto(job, etapa, nivel, chave, ticket, cliente)
    regra, nunca, porque = regras.resolver(lista_regras, ctx)
    if explica is not None:
        explica.extend(porque)
    modo = (regra or {}).get("_etapa") or "dificuldade"
    usos: dict[str, float] = {}
    evitar_conta: str | None = None
    tem_lista = False
    if regra is not None:
        alvos, com_niveis = regras.alvos(regra, cfg.get("grupos") or {})
        lista_regra, usos = regras.ordenar(alvos, regra.get("como") or "ordem", ctx, leituras)
        tem_lista = bool(lista_regra)
        if not com_niveis and regra.get("senao") == "parar":
            listas = []  # nada pronto na regra: o passo não cai nos níveis
        if tem_lista:
            listas.insert(0, ("regra" if modo == "dificuldade" else "etapa", lista_regra))
        # A pessoa escolheu: a lista da regra não prefere outra CLI, a não ser que a regra peça (evitar).
        ev = regra.get("evitar") or []
        if tem_lista and "mesma-cli-do-coder" not in ev:
            outra_cli = None
        if ev and job.get("id"):
            coder = ultima(job["id"]) or {}
            if "mesma-cli-do-coder" in ev and not outra_cli:
                outra_cli = coder.get("agent")
            if "mesma-conta-do-coder" in ev and coder.get("agent"):
                evitar_conta = conta(coder["agent"], coder.get("model"))
    # A janela do plano no limite ou perto dele (limites.py, o que o provedor diz) só conta quando o chamador não
    # passa a lista de cotas: o teste que passa sem= decide sozinho.
    perto = _perto() if sem is None else {}
    sem = sem_cota() if sem is None else sem
    # As cotas da pessoa (contas.py): a conta que bateu numa vai para o fim (pular) ou fica de fora (parar).
    lista_cotas = contas_mod.lista_de_cotas()
    bateu: dict[str, tuple[str, str] | None] = {}

    def cota_da_pessoa(cli: str, model: str | None, conta_: str | None = None) -> tuple[str, str] | None:
        cid = conta_ or contas_mod.id_de(cli, model)
        if cid not in bateu:
            bateu[cid] = contas_mod.estado(cid, lista_cotas, leituras) if lista_cotas else None
        return bateu[cid]

    # O cliente do job, para as chaves do cofre por cliente: só quando alguma CLI tem chave com escopo ou algum cliente
    # exige a dele (budget.put_limits grava a lista em settings), com uma leitura por escolha.
    precisa = any(c.get("escopos") for c in caps.values()) or bool(db.settings().get("clientes_so_chave_propria"))
    cli_job = cliente_do_job(job, cliente) if precisa and (job.get("id") or job.get("repo") or cliente) else None
    # O provedor com a cota esgotada (cotas) fica para o fim: só vale quando nenhum outro candidato está pronto.
    for pula_sem_cota in ((True, False) if sem or perto or lista_cotas else (False,)):
        for prefere_outra in ((True, False) if outra_cli or evitar_conta else (False,)):
            for n, lista in listas:
                for texto in lista:
                    cli, model = candidato(texto)
                    conta_ = conta_de(texto)
                    exato = (cli, f"{model or ''}@{conta_}" if conta_ else model)
                    pessoa = cota_da_pessoa(cli, model, conta_) if lista_cotas else None
                    # A conta a mais não herda a cota esgotada nem o limite da conta padrão (são de outra assinatura).
                    if (cli, model) in evitar or exato in exatos or conta(*exato) in contas or (nunca and regras.proibido_texto(texto, nunca)) \
                            or (pessoa and (pessoa[0] == "parar" or pula_sem_cota)) \
                            or (prefere_outra and ((outra_cli and cli == outra_cli) or (evitar_conta and conta(*exato) == evitar_conta))) \
                            or (pula_sem_cota and not conta_ and (esgotado(cli, model, sem) or (esgotado(cli, model, set(), perto)
                                                                                and _outro_no_nivel(lista, texto, sem, perto, evitar | exatos, caps, cli_job)))) \
                            or not _pronto(cli, model, caps, conta_, cli_job):
                        continue
                    if n == "regra":
                        m = f"regra {regra.get('nome') or 'sem nome'}" + (f", {regra['como']}" if regra.get("como") else "")
                        if regra.get("como") == "folga":
                            m += f" (janela do plano em {usos.get(texto, USO_SEM_LEITURA):.0f}%)"
                    elif n == "etapa":
                        m = f"etapa {etapa}, modo {modo}"
                        if modo == "cota":
                            m += f" (janela do plano em {usos.get(texto, USO_SEM_LEITURA):.0f}%)"
                    elif n == "revisor":
                        m = f"{motivo}; candidato do Revisor"
                    elif n == nivel:
                        m = motivo
                    else:
                        m = f"{motivo}; nada pronto em {nivel}, vai {n}"
                    if n not in ("etapa", "regra") and tem_lista:
                        m += f"; nada pronto em {'etapas.' + str(etapa) if modo != 'dificuldade' else 'regra ' + str(regra.get('nome') or 'sem nome')}"
                    antes = [candidato(t) for t in lista[:lista.index(texto)]]
                    pulados = {cotas.provedor(*c) for c in antes if esgotado(*c, sem)}
                    if pulados:
                        m += "; cota esgotada em " + ", ".join(sorted(pulados))
                    if lista_cotas and (batidas := sorted({b[1] for t in lista[:lista.index(texto)]
                                                           if (b := cota_da_pessoa(*candidato(t), conta_de(t)))})):
                        m += "; " + "; ".join(batidas)
                    if limite := sorted({perto[g] for c in antes if (g := limites.portao(cotas.provedor(*c))) in perto
                                         and cotas.provedor(*c) not in sem}):
                        m += "; limite do plano: " + "; ".join(limite)
                    esf = esforco_de(texto) or cfg.get("esforco", {}).get(etapa or "") or cfg.get("esforco", {}).get(n if n in NIVEIS else nivel)
                    return {"agent": cli, "model": model, "nivel": n, "motivo": m, **({"conta": conta_} if conta_ else {}),
                            **({"esforco": esf} if esf else {}),
                            **({"modo": modo, "etapa": etapa} if modo != "dificuldade" and tem_lista else {}),
                            **({"regra": regra.get("nome") or "sem nome"} if regra is not None and modo == "dificuldade" else {})}
    tentados = ", ".join(f"{c}:{m}" if m else c for c, m in evitar | exatos)
    raise SemCandidato(f"nenhuma CLI do roteador está pronta para o nível {nivel}"
                       + (f" (já falharam: {tentados})" if tentados else "") + "; confira as chaves em Agentes e regras")


# ------------------------------------------------------------------ registro

def registrar(job_id: int, key: str, rota: dict) -> None:
    """A escolha de cada passo fica no job (result.rotas) e na trilha de eventos."""
    rota = {**rota, "em": time.time()}
    db.q("""UPDATE jobs SET result = jsonb_set(coalesce(result, '{}'), '{rotas}', coalesce(result->'rotas', '{}') || %s),
            updated_at = now() WHERE id = %s""", db.j({key: rota}), job_id)
    quem = rota["agent"] + (f" com {rota['model']}" if rota.get("model") else "") + (f" na conta {rota['conta']}" if rota.get("conta") else "") \
        + (f", esforço {rota['esforco']}" if rota.get("esforco") else "")
    como = rota["motivo"] if rota.get("nivel") in ("etapa", "regra") else f"nível {rota['nivel']}: {rota['motivo']}"
    db.event(job_id, "info", f"{key}: o roteador escolheu {quem} ({como})", key)


def ultima(job_id: int, passos: tuple[str, ...] = ("code", "fix")) -> dict | None:
    """A rota do último passo que escreveu código (o Revisor evita essa CLI)."""
    rotas = ((db.one("SELECT result->'rotas' AS r FROM jobs WHERE id = %s", job_id) or {}).get("r")) or {}
    feitas = [r for k, r in rotas.items() if k.split("-")[0] in passos]
    return max(feitas, key=lambda r: r.get("em") or 0) if feitas else None


def recusar(job_id: int, rota: dict, erro: str | None = None) -> tuple:
    """O provedor recusou o candidato: ele fica de fora dos próximos passos do mesmo job. Cota ou chave tiram a conta
    inteira; o modelo que não existe (erro com "recusou o modelo") tira só ele. Devolve a entrada de recusados."""
    modelo = f"{rota.get('model') or ''}@{rota['conta']}" if rota.get("conta") else rota.get("model")
    r = (rota["agent"], modelo, *(("modelo",) if recusa_do_modelo(erro) else ()))
    db.q("""UPDATE jobs SET result = jsonb_set(coalesce(result, '{}'), '{recusados}', coalesce(result->'recusados', '[]') || %s),
            updated_at = now() WHERE id = %s""", db.j([list(r)]), job_id)
    return r


def recusados(result: dict | None) -> set:
    return {tuple(r) for r in ((result or {}).get("recusados") or [])}


def recusa_do_provedor(erro: str | None) -> bool:
    """O passo falhou porque a cota acabou ou a chave foi recusada (agents.ProviderRefused do worker)."""
    return (erro or "").startswith("provedor:")


def recusa_do_modelo(erro: str | None) -> bool:
    """O provedor (ou a CLI) não conhece o modelo: os outros modelos da mesma conta continuam valendo."""
    return recusa_do_provedor(erro) and "recusou o modelo" in (erro or "")
