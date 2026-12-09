"""Regras de escolha de modelo: uma lista só, no lugar dos vários formatos (pedido do Victor, 09/12: "montar as regras de
distribuição de forma genérica e liberada"; plano de contas, cotas e regras, fase 1).

Cada regra diz quando vale, o que usar e como escolher. A primeira regra que casa com o passo escolhe; uma regra só com
"nunca" não escolhe, só tira candidatos de tudo o que vem depois dela (inclusive dos níveis).

    - nome: Revisor forte e de outra CLI
      quando: {etapa: critique}
      usar: [claude-code:claude-sonnet-5-5, "opencode:deepseek/deepseek-v4-pro"]
      evitar: [mesma-cli-do-coder]
    - nome: Simples meio a meio
      quando: {etapa: [code, fix], nivel: simples}
      usar: ["opencode:opencode-go/deepseek-v4.1-flash 50", "opencode:deepseek/deepseek-flash 50"]
      como: peso
    - quando: {cliente: acme}
      nunca: ["claude-code:*"]

quando (tudo opcional; vazio casa sempre; uma lista casa com qualquer valor dela):
    etapa      plan, spec, code, fix, critique, conversa, analyze
    nivel      simples, media, complexa, maxima (o nível que o roteador deu ao passo)
    rodada     a partir de qual rodada do Fixer (fix-3 é a rodada 3; os outros passos são a rodada 0)
    repo, cliente, projeto, tipo (o kind do ticket: benchmark, merge_conflict...), etiqueta (as labels do ticket)
usar: "cli:modelo" (com um peso depois do espaço para "como: peso"), "grupo:<nome>" (grupos: {nome: [cli:modelo]}) e
    "dificuldade" (os níveis do roteador). Sem "dificuldade", nada pronto na lista cai nos níveis, como no modo fixo de
    hoje, a não ser com "senao: parar".
como: ordem (o primeiro pronto), folga (o com mais folga na janela do plano, o modo cota), peso (sorteio pelos pesos,
    estável no mesmo job e passo), rodizio (cada job começa num candidato) e barato (pela tabela de preços,
    observability.PRICES; o que não tem preço vai para o fim).
evitar: mesma-cli-do-coder e mesma-conta-do-coder: vão para o fim, valem só sem outro pronto (como o Revisor de hoje).
nunca: padrões "cli:modelo" com * ("claude-code:*", "*:claude-opus-*", "opencode:deepseek/*").

O formato antigo continua valendo: "etapas" (roteador.etapas) vira regras no fim da lista (do_antigo), e os níveis, o
teto e os candidatos do Revisor continuam sendo o alvo "dificuldade".
"""

from __future__ import annotations

import fnmatch
import hashlib
import random
import re

from fastapi import APIRouter
from pydantic import BaseModel

router = APIRouter()

QUANDO = ("etapa", "nivel", "rodada", "repo", "cliente", "projeto", "tipo", "etiqueta")
COMOS = ("ordem", "folga", "peso", "rodizio", "barato")
EVITAR = ("mesma-cli-do-coder", "mesma-conta-do-coder")
SENAO = ("seguir", "parar")
DIFICULDADE = "dificuldade"
MAX_REGRAS = 100
MAX_ALVOS = 12
# Campos do contexto que pedem o ticket ou o cliente do banco: só são lidos quando alguma regra usa.
DO_BANCO = ("cliente", "projeto", "tipo", "etiqueta")
ALVO = re.compile(r"^(\S+?)(?:\s+(\d+(?:\.\d+)?))?$")


def _lista(v, onde: str) -> list[str]:
    if isinstance(v, (str, int)):
        v = [v]
    if not isinstance(v, list) or not v or not all(isinstance(x, (str, int)) and str(x).strip() for x in v):
        raise ValueError(f"{onde}: um texto ou uma lista de textos.")
    return [str(x).strip() for x in v]


def validar_grupos(grupos) -> dict[str, list[str]]:
    from . import roteador
    if grupos is None:
        return {}
    if not isinstance(grupos, dict):
        raise ValueError("roteador.grupos: um objeto {nome: [cli:modelo, ...]}.")
    out = {}
    for nome, lista in grupos.items():
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}", str(nome)):
            raise ValueError(f"roteador.grupos: nome {nome!r} inválido (minúsculas, números, - e _).")
        itens = _lista(lista, f"roteador.grupos.{nome}")
        for c in itens:
            if not roteador.valido(c):
                raise ValueError(f"roteador.grupos.{nome}: {c!r} não é \"cli:modelo\".")
        out[str(nome)] = itens
    return out


