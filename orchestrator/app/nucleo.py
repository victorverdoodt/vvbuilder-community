"""O núcleo de autoeficiência: sobe cada decisão sozinho pela escada quando o critério é cumprido, volta sozinho quando o
acerto cai, e se explica em cartões. A meta é zero intervenção humana com entrega completa e com qualidade; a pessoa lê
os cartões para entender e, se quiser, corrige o rumo por um pedido (recusar, ajustar, texto livre).

A escada de um alvo ("mecanismo:filtro_saida", "trajeto:agentless", "esteira:dividir@7"):

    sombra    o padrão: mede, não muda nada
    guarda    o braço dele venceu a base na campanha (julgar_braco): liga nos jobs, e o núcleo acompanha o acerto deles
              contra os de antes; caiu mais que QUEDA, volta para sombra com o motivo
    aplicado  GUARDA_JOBS jobs em guarda sem regressão (julgar_guarda): fica ligado, ainda acompanhado
    recusado  a pessoa recusou: o núcleo nunca sobe sozinho de novo (só um pedido "reativar")

O que liga é o mecanismo em guarda ou aplicado (mecanismos.do_job lê ligados()); as regras do painel e do repositório e
a rodada do benchmark valem por cima. Os trajetos sobem na escada como registro (o despacho por trajeto é a fase 3).
A esteira nova de cada projeto sobe pelo sintético ou pelo estudo do DW3 (nucleo_esteira.py). Toda mudança de degrau
fica no histórico com a estimativa e a geração, e se desenha como fluxo (nucleo_fluxo.py).
VVBUILDER_NUCLEO=sombra faz o núcleo só dizer o que faria (degrau "proposto" na evidência), sem ligar.

    GET   /api/esteira/nucleo?repo=dono/r          os cartões, com o degrau, o número, a fonte e os pedidos
    GET   /api/esteira/nucleo/mcps                 um MCP por job ou um para N jobs, pelas medidas (nucleo_mcp.py)
    GET   /api/esteira/regressao                   o passo que passou a gastar FATOR vezes mais tokens, com o suspeito
    GET   /api/esteira/nucleo/aprendiz             o aprendiz de cada ponto de decisão: posterior e avaliação (aprendiz.py)
    GET   /api/esteira/nucleo/alvos                cada constante do orquestrador: engenharia, estimador, decisão ou núcleo (alvos.py)
    GET   /api/esteira/nucleo/estimadores          as estatísticas com decaimento de cada alvo e, por estimador, o número de hoje contra o quantil (estimadores.py)
    POST  /api/esteira/nucleo/pedidos              {"alvo", "acao": recusar|reativar|ajustar|texto|aprovar, "valor", "texto"}
                                                   aprovar: a primeira subida de um ponto da fase 2 (nucleo_decisoes.tick_projetos)
    PATCH /api/esteira/nucleo/pedidos/{id}         {"resposta", "estado"}: a resposta ao pedido livre
"""

from __future__ import annotations

import os
import time
from typing import Any

from fastapi import APIRouter, HTTPException
from psycopg.errors import UndefinedTable
from pydantic import BaseModel, Field

from . import db

router = APIRouter()

MODO = (os.environ.get("VVBUILDER_NUCLEO") or "auto").strip().lower()
TICK_S = 600.0
MIN_VALIDAS = 6          # combinações válidas de cada lado para o braço valer
TOL_ACERTO = 0.05        # o braço pode perder até isto de taxa de acerto (o ruído de 9 casos)
TOL_CORRECOES = 0.25
GUARDA_JOBS = 30
QUEDA = 0.10             # em guarda, o acerto móvel abaixo do de antes por mais que isto volta para sombra
MIN_GUARDA = 10
DEGRAUS = ("sombra", "guarda", "aplicado", "recusado")
ACOES = ("recusar", "reativar", "ajustar", "texto", "aprovar")

