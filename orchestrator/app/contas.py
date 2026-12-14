"""Contas e cotas (plano de contas, cotas e regras, fase 2): de quem é a cota de cada candidato e quanto a pessoa deixa a
esteira gastar dela.

Conta é uma forma de pagar e autenticar um modelo: o login de uma CLI (a assinatura pessoal), uma chave de API ou um
modelo grátis. Sem nada cadastrado, as contas saem do que os workers dizem no heartbeat: uma por CLI com login e uma por
chave presente (o id é o provedor da cota, o mesmo de cotas.provedor: "claude-code", "codex", "deepseek",
"opencode-go"...). O que a pessoa cadastra em "contas" (regras do painel ou PUT /api/contas) vale por cima, pelo id.

Cota é o quanto a esteira pode usar de uma conta numa janela, além do limite do próprio provedor:

    - conta: claude-code     # o id da conta (ou "*" para todas)
      janela: 7d             # 5h, dia, 7d, semana, mes; ou "plano" (a janela mais cheia que o provedor informa)
      ate: 60%               # % (só com o que o provedor informa), "30 usd", "2000000 tokens", "40 passos"
      ao_bater: pular        # pular: vai para o fim, só usada sem outro pronto | parar: fica de fora

"ate: 60%" é a reserva para uso manual: a esteira para antes e deixa 40% para a pessoa. O uso em USD, tokens e passos é o
de agent_runs (o que as CLIs informam e a tabela de preços) na janela, dos passos da conta. O roteador consulta
estado() a cada escolha.

Várias contas da mesma CLI: o worker declara as pastas de login a mais (WORKER_LOGIN_CONTAS, login_cli.py do worker)
e elas aparecem aqui como "<cli>@<id>"; a regra pede "cli:modelo@id" e o passo vai ao worker que tem a pasta.
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from . import autenticacao, cotas, db, limites

router = APIRouter()

TIPOS = ("login", "chave", "gratis")
JANELAS = {"5h": 5 * 3600, "dia": 86400, "7d": 7 * 86400, "semana": 7 * 86400, "mes": 30 * 86400}
MEDIDAS = ("%", "usd", "tokens", "passos")
AO_BATER = ("pular", "parar")
ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,39}$")
ATE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(%|usd|tokens|passos)\s*$", re.I)
# O uso de agent_runs é lido de novo depois disto (o roteador escolhe muitas vezes por minuto).
CACHE_S = 30.0
MAX_CONTAS = 50
MAX_COTAS = 50
_cache: dict = {}


# ------------------------------------------------------------------ validar

CAMPOS = ("id", "tipo", "cli", "metodo", "forma", "config", "provedor", "chave", "maquina", "pasta", "paralelo", "etiquetas", "nome")
VAR = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")


def _validar_metodo(onde: str, n: dict, c: dict, cat: dict) -> None:
    """A forma de entrar da conta (autenticacao.py): a CLI e a forma existem no catálogo dos workers, os campos são os da
    forma (sem segredo nenhum) e a conta de login diz a máquina. Com a CLI fora do catálogo (worker desligado há muito),
    a conta fica como veio."""
    n["metodo"] = str(c["metodo"])
    if not n.get("cli"):
        raise ValueError(f"{onde}.cli: a conta com forma de entrar é de uma CLI.")
    config = c.get("config") or {}
    if not isinstance(config, dict) or not all(VAR.match(str(k)) and isinstance(v, str) and len(v) <= 300 for k, v in config.items()):
        raise ValueError(f"{onde}.config: os campos da forma, {{\"VARIAVEL\": \"valor\"}} (até 300 caracteres).")
    m = autenticacao.metodo(cat, n["cli"], n["metodo"])
    if n["cli"] in cat and not m:
        nomes = ", ".join(x["id"] for x in cat[n["cli"]].get("metodos") or [])
        raise ValueError(f"{onde}.metodo: {n['cli']} entra por {nomes or 'nenhuma forma'}.")
    if m:
        segredos = {x["var"] for x in m.get("segredos") or []}
        if bad := [k for k in config if k in segredos]:
            raise ValueError(f"{onde}.config: {', '.join(bad)} é segredo: vai no cofre (Chaves de IA), nunca na conta.")
        if bad := [k for k in config if k not in {x["var"] for x in m.get("campos") or []}]:
            raise ValueError(f"{onde}.config: {', '.join(bad)} não é campo de {m['rotulo']}.")
        n["forma"] = m["forma"]
        n["tipo"] = "login" if m["forma"] == "login" else "chave"
        if m["forma"] == "login":
            if not n.get("maquina"):
                raise ValueError(f"{onde}.maquina: a conta de login é da pasta de login de uma máquina (o worker da pessoa).")
            n.setdefault("pasta", f".vvbuilder/contas/{n['id']}")
    n["config"] = {k: v.strip() for k, v in config.items() if v.strip()}


def validar_contas(lista, cat: dict | None = None) -> list[dict]:
    if not isinstance(lista, list) or len(lista) > MAX_CONTAS:
        raise ValueError(f"contas: uma lista de até {MAX_CONTAS} contas.")
    if cat is None and any(isinstance(c, dict) and c.get("metodo") for c in lista):
        try:
            cat = autenticacao.catalogo()
        except Exception:  # noqa: BLE001 - sem o banco, a forma fica como veio
            cat = {}
    out, ids = [], set()
    for i, c in enumerate(lista):
        onde = f"contas[{i}]"
        if not isinstance(c, dict) or set(c) - set(CAMPOS):
            raise ValueError(f"{onde}: {{{', '.join(CAMPOS)}}}.")
        cid = str(c.get("id") or "")
        if not ID.match(cid) or cid in ids:
            raise ValueError(f"{onde}.id: minúsculas, números, ., - e _, sem repetir.")
        ids.add(cid)
        tipo = c.get("tipo") or "chave"
        if tipo not in TIPOS:
            raise ValueError(f"{onde}.tipo: um de {', '.join(TIPOS)}.")
        n = {"id": cid, "tipo": tipo}
        for k in ("cli", "provedor", "chave", "maquina", "pasta", "nome"):
            if c.get(k) is not None:
                n[k] = str(c[k]).strip()[:200]
        if tipo == "login" and not n.get("cli"):
            raise ValueError(f"{onde}.cli: a conta de login é de uma CLI (claude-code, codex, gemini, opencode, acp-...).")
        if tipo == "chave" and n.get("chave") and not re.fullmatch(r"[A-Z][A-Z0-9_]*(@[a-z0-9._-]+)?", n["chave"]):
            raise ValueError(f"{onde}.chave: o nome da variável (ANTHROPIC_API_KEY ou ANTHROPIC_API_KEY@empresa), nunca o valor.")
        if c.get("paralelo") is not None:
            if not isinstance(c["paralelo"], int) or isinstance(c["paralelo"], bool) or not 1 <= c["paralelo"] <= 64:
                raise ValueError(f"{onde}.paralelo: de 1 a 64 passos ao mesmo tempo.")
            n["paralelo"] = c["paralelo"]
        if c.get("etiquetas") is not None:
            et = c["etiquetas"]
            if not isinstance(et, list) or not all(isinstance(x, str) and ID.match(x) for x in et):
                raise ValueError(f"{onde}.etiquetas: uma lista de nomes curtos (pessoal, empresa...).")
            n["etiquetas"] = list(et)
        if c.get("metodo"):
            _validar_metodo(onde, n, c, cat or {})
        out.append(n)
    return out


def validar_cotas(lista) -> list[dict]:
    if not isinstance(lista, list) or len(lista) > MAX_COTAS:
        raise ValueError(f"cotas: uma lista de até {MAX_COTAS} cotas.")
    out = []
    for i, c in enumerate(lista):
        onde = f"cotas[{i}]"
        if not isinstance(c, dict) or set(c) - {"conta", "janela", "ate", "ao_bater"}:
            raise ValueError(f"{onde}: {{conta, janela, ate, ao_bater}}.")
        conta = str(c.get("conta") or "")
        if conta != "*" and not ID.match(conta):
            raise ValueError(f"{onde}.conta: o id de uma conta, ou * para todas.")
        janela = c.get("janela") or "plano"
        if janela != "plano" and janela not in JANELAS:
            raise ValueError(f"{onde}.janela: plano ou uma de {', '.join(JANELAS)}.")
        m = ATE.match(str(c.get("ate") or ""))
        if not m:
            raise ValueError(f"{onde}.ate: \"60%\", \"30 usd\", \"2000000 tokens\" ou \"40 passos\".")
        valor, medida = float(m.group(1)), m.group(2).lower()
        if medida == "%" and not 0 < valor <= 100:
            raise ValueError(f"{onde}.ate: a porcentagem vai de 0 a 100.")
        if medida != "%" and janela == "plano":
            raise ValueError(f"{onde}.janela: com {medida}, uma de {', '.join(JANELAS)} (o plano só informa a porcentagem).")
        ao_bater = c.get("ao_bater") or "pular"
        if ao_bater not in AO_BATER:
            raise ValueError(f"{onde}.ao_bater: um de {', '.join(AO_BATER)}.")
        out.append({"conta": conta, "janela": janela, "ate": valor, "medida": medida, "ao_bater": ao_bater})
    return out


# ------------------------------------------------------------------ as contas

def id_de(cli: str, model: str | None, conta: str | None = None) -> str:
    """A conta de um candidato: a do "@conta" no fim, ou a padrão, que é o provedor da cota."""
    return conta or cotas.provedor(cli, model)


def geradas(workers: list[dict] | None = None) -> list[dict]:
    """As contas que os workers mostram: uma por CLI com login e uma por chave de provedor presente."""
    from . import roteador
    if workers is None:
        workers = db.q("SELECT name, info FROM workers WHERE last_seen > now() - interval '60 seconds'")
    por_chave = {v: k for k, v in roteador.CHAVE_DO_PROVEDOR.items()}
    out: dict[str, dict] = {}
    for w in workers:
        for cap in (w.get("info") or {}).get("capabilities", []):
            if not (cap.get("installed") and cap.get("configured")) or cap.get("id") == "simulado":
                continue
            # As contas a mais da CLI nesta máquina (WORKER_LOGIN_CONTAS do worker): cli:modelo@<id> nas regras.
            # A conta com chave no cofre (VAR@conta, agent_keys.py) é do tipo chave, com o nome da chave.
            escopos = cap.get("escopos") or {}
            for cid in cap.get("contas") or []:
                if cid in escopos:
                    c = out.setdefault(cid, {"id": cid, "tipo": "chave", "chave": f"{escopos[cid][0]}@{cid}", "clis": [], "maquinas": []})
                    c["clis"] = sorted({*c.get("clis", []), cap["id"]})
                else:
                    c = out.setdefault(cid, {"id": cid, "tipo": "login", "cli": cap["id"], "maquinas": []})
                c["maquinas"] = sorted({*c["maquinas"], w["name"]})
            if cap.get("login"):
                c = out.setdefault(cap["id"], {"id": cap["id"], "tipo": "login", "cli": cap["id"], "maquinas": []})
                c["maquinas"] = sorted({*c["maquinas"], w["name"]})
            for chave in cap.get("keys") or []:
                prov = por_chave.get(chave)
                if prov:
                    c = out.setdefault(prov, {"id": prov, "tipo": "chave", "provedor": prov, "chave": chave, "maquinas": []})
                    c["maquinas"] = sorted({*c["maquinas"], w["name"]})
    return list(out.values())


def todas() -> list[dict]:
    """As geradas com as cadastradas por cima (pelo id); "gerada" diz se veio dos workers."""
    cadastradas = {c["id"]: c for c in (db.settings().get("contas") or [])}
    out = []
    for g in geradas():
        out.append({**g, **cadastradas.pop(g["id"], {}), "gerada": True})
    out += [{**c, "gerada": False, "maquinas": []} for c in cadastradas.values()]
    return out


def para_worker(nome: str) -> list[dict]:
    """As contas cadastradas com forma de entrar que valem para a máquina (a resposta do heartbeat): a de login só na
    máquina dela; a de chave e a direta em todas (o segredo vai cifrado pelo cofre só a quem o tem). Só nomes e campos."""
    out = []
    for c in db.settings().get("contas") or []:
        if not c.get("metodo") or not c.get("cli") or (c.get("forma") == "login" and c.get("maquina") != nome):
            continue
        out.append({k: c[k] for k in ("id", "cli", "metodo", "forma", "pasta", "config") if c.get(k) is not None})
    return out


def _situacao(c: dict, cat: dict, chaves: set[str]) -> None:
    """Se a conta está pronta e, quando não, o que falta: entrar na máquina (com o comando), um segredo no cofre ou um
    campo. "pronta" é a conta que algum worker no ar mostra; "chaves" são os nomes do cofre ("VAR@conta")."""
    m = autenticacao.metodo(cat, c.get("cli"), c.get("metodo"))
    if m:
        c.update({"forma": m["forma"], "metodo_rotulo": m.get("rotulo"), "cobranca": m.get("cobranca"), "janelas_do_plano": m.get("janelas") or []})
        if m.get("aviso"):
            c["aviso"] = m["aviso"]
    maquinas = (cat.get(c.get("cli") or "") or {}).get("maquinas") or []
    c["pronta"] = any(x["online"] and c["id"] in x["contas"] for x in maquinas) or (bool(c.get("gerada")) and not c.get("metodo"))
    faltam = []
    if m and m["forma"] == "login":
        pasta = c.get("pasta") or f".vvbuilder/contas/{c['id']}"
        c["entrar"] = (m.get("entrar") or "").replace("{pasta}", f"~/{pasta}" if not pasta.startswith(("/", "~")) and ":" not in pasta else pasta)
        if not c["pronta"]:
            faltam.append({"o_que": "entrar", "texto": f"entrar na conta em {c.get('maquina')}", "comando": c["entrar"]})
    elif m:
        for x in m.get("segredos") or []:
            if not x.get("opcional") and f"{x['var']}@{c['id']}" not in chaves:
                faltam.append({"o_que": "segredo", "var": x["var"], "texto": f"{x.get('rotulo') or x['var']} no cofre"})
        for x in m.get("campos") or []:
            if not x.get("opcional") and not (c.get("config") or {}).get(x["var"]):
                faltam.append({"o_que": "campo", "var": x["var"], "texto": x.get("rotulo") or x["var"]})
    c["faltam"] = faltam


# ------------------------------------------------------------------ uso e bloqueios

def _uso_agent_runs(janela_s: float, agora: float) -> dict[str, dict]:
    """Por conta: USD, tokens e passos de agent_runs desde agora - janela_s."""
    desde = datetime.fromtimestamp(agora - janela_s, timezone.utc)
    rows = db.q("""SELECT agent, model, count(*) AS passos, coalesce(sum(cost_usd), 0) AS usd,
                          coalesce(sum(coalesce(input_tokens, 0) + coalesce(output_tokens, 0)), 0) AS tokens
                   FROM agent_runs WHERE coalesce(started_at, created_at) >= %s GROUP BY agent, model""", desde)
    out: dict[str, dict] = {}
    for r in rows:
        u = out.setdefault(id_de(r["agent"], r["model"]), {"usd": 0.0, "tokens": 0, "passos": 0})
        u["usd"] += float(r["usd"] or 0)
        u["tokens"] += int(r["tokens"] or 0)
        u["passos"] += int(r["passos"] or 0)
    return out


def uso(conta: str, janela: str, medida: str, leituras: list[dict] | None = None, agora: float | None = None) -> float | None:
    """Quanto da cota a conta já usou (na medida da cota); None sem leitura."""
    agora = time.time() if agora is None else agora
    if medida == "%":
        g = limites.portao(conta)
        quando = datetime.fromtimestamp(agora, timezone.utc)
        lidos = [l for l in (limites.atuais() if leituras is None else leituras) if l.get("provedor") == g
                 and (janela == "plano" or l.get("janela") == janela)
                 and ((r := limites._quando(l.get("reset"))) is None or r > quando)]
        valores = [100.0 if l.get("bloqueado") else float(l["usado"]) for l in lidos if l.get("bloqueado") or l.get("usado") is not None]
        return max(valores) if valores else None
    marca = int(agora // CACHE_S)
    if _cache.get("marca") != marca:
        _cache.clear()
        _cache["marca"] = marca
    if janela not in _cache:
        _cache[janela] = _uso_agent_runs(JANELAS[janela], agora)
    return float(_cache[janela].get(conta, {}).get(medida, 0))


def lista_de_cotas() -> list[dict]:
    try:
        return validar_cotas(db.settings().get("cotas") or [])
    except ValueError:
        return []


def estado(conta: str, lista: list[dict], leituras: list[dict] | None = None, agora: float | None = None) -> tuple[str, str] | None:
    """(ao_bater, motivo) quando a conta bateu numa cota da pessoa (a dela ou a "*"); None quando não bateu. parar ganha
    de pular quando duas cotas batem."""
    achado = None
    for c in lista:
        if c["conta"] not in (conta, "*"):
            continue
        u = uso(conta, c["janela"], c["medida"], leituras, agora)
        if u is None or u < c["ate"]:
            continue
        un = "%" if c["medida"] == "%" else f" {c['medida']}"
        motivo = f"cota de {conta}: {u:.0f}{un} de {c['ate']:g}{un} na janela {c['janela']}"
        if achado is None or (c["ao_bater"] == "parar" and achado[0] != "parar"):
            achado = (c["ao_bater"], motivo)
    return achado


# ------------------------------------------------------------------ API

class Contas(BaseModel):
    contas: list | None = None
    cotas: list | None = None


def _gravar(k: str, v) -> None:
    db.q("INSERT INTO settings (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", k, db.j(v))


def _texto(c: dict) -> dict:
    """A cota como a pessoa escreve (o "ate" com a medida), para gravar e devolver."""
    ate = f"{c['ate']:g}%" if c["medida"] == "%" else f"{c['ate']:g} {c['medida']}"
    return {"conta": c["conta"], "janela": c["janela"], "ate": ate, "ao_bater": c["ao_bater"]}


@router.get("/api/contas")
def listar() -> dict:
    """As contas (geradas e cadastradas) com as cotas da pessoa, o uso de agora e se bateu; e as janelas dos planos."""
    lista = lista_de_cotas()
    agora = time.time()
    contas_ = todas()
    try:
        cat = autenticacao.catalogo()
        chaves = {r["var"] for r in db.q("SELECT DISTINCT var FROM agent_keys")}
    except Exception:  # noqa: BLE001 - sem o catálogo, as contas saem sem dizer o que falta
        cat, chaves = {}, set()
    janelas = limites.para_painel()
    for c in contas_:
        _situacao(c, cat, chaves)
        c["cotas"] = [{**_texto(q), "usado": uso(c["id"], q["janela"], q["medida"], agora=agora)}
                      for q in lista if q["conta"] in (c["id"], "*")]
        if (e := estado(c["id"], lista, agora=agora)):
            c["bateu"] = {"ao_bater": e[0], "motivo": e[1]}
        # As janelas do plano que o fornecedor informa (por fornecedor, não por conta: duas assinaturas do mesmo
        # fornecedor mostram a última leitura).
        g = limites.portao(c.get("provedor") or c["id"] if c.get("gerada") else c.get("provedor") or c.get("cli"))
        c["limites"] = [l for l in janelas if l.get("provedor") == g]
    # "cadastradas" é a lista que o PUT troca (a tela edita esta e manda inteira).
    return {"contas": contas_, "cotas": [_texto(q) for q in lista], "limites": janelas,
            "cadastradas": db.settings().get("contas") or [], "catalogo": cat}


@router.put("/api/contas")
def gravar_contas(body: Contas) -> dict:
    """Troca as contas cadastradas e/ou as cotas (a lista inteira de cada); tudo ou nada."""
    try:
        contas_ = validar_contas(body.contas) if body.contas is not None else None
        cotas_ = validar_cotas(body.cotas) if body.cotas is not None else None
    except ValueError as e:
        raise HTTPException(422, str(e))
    if contas_ is not None:
        _gravar("contas", contas_)
    if cotas_ is not None:
        _gravar("cotas", [_texto(c) for c in cotas_])
    _cache.clear()
    return listar()