def validar(regras, grupos: dict | None = None) -> list[dict]:
    """A lista normalizada; ValueError com o lugar do erro. grupos: os já validados (para conferir grupo:<nome>)."""
    from . import roteador
    grupos = grupos or {}
    if not isinstance(regras, list) or len(regras) > MAX_REGRAS:
        raise ValueError(f"roteador.regras: uma lista de até {MAX_REGRAS} regras.")
    out = []
    for i, r in enumerate(regras):
        onde = f"roteador.regras[{i}]"
        if not isinstance(r, dict):
            raise ValueError(f"{onde}: um objeto {{nome, quando, usar, como, evitar, nunca, senao}}.")
        extra = set(r) - {"nome", "quando", "usar", "como", "evitar", "nunca", "senao"}
        if extra:
            raise ValueError(f"{onde}: chave desconhecida {', '.join(sorted(extra))}.")
        n: dict = {}
        if r.get("nome") is not None:
            n["nome"] = str(r["nome"]).strip()[:80]
        q = r.get("quando") or {}
        if not isinstance(q, dict) or set(q) - set(QUANDO):
            raise ValueError(f"{onde}.quando: um objeto com {', '.join(QUANDO)}.")
        quando = {}
        for k, v in q.items():
            if k == "rodada":
                if not isinstance(v, int) or isinstance(v, bool) or v < 0:
                    raise ValueError(f"{onde}.quando.rodada: um número, a partir de qual rodada do Fixer.")
                quando[k] = v
                continue
            vals = _lista(v, f"{onde}.quando.{k}")
            if k == "etapa" and (ruins := [x for x in vals if x not in roteador.ETAPAS]):
                raise ValueError(f"{onde}.quando.etapa: {', '.join(ruins)} (valem {', '.join(roteador.ETAPAS)}).")
            if k == "nivel" and (ruins := [x for x in vals if x not in roteador.NIVEIS]):
                raise ValueError(f"{onde}.quando.nivel: {', '.join(ruins)} (valem {', '.join(roteador.NIVEIS)}).")
            quando[k] = vals
        if quando:
            n["quando"] = quando
        if r.get("usar") is not None:
            usar = _lista(r["usar"], f"{onde}.usar")
            if len(usar) > MAX_ALVOS:
                raise ValueError(f"{onde}.usar: até {MAX_ALVOS} alvos.")
            for a in usar:
                m = ALVO.match(a)
                alvo = m.group(1) if m else a
                if alvo == DIFICULDADE:
                    continue
                if alvo.startswith("grupo:"):
                    if alvo[6:] not in grupos:
                        raise ValueError(f"{onde}.usar: o grupo {alvo[6:]!r} não existe em roteador.grupos.")
                    continue
                if not m or not roteador.valido(alvo):
                    raise ValueError(f"{onde}.usar: {a!r} não é \"cli:modelo\" (com peso opcional), \"grupo:<nome>\" ou \"dificuldade\".")
            n["usar"] = usar
        como = r.get("como") or "ordem"
        if como not in COMOS:
            raise ValueError(f"{onde}.como: um de {', '.join(COMOS)}.")
        if como != "ordem":
            n["como"] = como
        if r.get("evitar") is not None:
            ev = _lista(r["evitar"], f"{onde}.evitar")
            if ruins := [x for x in ev if x not in EVITAR]:
                raise ValueError(f"{onde}.evitar: {', '.join(ruins)} (valem {', '.join(EVITAR)}).")
            n["evitar"] = ev
        if r.get("nunca") is not None:
            nunca = _lista(r["nunca"], f"{onde}.nunca")
            if ruins := [x for x in nunca if ":" not in x]:
                raise ValueError(f"{onde}.nunca: {', '.join(ruins)} não é um padrão \"cli:modelo\" (com *).")
            n["nunca"] = nunca
        senao = r.get("senao") or "seguir"
        if senao not in SENAO:
            raise ValueError(f"{onde}.senao: um de {', '.join(SENAO)}.")
        if senao != "seguir":
            n["senao"] = senao
        if "usar" not in n and "nunca" not in n:
            raise ValueError(f"{onde}: a regra precisa de usar ou de nunca.")
        out.append(n)
    return out