SCHEMA = """
CREATE TABLE IF NOT EXISTS nucleo_degraus (
  alvo text PRIMARY KEY,
  degrau text NOT NULL,
  desde timestamptz NOT NULL DEFAULT now(),
  motivo text NOT NULL DEFAULT '',
  evidencia jsonb NOT NULL DEFAULT '{}',
  por text NOT NULL DEFAULT 'nucleo'
);
CREATE TABLE IF NOT EXISTS nucleo_pedidos (
  id bigserial PRIMARY KEY,
  alvo text NOT NULL,
  acao text NOT NULL,
  valor jsonb,
  texto text NOT NULL DEFAULT '',
  quem text NOT NULL DEFAULT 'painel',
  em timestamptz NOT NULL DEFAULT now(),
  estado text NOT NULL DEFAULT 'aberto',
  resposta text,
  respondido_em timestamptz
);
CREATE INDEX IF NOT EXISTS nucleo_pedidos_alvo ON nucleo_pedidos (alvo, id);
CREATE TABLE IF NOT EXISTS nucleo_historico (
  id bigserial PRIMARY KEY,
  alvo text NOT NULL,
  de text,
  para text NOT NULL,
  motivo text NOT NULL DEFAULT '',
  evidencia jsonb NOT NULL DEFAULT '{}',
  estimativa jsonb NOT NULL DEFAULT '{}',
  por text NOT NULL DEFAULT 'nucleo',
  em timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS nucleo_historico_alvo ON nucleo_historico (alvo, id);
"""


def init() -> None:
    db.script(SCHEMA)
    from . import juiz, replicas, sessao
    juiz.init()
    sessao.init()

    replicas.leader_loop("nucleo", tick, TICK_S)


# ------------------------------------------------------------------ os critérios (puros)

def julgar_braco(base: dict, braco: dict) -> tuple[bool, str]:
    """O braço venceu a base: o bastante de cada lado, acerto e correções sem piorar além do ruído, e menos tokens ou
    menos custo por acerto."""
    if min(base.get("validas") or 0, braco.get("validas") or 0) < MIN_VALIDAS:
        return False, f"menos de {MIN_VALIDAS} combinações válidas"
    a, b = base.get("taxa_acerto"), braco.get("taxa_acerto")
    if a is None or b is None or b < a - TOL_ACERTO:
        return False, f"acerto {b} contra {a} da base"
    ca, cb = base.get("correcoes_media"), braco.get("correcoes_media")
    if ca is not None and cb is not None and cb > ca + TOL_CORRECOES:
        return False, f"correções {cb:.2f} contra {ca:.2f}"
    for m in ("tokens_por_acerto", "custo_por_acerto"):
        x, y = base.get(m), braco.get(m)
        if x and y is not None and y < x:
            return True, f"{m} {y:.0f} contra {x:.0f} da base ({(y - x) / x:+.0%}), acerto {b:.0%} contra {a:.0%}"
    return False, "sem ganho em tokens nem em custo por acerto"


def julgar_guarda(com: list[float], sem: list[float]) -> tuple[str | None, str]:
    """Em guarda: "voltar" quando o acerto dos jobs com o alvo cai mais que QUEDA abaixo dos de antes; "aplicar" depois de
    GUARDA_JOBS jobs sem regressão; None enquanto falta dado."""
    if len(com) < MIN_GUARDA or not sem:
        return None, f"{len(com)} jobs em guarda"
    mc, ms = sum(com) / len(com), sum(sem) / len(sem)
    if mc < ms - QUEDA:
        return "voltar", f"acerto {mc:.0%} em {len(com)} jobs contra {ms:.0%} antes"
    if len(com) >= GUARDA_JOBS and mc >= ms - TOL_ACERTO:
        return "aplicar", f"{len(com)} jobs com acerto {mc:.0%} contra {ms:.0%} antes"
    return None, f"acerto {mc:.0%} em {len(com)} jobs contra {ms:.0%} antes"


# ------------------------------------------------------------------ o estado

def degraus() -> dict[str, dict]:
    return {r["alvo"]: r for r in db.q("SELECT alvo, degrau, desde, motivo, evidencia, por FROM nucleo_degraus")}


def mudar(alvo: str, degrau: str, motivo: str, evidencia: dict | None = None, por: str = "nucleo",
          estimativa: dict | None = None) -> None:
    """Grava o degrau e, quando ele muda (ou o núcleo propõe), uma linha no histórico com a estimativa (nucleo_fluxo.py)."""
    from . import nucleo_fluxo
    antes = db.one("SELECT degrau FROM nucleo_degraus WHERE alvo = %s", alvo)
    de = antes["degrau"] if antes else None
    if de != degrau or (evidencia or {}).get("proposto"):
        nucleo_fluxo.registrar(alvo, de, degrau, motivo, evidencia or {}, estimativa or {}, por)
    db.q("""INSERT INTO nucleo_degraus (alvo, degrau, motivo, evidencia, por) VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (alvo) DO UPDATE SET degrau = EXCLUDED.degrau, motivo = EXCLUDED.motivo, desde = now(),
              evidencia = EXCLUDED.evidencia, por = EXCLUDED.por""", alvo, degrau, motivo, db.j(evidencia or {}), por)
    db.log("nucleo", f"{alvo}: {degrau} ({motivo})", "info")
    _cache.clear()
    from . import nucleo_decisoes, nucleo_esteira, nucleo_merge
    nucleo_esteira.limpar()
    nucleo_decisoes.limpar()
    nucleo_merge.limpar()


_cache: dict[str, tuple[float, dict]] = {}


def ligados() -> dict[str, bool]:
    """Os mecanismos que o núcleo ligou (guarda ou aplicado), guardados 60 s. Sem banco ou sem tabela, nada."""
    return {m: True for m in ligados_degraus()}


def ligados_degraus() -> dict[str, str]:
    """Mecanismo → degrau (guarda ou aplicado), guardado 60 s: o ε do juiz depende do degrau."""
    agora = time.time()
    if "m" in _cache and agora - _cache["m"][0] < 60:
        return _cache["m"][1]
    try:
        rows = db.q("SELECT alvo, degrau FROM nucleo_degraus WHERE degrau IN ('guarda', 'aplicado') AND alvo LIKE 'mecanismo:%%'")
        out = {r["alvo"].split(":", 1)[1]: r["degrau"] for r in rows}
    except Exception:
        out = {}
    _cache["m"] = (agora, out)
    return out


# ------------------------------------------------------------------ o tick

def _alvos_do_braco(nome: str) -> list[str]:
    from .contexto import bracos
    if nome.startswith("trajeto:"):
        return [nome]
    if nome in bracos.BRACOS and len(bracos.BRACOS[nome][0]) == 1:
        return [f"mecanismo:{k}" for k in bracos.BRACOS[nome][0]]
    return []  # "tudo" e braços com vários mecanismos não provam um só


def _acertos(mecanismo: str, desde: Any, degrau: str = "guarda") -> dict[str, list[float]]:
    """O resultado dos jobs de produção. Para a guarda de hoje: "com" (o mecanismo ligado desde o degrau) e "sem" (os de
    antes, a mesma quantidade). Para o juiz, só os jobs que chegaram ao code (a chave do mecanismo gravada no passo):
    "com_juiz" (ligado e fora do ε) e "agora" (desligado e no ε, juiz.sem_alvo): o que a regra do repositório, o ticket
    ou a morte antes do code desligou não entra em nenhum dos dois lados."""
    from . import condutancia as cd, juiz
    alvo = f"mecanismo:{mecanismo}"
    rows = db.q("""
        SELECT j.id, j.status, j.retries, j.result ? 'delivery' AS delivered, j.result ? 'errada' AS errada, j.created_at >= %s AS depois,
               greatest(jsonb_array_length(coalesce(j.result->'gate_history', '[]')) - 1, 0) AS fixes,
               (SELECT (t.payload->'mecanismos'->>%s)::boolean FROM tasks t WHERE t.job_id = j.id AND t.key = 'code') AS chave
        FROM jobs j WHERE (j.result ? 'delivery' OR j.status IN ('rejected', 'gates_failed'))
          AND coalesce(j.ticket->>'kind', '') <> ALL(%s) ORDER BY j.id DESC LIMIT 400""", desde, mecanismo, list(cd.FORA))
    com, sem, com_juiz, agora = [], [], [], []
    for r in rows:
        e = cd.resultado(bool(r["delivered"]), r["status"], int(r["fixes"] or 0), int(r["retries"] or 0), bool(r.get("errada")))
        if e is None:
            continue
        lig = bool(r["chave"])
        if r["depois"] and lig:
            com.append(e)
        elif not r["depois"] and not lig:
            sem.append(e)
        if not r["depois"] or r["chave"] is None:
            continue
        # O ε de aplicado (3%) está dentro do de guarda (10%): o job desligado no ε de guarda conta como sem, e o ligado
        # só conta como com se não está no ε do degrau de agora (o ligado por regra dentro do ε não conta duas vezes).
        if not lig and juiz.sem_alvo(r["id"], alvo, "guarda"):
            agora.append(e)
        elif lig and not juiz.sem_alvo(r["id"], alvo, degrau):
            com_juiz.append(e)
    return {"com": com, "sem": sem[:max(len(com), MIN_GUARDA)], "com_juiz": com_juiz, "agora": agora}