def do_antigo(etapas: dict | None) -> list[dict]:
    """roteador.etapas (modo fixo ou cota) como regras. "_etapa" marca a origem: a rota continua com o nível "etapa" e o
    modo, como antes, para a trilha e o painel não mudarem."""
    out = []
    for e, conf in (etapas or {}).items():
        modo = (conf or {}).get("modo") or "dificuldade"
        if modo == "dificuldade" or not conf.get("candidatos"):
            continue
        out.append({"nome": f"etapas.{e}", "quando": {"etapa": [e]}, "usar": list(conf["candidatos"]),
                    **({"como": "folga"} if modo == "cota" else {}), "_etapa": modo})
    return out


# ------------------------------------------------------------------ casar

def precisa_do_banco(regras: list[dict]) -> bool:
    return any(k in (r.get("quando") or {}) for r in regras for k in DO_BANCO)


def rodada(chave: str | None) -> int:
    """fix-3 e fix-3-r2 são a rodada 3; os outros passos, 0."""
    m = re.match(r"^fix-(\d+)", chave or "")
    return int(m.group(1)) if m else 0


def contexto(job: dict, etapa: str | None, nivel: str, chave: str | None = None, ticket: dict | None = None,
             cliente: str | None = None) -> dict:
    ticket = ticket or {}
    return {"etapa": etapa, "nivel": nivel, "rodada": rodada(chave), "repo": job.get("repo"), "cliente": cliente,
            "projeto": str(ticket["projeto"]) if ticket.get("projeto") is not None else None,
            "tipo": ticket.get("kind"), "etiqueta": [str(l).lower() for l in ticket.get("labels") or []],
            "job": job.get("id")}


def do_banco(job: dict) -> tuple[dict, str | None]:
    """O ticket do job e o nome do cliente do repositório (só quando alguma regra usa)."""
    from . import db
    ticket = (db.one("SELECT ticket FROM jobs WHERE id = %s", job["id"]) or {}).get("ticket") or {} if job.get("id") else {}
    c = db.one("SELECT c.name FROM repos r JOIN clients c ON c.id = r.client_id WHERE r.name = %s", job.get("repo")) \
        if job.get("repo") else None
    return ticket, (c or {}).get("name")


def casa(regra: dict, ctx: dict) -> tuple[bool, str]:
    """Se a regra vale para o passo, e o motivo quando não vale (para o Simular)."""
    for k, v in (regra.get("quando") or {}).items():
        atual = ctx.get(k)
        if k == "rodada":
            if (atual or 0) < v:
                return False, f"rodada {atual or 0} < {v}"
        elif k == "etiqueta":
            if not {x.lower() for x in v} & set(atual or []):
                return False, f"sem a etiqueta {', '.join(v)}"
        elif atual is None or str(atual) not in v:
            return False, f"{k} é {atual if atual is not None else 'vazio'}, não {', '.join(v)}"
    return True, "casou"


def resolver(regras: list[dict], ctx: dict) -> tuple[dict | None, list[str], list[dict]]:
    """A primeira regra com usar que casa, os padrões "nunca" das regras que casaram até ela e a explicação de cada uma."""
    nunca: list[str] = []
    explica = []
    escolhida = None
    for i, r in enumerate(regras):
        nome = r.get("nome") or f"regra {i + 1}"
        if escolhida is not None:
            explica.append({"regra": nome, "casou": False, "motivo": "uma regra acima já escolheu"})
            continue
        ok, motivo = casa(r, ctx)
        explica.append({"regra": nome, "casou": ok, "motivo": motivo})
        if not ok:
            continue
        nunca += r.get("nunca") or []
        if r.get("usar"):
            escolhida = r
    return escolhida, nunca, explica


def proibido(cli: str, model: str | None, nunca: list[str]) -> bool:
    texto = f"{cli}:{model or ''}"
    return any(fnmatch.fnmatchcase(texto, p) for p in nunca)


def proibido_texto(texto: str, nunca: list[str]) -> bool:
    """O candidato com a conta ("cli:modelo@conta"): o padrão casa com ou sem a conta ("*@pessoal" tira a conta)."""
    from . import roteador
    cli, model = roteador.candidato(texto)
    return proibido(cli, model, nunca) or any(fnmatch.fnmatchcase(texto, p) for p in nunca)