def tick() -> int:
    """Uma volta: sobe o que a campanha e o sintético provaram, acompanha o que está em guarda. Devolve quantos alvos
    mudaram. As linhas que a volta grava no histórico dividem a mesma geração (nucleo_fluxo.py)."""
    from . import nucleo_fluxo
    with nucleo_fluxo.geracao():
        return _tick()


def _tick() -> int:
    from . import nucleo_esteira, nucleo_fluxo
    from .contexto import bracos
    atual, mudou = degraus(), 0
    vistos: set[str] = set()
    for c in bracos.campanhas(10):
        base = (c["bracos"].get("base") or {})
        if any((t.get("status") or "") not in ("done", "finished") for t in c["bracos"].values()):
            continue
        for nome, t in c["bracos"].items():
            for alvo in _alvos_do_braco(nome):
                if alvo in vistos:
                    continue
                vistos.add(alvo)  # vale a campanha mais nova de cada alvo
                d = atual.get(alvo, {}).get("degrau", "sombra")
                if d != "sombra":
                    continue
                if (atual.get(alvo, {}).get("evidencia") or {}).get("voltou_de") == c["campanha"]:
                    continue  # voltou pela guarda com esta campanha: só uma campanha nova (ou a pessoa) sobe de novo
                ganhou, motivo = julgar_braco(base, t)
                if not ganhou:
                    continue
                ev = {"campanha": c["campanha"], "braco": nome, "contra_base": t.get("contra_base")}
                est = nucleo_fluxo.estimar_braco(base, t)
                if MODO == "auto":
                    mudar(alvo, "guarda", f"venceu a base na campanha {c['campanha']}: {motivo}", ev, estimativa=est)
                    mudou += 1
                elif atual.get(alvo, {}).get("evidencia", {}).get("proposto") != c["campanha"]:
                    mudar(alvo, "sombra", f"subiria para guarda: {motivo}", {**ev, "proposto": c["campanha"]}, estimativa=est)
    from . import juiz
    guarda = juiz.sombreado(julgar_guarda)  # o juiz único em sombra ao lado de cada guarda (juiz.py)
    for alvo, r in degraus().items():
        if r["degrau"] not in ("guarda", "aplicado") or not alvo.startswith("mecanismo:"):
            continue
        lados = _acertos(alvo.split(":", 1)[1], r["desde"], r["degrau"])
        com, sem = lados["com"], lados["sem"]
        acao, motivo = guarda(com, sem, alvo=alvo, agora=lados["agora"], com_juiz=lados["com_juiz"])
        if acao == "voltar":
            ev = {**(r["evidencia"] or {}), "voltou_de": (r["evidencia"] or {}).get("campanha")}
            mudar(alvo, "sombra", f"voltou sozinho: {motivo}", ev, estimativa=nucleo_fluxo.medida(com, sem))
            mudou += 1
        elif acao == "aplicar" and r["degrau"] == "guarda":
            mudar(alvo, "aplicado", f"sem regressão: {motivo}", r["evidencia"], estimativa=nucleo_fluxo.medida(com, sem))
            mudou += 1
    from . import nucleo_decisoes, nucleo_mcp, nucleo_merge
    mudou += nucleo_mcp.tick(degraus(), mudar, MODO)
    from . import entrega, regressao
    regressao.tick()  # só acusa (logs do painel): não muda degrau
    entrega.atualizar()  # o peso vivo da entrega e os jobs fora do regime lexicográfico
    from . import aprendiz
    mudou += aprendiz.tick(degraus(), mudar, MODO)
    mudou += nucleo_esteira.tick(degraus(), mudar, MODO, guarda)
    mudou += nucleo_decisoes.tick(degraus(), mudar, MODO, guarda)
    try:
        mudou += nucleo_decisoes.tick_projetos(degraus(), mudar, MODO)
    except Exception as e:
        db.log("nucleo", f"saída da sombra por projeto: {e}", "warn")
    return mudou + nucleo_merge.tick(degraus(), mudar, MODO, guarda)


# ------------------------------------------------------------------ os cartões e os pedidos

def pedidos(alvo: str | None = None, limite: int = 200) -> list[dict]:
    return db.q("""SELECT id, alvo, acao, valor, texto, quem, em, estado, resposta, respondido_em FROM nucleo_pedidos
                   WHERE (%s::text IS NULL OR alvo = %s) ORDER BY id DESC LIMIT %s""", alvo, alvo, limite)


def cartoes(repo: str | None = None) -> list[dict]:
    """Um cartão por decisão do núcleo: o degrau, o número que a sustenta, de onde vem e a conversa."""
    from . import ambiente, forja, mecanismos
    from .contexto import bracos
    estado, conversa = degraus(), {}
    for p in pedidos():
        conversa.setdefault(p["alvo"], []).append(p)
    # O degrau de antes da última mudança de cada alvo: "voltou" é sombra vindo de guarda ou aplicado, sem ler o motivo.
    try:
        anterior = {r["alvo"]: r["de"] for r in db.q("""SELECT DISTINCT ON (alvo) alvo, de FROM nucleo_historico
                                                        WHERE de IS DISTINCT FROM para ORDER BY alvo, id DESC""")}
    except UndefinedTable:  # sem o histórico (nucleo_fluxo não iniciou), sem o anterior
        anterior = {}
    out = []

    def cartao(alvo: str, tipo: str, titulo: str, numero: Any, fonte: str) -> None:
        d = estado.get(alvo) or {"degrau": "sombra", "motivo": "", "evidencia": {}, "por": "nucleo", "desde": None}
        out.append({"alvo": alvo, "tipo": tipo, "titulo": titulo, "degrau": d["degrau"], "anterior": anterior.get(alvo), "motivo": d["motivo"],
                    "desde": d["desde"], "por": d["por"], "numero": numero, "fonte": fonte,
                    "acoes": [a for a in ACOES if not (a == "recusar" and d["degrau"] == "recusado")
                              and not (a == "reativar" and d["degrau"] != "recusado")
                              and not (a == "aprovar" and not (alvo.startswith("decisao:") and "@" in alvo))],
                    "pedidos": list(reversed(conversa.get(alvo, [])))})

    for nome, (_, _, mede) in bracos.BRACOS.items():
        if nome != "base":
            cartao(f"mecanismo:{nome}", "mecanismo", mede, {"padrao": nome not in mecanismos.DESLIGADOS},
                   f"/api/esteira/token-eficiente (braço {nome})")
    if repo:
        try:
            from . import condutancia_trajetos as ct
            for n in ct.api_condutancia(repo)["niveis"]:
                cartao(f"trajeto:{n['nivel']}@{repo}", "trajeto", f"trajeto do nível {n['nivel']}",
                       {"escolheria": n.get("escolheria"), "explora": n.get("explora"), "pelo_prior": n.get("pelo_prior")},
                       f"/api/esteira/trajetos/condutancia?repo={repo}")
        except Exception as e:
            db.log("nucleo", f"condutância dos trajetos: {e}", "warn")
        for p in forja.api_forja(repo)["propostas"][:5]:
            f = p["formas"][0]
            cartao(f"forja:{p['assinatura']}@{repo}", "forja", f"{p['escolhida']} para {p['assinatura']}",
                   {"v_mes": f["v_mes"], "tokens_mes": f["tokens_mes"], "horas_mes": f["horas_mes"], "capacidade_mes": f["capacidade_mes"]},
                   f"/api/esteira/forja?repo={repo}")
    from . import esteira_nova, nucleo_esteira
    try:
        projs = nucleo_esteira.projetos()
    except Exception:
        projs = []
    for p in projs:
        if repo and p["repo"] != repo:
            continue
        for nome in esteira_nova.MUDANCAS:
            dono = nome in (p.get("esteira_nova") or [])
            cartao(nucleo_esteira.alvo(nome, p["id"]), "esteira", f"{nome} no projeto {p['id']} ({p['repo']})",
                   {"ligada_pelo_dono": dono, "mistura": p["mistura"]}, f"/api/esteira/nucleo/historico?alvo=esteira:{nome}@{p['id']}")
    from . import nucleo_decisoes, nucleo_merge
    for p in projs:
        if not repo or p["repo"] == repo:
            cartao(f"merge:trem@{p['id']}", "merge", f"trem de merge no projeto {p['id']} ({p['repo']})",
                   {"ligado": nucleo_merge.ligado(p["id"])}, f"/api/esteira/nucleo/conectoma?projeto={p['id']}")
    for ponto in nucleo_decisoes.PONTOS:
        cartao(f"decisao:{ponto}", "decisao", f"a sombra do ponto {ponto} age", {"age": nucleo_decisoes.age(ponto)},
               "/api/decisoes/grafo e python3 -m app.decisoes_replay")
    for alvo, r in estado.items():
        if alvo.startswith("decisao:") and "@" in alvo:
            ponto, _, proj = alvo.split(":", 1)[1].partition("@")
            if repo and not any(str(p["id"]) == proj and p["repo"] == repo for p in projs):
                continue
            crit = (r.get("evidencia") or {}).get("criterio") or {}
            cartao(alvo, "decisao", f"{ponto} sai da sombra no projeto {proj}",
                   {k: crit.get(k) for k in ("n", "precisa", "sai", "mediana_erro", "vies", "cobertura_p90", "acerto", "valor")},
                   f"/api/esteira/sombra/saida?projeto={proj}")
    from . import nucleo_mcp
    try:
        for nome, d in nucleo_mcp.estado().items():
            cartao(f"mcp:{nome}", "mcp", f"MCP {nome}: {'um para N jobs' if d['organizacao'] == 'compartilhado' else 'um por job'}",
                   {k: d[k] for k in ("organizacao", "execucoes", "partida_p50_s", "memoria_p50_mb", "ociosas", "tokens_catalogo")},
                   "/api/esteira/nucleo/mcps")
    except Exception as e:
        db.log("nucleo", f"cartões dos MCPs: {e}", "warn")
    for lac in ambiente.api_lacunas()[:10]:
        cartao(f"ambiente:{lac.get('worker')}:{lac.get('grupo')}", "ambiente", f"{lac.get('grupo')} não roda em {lac.get('worker')}",
               {"motivo": lac.get("motivo")}, "/api/ambiente/lacunas")
    return out