# ------------------------------------------------------------------ ordenar

def alvos(regra: dict, grupos: dict) -> tuple[list[tuple[str, float]], bool]:
    """Os candidatos da regra com o peso (grupos abertos, sem repetir) e se ela inclui os níveis (dificuldade)."""
    out: list[tuple[str, float]] = []
    vistos = set()
    dificuldade = False
    for a in regra.get("usar") or []:
        m = ALVO.match(a)
        alvo, peso = (m.group(1), float(m.group(2) or 1)) if m else (a, 1.0)
        if alvo == DIFICULDADE:
            dificuldade = True
            continue
        for c in grupos.get(alvo[6:], []) if alvo.startswith("grupo:") else [alvo]:
            if c not in vistos:
                vistos.add(c)
                out.append((c, peso))
    return out, dificuldade


def _preco(texto: str) -> float:
    """Entrada mais saída por milhão de tokens (observability.PRICES); sem preço, depois de todos (e na ordem da lista)."""
    from . import observability
    p = observability.price(texto.split(":", 1)[1] if ":" in texto else None)
    return p[0] + p[3] if p else float("inf")


def _semente(ctx: dict) -> int:
    base = f"{ctx.get('job')}:{ctx.get('etapa')}:{ctx.get('rodada')}"
    return int(hashlib.sha256(base.encode()).hexdigest()[:12], 16)


def ordenar(lista: list[tuple[str, float]], como: str, ctx: dict, leituras: list[dict] | None = None) -> tuple[list[str], dict]:
    """A ordem em que os candidatos são tentados, e o uso da janela de cada um no modo folga (para o motivo)."""
    from . import roteador
    textos = [t for t, _ in lista]
    if como == "folga":
        par = roteador.por_folga(textos, leituras)
        return [t for t, _ in par], dict(par)
    if como == "barato":
        return sorted(textos, key=_preco), {}
    if como == "rodizio" and textos:
        k = _semente(ctx) % len(textos)
        return textos[k:] + textos[:k], {}
    if como == "peso" and textos:
        rng = random.Random(_semente(ctx))
        resto, ordem = list(lista), []
        while resto:
            total = sum(max(p, 0.0) for _, p in resto) or float(len(resto))
            x = rng.random() * total
            for j, (t, p) in enumerate(resto):
                x -= max(p, 0.0) if total else 1.0
                if x <= 0 or j == len(resto) - 1:
                    ordem.append(t)
                    resto.pop(j)
                    break
        return ordem, {}
    return textos, {}


# ------------------------------------------------------------------ simular

class Simulacao(BaseModel):
    repo: str | None = None
    etapa: str = "code"
    nivel: str = "media"
    chave: str | None = None
    job: int | None = None
    cliente: str | None = None
    ticket: dict | None = None
    regras: list | None = None
    grupos: dict | None = None


@router.post("/api/regras/simular")
def simular(body: Simulacao) -> dict:
    """Qual regra casa e o que seria escolhido agora, com os workers e as cotas de agora, sem gravar nada. "regras" e
    "grupos" no corpo testam uma lista antes de aplicar."""
    from fastapi import HTTPException

    from . import roteador
    if body.etapa not in roteador.ETAPAS:
        raise HTTPException(422, f"etapa: uma de {', '.join(roteador.ETAPAS)}.")
    teste = None
    if body.regras is not None or body.grupos is not None:
        try:
            teste = roteador.validar({k: v for k, v in (("regras", body.regras), ("grupos", body.grupos)) if v is not None})
        except ValueError as e:
            raise HTTPException(422, str(e))
    job = {"id": body.job, "repo": body.repo}
    explica: list[dict] = []
    try:
        rota = roteador.escolher(job, body.nivel, "simulação", etapa=body.etapa, chave=body.chave or body.etapa,
                                 revisor=body.etapa == "critique", explica=explica, teste=teste,
                                 ctx_extra={"ticket": body.ticket, "cliente": body.cliente} if body.ticket or body.cliente else None)
        return {"rota": rota, "regras": explica}
    except roteador.SemCandidato as e:
        return {"erro": str(e), "regras": explica}