class PedidoInput(BaseModel):
    alvo: str = Field(min_length=1, max_length=300)
    acao: str
    valor: dict | None = None
    texto: str = Field(default="", max_length=4000)


def pedir(body: PedidoInput) -> dict:
    """O pedido da pessoa num cartão. Recusar, reativar e ajustar valem na hora; o texto livre fica aberto até ter resposta."""
    if body.acao not in ACOES:
        raise HTTPException(400, f"ação desconhecida: {body.acao} (use {', '.join(ACOES)})")
    if body.acao == "ajustar" and (body.valor or {}).get("degrau") not in DEGRAUS:
        raise HTTPException(400, f"ajustar pede valor.degrau em {', '.join(DEGRAUS)}")
    if body.acao == "aprovar" and not body.alvo.startswith("decisao:"):
        raise HTTPException(400, "aprovar vale para os pontos de decisão (decisao:<ponto> ou decisao:<ponto>@<projeto>)")
    estado = "aberto" if body.acao == "texto" else "feito"
    r = db.one("""INSERT INTO nucleo_pedidos (alvo, acao, valor, texto, estado) VALUES (%s, %s, %s, %s, %s) RETURNING id""",
               body.alvo, body.acao, db.j(body.valor) if body.valor is not None else None, body.texto, estado)
    motivo = body.texto or f"pedido {r['id']}"
    if body.acao == "recusar":
        mudar(body.alvo, "recusado", motivo, por="pessoa")
    elif body.acao == "reativar":
        mudar(body.alvo, "sombra", motivo, por="pessoa")
    elif body.acao == "ajustar":
        mudar(body.alvo, body.valor["degrau"], motivo, {"valor": body.valor}, por="pessoa")
    return {"id": r["id"], "estado": estado}


class RespostaInput(BaseModel):
    resposta: str = Field(min_length=1, max_length=8000)
    estado: str = "respondido"


@router.get("/api/esteira/nucleo")
def api_nucleo(repo: str | None = None) -> dict:
    return {"modo": MODO, "repo": repo, "cartoes": cartoes(repo)}


@router.get("/api/esteira/nucleo/mcps")
def api_mcps() -> dict:
    """Cada MCP medido pela ponte do worker e o que o núcleo decide: um por job ou um para N jobs (nucleo_mcp.py)."""
    from . import nucleo_mcp
    return {"mcps": nucleo_mcp.estado()}


@router.get("/api/esteira/nucleo/aprendiz")
def api_aprendiz():
    """Cada ponto de decisão: as decisões fechadas, a média de cada opção na frota e o valor do aprendiz contra o da
    regra, fora da política (aprendiz.py)."""
    from . import aprendiz
    return {"pontos": aprendiz.estado()}


@router.get("/api/esteira/nucleo/alvos")
def api_alvos():
    """O catálogo dos alvos: quantas constantes de cada grupo, os estimadores e as decisões com a medida de cada um."""
    from . import alvos
    return alvos.resumo()


@router.get("/api/esteira/nucleo/tique")
def api_tique(n: int = 100):
    """O laço único: cada tarefa de fundo com a cadência, a próxima volta e as falhas, e a trilha do que rodou."""
    from . import tique
    return tique.trilha(max(1, min(n, tique.TRILHA_MAX)))


@router.get("/api/esteira/nucleo/sessao")
def api_sessao(dias: int = 60):
    """D14 em sombra: retomar a sessão do Fixer ou começar nova. O replay do fix-2 em diante e o que a sombra gravou."""
    from . import sessao
    return sessao.estado(max(1, min(dias, 365)))


@router.get("/api/esteira/nucleo/aprendiz/migracao")
def api_aprendiz_migracao(dias: int = 180):
    """O replay da migração para o aprendiz hierárquico: por peça (condutância, trajetos, MCPs), em quantas decisões a
    conta nova escolheria o mesmo que a antiga, com a informação que existia na hora."""
    from . import aprendiz_migracao
    return aprendiz_migracao.estado(max(1, min(dias, 365)))


@router.get("/api/esteira/nucleo/juiz")
def api_juiz():
    """O juiz único em sombra: por alvo em guarda, o veredito da guarda de hoje e o do juiz, e a concordância."""
    from . import juiz
    return juiz.estado()


@router.get("/api/esteira/nucleo/estimadores")
def api_estimadores(alvo: str | None = None):
    """As estatísticas suficientes do registro, decaídas para agora: peso efetivo, média, p50, p90 e p95 por chave."""
    from . import estimadores, registro
    return {"celulas": registro.estado(alvo), "comparar": estimadores.comparar()}


@router.post("/api/esteira/nucleo/pedidos", status_code=201)
def api_pedir(body: PedidoInput) -> dict:
    return pedir(body)


@router.get("/api/esteira/nucleo/pedidos")
def api_pedidos(alvo: str | None = None, abertos: bool = False) -> dict:
    ps = pedidos(alvo)
    return {"pedidos": [p for p in ps if not abertos or p["estado"] == "aberto"]}


@router.patch("/api/esteira/nucleo/pedidos/{pid}")
def api_responder(pid: int, body: RespostaInput) -> dict:
    r = db.one("""UPDATE nucleo_pedidos SET resposta = %s, estado = %s, respondido_em = now() WHERE id = %s RETURNING id""",
               body.resposta, body.estado, pid)
    if not r:
        raise HTTPException(404, "pedido não encontrado")
    return {"id": pid, "estado": body.estado}
