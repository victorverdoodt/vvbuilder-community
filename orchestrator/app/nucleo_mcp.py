"""Como organizar cada MCP: um por job ou um servidor compartilhado por N jobs, pela eficiência medida (decisão 1,
vvpost/docs/decisoes/0001-onde-roda-cada-mcp.md).

O worker abre cada MCP pela ponte (worker ponte_mcp.py) e devolve no resultado do passo uma medida por servidor aberto
(mcps_medidos): a partida até a primeira resposta, o pico de memória, as chamadas de ferramenta, os bytes e a duração.
Daqui sai, por MCP:

    organização   um por job (o padrão) ou compartilhado: um servidor para N jobs só vale para o MCP que não lê nada do
                  job (compartilhavel, no catálogo do worker) e que custa caro para subir a cada execução (partida de
                  PARTIDA_MIN_S ou mais) ou para manter um por job (MEMORIA_MIN_MB ou mais de pico)
    tokens        o MCP que quase nunca é chamado (OCIOSO das execuções sem chamada nenhuma) só gasta tokens: o catálogo
                  dele vai em cada turno. Quanto mais caro o catálogo, menos execuções o núcleo espera (minimo). A estimativa é a saída mediana das execuções sem chamada (o initialize e o
                  tools/list) em tokens (4 bytes cada). O catálogo de menos de TOKENS_MIN_OCIOSO tokens nunca sai: o
                  que ele poupa não paga o item raro que precisa dele

Nenhuma regra é de um projeto: as duas decisões saem das medidas, para qualquer repositório, e passam pela escada do
núcleo (sombra, guarda, aplicado):

    mcp:<nome>            compartilhado em guarda: o despacho manda o MCP para o serviço do projeto (mcp_lugares, o
                          contêiner do oráculo do worker, oraculo.servir); a decisão que volta para um por job o tira
    mcp:<nome>@<repo>     ocioso no repositório em guarda: o despacho manda o MCP sob demanda nos passos dele
                          (mcp_desligados; o worker o deixa com listar, descrever e chamar, ou o tira sem o mecanismo). A
                          guarda vence em EXPLORA_DIAS: o MCP volta, é medido de novo, e o núcleo decide outra vez

    GET /api/esteira/nucleo/mcps     as medidas e a decisão de cada MCP
"""

from __future__ import annotations

import time
from statistics import median
from typing import Any, Callable

from . import db

DIAS = 14
MIN_AMOSTRAS = 20
MIN_RAPIDO = 5         # o mínimo para o MCP de catálogo caro sair do repositório em que não é chamado
TOKENS_REF = 8000      # o catálogo até aqui espera as MIN_AMOSTRAS
PARTIDA_MIN_S = 2.0
MEMORIA_MIN_MB = 256
OCIOSO = 0.9
BYTES_POR_TOKEN = 4
EXPLORA_DIAS = 7
# O que o núcleo nunca tira de um passo: o MCP do VVPost é a porta do agente para o contrato e a documentação, e o visao
# é o olho do Revisor na conferência visual. O visao só é chamado no item de critério visual, então parece ocioso no
# repositório; fora dele o Revisor aprova sem ver (DW3, 08/11: jobs 470 e 471 com visual_vistos 0 desde 00:10Z).
# O oraculo só liga no projeto que o declara (ext_oraculo.py da ferramenta re) e é chamado no item de engenharia reversa: medido em 22
# execuções de um dia, parecia ocioso e saiu do DW3 de 07/11 22:06 a 09/11 09:29; nesse tempo o agente procurou o
# Ghidra à mão e a leitura do C gerado no build-cache subiu de 14 para 84 por job.
FIXOS = frozenset({"vvpost", "visao", "oraculo"})
# O ocioso só sai do repositório quando o catálogo pesa: abaixo disto por turno, tirar poupa quase nada e o item raro que
# precisa dele fica sem (DW3, 08/11: o kit, o oráculo e a visão, de 190 a 1.100 tokens, saíram junto com o REA, de 76 mil,
# por estarem sem chamada em 90 % das execuções; o oráculo foi chamado em 2 de 22). Sem a medida do catálogo, fica.
TOKENS_MIN_OCIOSO = 2000


def amostras(dias: int = DIAS) -> list[dict]:
    """Cada MCP aberto pela ponte, com o repositório do job."""
    return [{**r["m"], "repo": r["repo"]} for r in db.q(
        """SELECT m, j.repo FROM tasks t JOIN jobs j ON j.id = t.job_id,
                  jsonb_array_elements(CASE WHEN jsonb_typeof(t.result->'mcps_medidos') = 'array'
                                            THEN t.result->'mcps_medidos' ELSE '[]'::jsonb END) m
           WHERE t.result ? 'mcps_medidos' AND t.finished_at > now() - make_interval(days => %s)
           ORDER BY t.id DESC LIMIT 5000""", dias) if isinstance(r.get("m"), dict)]


def _num(xs: list[Any]) -> list[float]:
    return [float(x) for x in xs if isinstance(x, (int, float)) and not isinstance(x, bool)]


def resumo(medidas: list[dict]) -> dict[str, dict]:
    por: dict[str, list[dict]] = {}
    for m in medidas:
        if isinstance(m, dict) and isinstance(m.get("mcp"), str):
            por.setdefault(m["mcp"], []).append(m)
    out = {}
    for nome, ms in por.items():
        partidas = _num([m.get("partida_s") for m in ms])
        memorias = _num([m.get("memoria_kb") for m in ms])
        sem_chamada = [m for m in ms if not m.get("chamadas")]
        # Sob demanda (worker enxuto_mcp.SobDemanda), o que chega ao agente é a lista curta da ponte: o catálogo de verdade
        # é o que o servidor mandou ("antes"), senão o barato_por_repo o traria de volta inteiro.
        catalogo = _num([(m["enxuto"].get("antes") if isinstance(m.get("enxuto"), dict) and m["enxuto"].get("sob_demanda")
                          else m.get("bytes_saida")) for m in sem_chamada])
        out[nome] = {
            "execucoes": len(ms),
            "compartilhavel": any(m.get("compartilhavel") for m in ms),
            "partida_p50_s": round(median(partidas), 2) if partidas else None,
            "memoria_p50_mb": round(median(memorias) / 1024) if memorias else None,
            "chamadas_media": round(sum(_num([m.get("chamadas") for m in ms])) / len(ms), 2),
            "ociosas": round(len(sem_chamada) / len(ms), 2),
            "tokens_catalogo": round(median(catalogo) / BYTES_POR_TOKEN) if catalogo else None,
            # O catálogo enxuto da ponte (worker enxuto_mcp.py): quantas execuções o tiveram, os tokens que ele poupou por
            # turno e os descrever_ferramenta por execução, o turno a mais que ele cobra (a troca que o núcleo pesa).
            "enxutas": len(enx := [m["enxuto"] for m in ms if isinstance(m.get("enxuto"), dict)]),
            "tokens_poupados": round(median(_num([e.get("antes", 0) - e.get("depois", 0) for e in enx])) / BYTES_POR_TOKEN) if enx else None,
            "descricoes_media": round(sum(_num([e.get("descricoes") for e in enx])) / len(enx), 2) if enx else None,
        }
    return out


def decidir(nome: str, r: dict) -> dict:
    """A organização e o motivo, com os números."""
    if r["execucoes"] < (n_min := minimo(r.get("tokens_catalogo"))):
        return {"organizacao": "job", "motivo": f"{r['execucoes']} execução(ões) medida(s), menos que {n_min}: um por job",
                "ocioso": False}
    caro = []
    if (r["partida_p50_s"] or 0) >= PARTIDA_MIN_S:
        caro.append(f"partida mediana de {r['partida_p50_s']} s")
    if (r["memoria_p50_mb"] or 0) >= MEMORIA_MIN_MB:
        caro.append(f"{r['memoria_p50_mb']} MB de memória por execução")
    ocioso = r["ociosas"] >= OCIOSO
    tokens = (f"; {round(r['ociosas'] * 100)}% das execuções sem chamada, cada uma com ~{r['tokens_catalogo']} tokens de "
              "catálogo por turno" if ocioso and r.get("tokens_catalogo") else "")
    if caro and r["compartilhavel"]:
        return {"organizacao": "compartilhado", "ocioso": ocioso,
                "motivo": f"não lê nada do job e custa caro a cada execução ({', '.join(caro)}): um servidor para N jobs{tokens}"}
    if caro:
        return {"organizacao": "job", "ocioso": ocioso,
                "motivo": f"custa caro ({', '.join(caro)}), mas lê a pasta do job: um por job{tokens}"}
    return {"organizacao": "job", "ocioso": ocioso,
            "motivo": f"sobe em {r['partida_p50_s']} s com {r['memoria_p50_mb']} MB: um por job custa pouco{tokens}"}


def estado(medidas: list[dict] | None = None) -> dict[str, dict]:
    r = resumo(amostras() if medidas is None else medidas)
    return {nome: {**v, **decidir(nome, v)} for nome, v in sorted(r.items())}


def minimo(tokens_catalogo: int | None) -> int:
    """As execuções que o ocioso precisa: MIN_AMOSTRAS para o catálogo de TOKENS_REF tokens ou menos, e menos quanto
    mais caro ele é (cada execução a mais custa o catálogo em cada turno), até MIN_RAPIDO. O REA, com ~75 mil tokens
    por turno, sai com MIN_RAPIDO execuções sem chamada; um MCP de 2 mil tokens espera as MIN_AMOSTRAS."""
    if not tokens_catalogo or tokens_catalogo <= TOKENS_REF:
        return MIN_AMOSTRAS
    return max(MIN_RAPIDO, min(MIN_AMOSTRAS, -(-MIN_AMOSTRAS * TOKENS_REF // int(tokens_catalogo))))


def ociosos_por_repo(medidas: list[dict]) -> dict[tuple[str, str], dict]:
    """(MCP, repositório) sem chamada em OCIOSO das execuções, com minimo(tokens do catálogo) ou mais nele."""
    por: dict[tuple[str, str], list[dict]] = {}
    for m in medidas:
        if (isinstance(m, dict) and isinstance(m.get("mcp"), str) and isinstance(m.get("repo"), str) and m["mcp"] not in FIXOS
                and not m.get("do_projeto")):
            por.setdefault((m["mcp"], m["repo"]), []).append(m)
    out = {}
    for chave, ms in por.items():
        r = resumo(ms)[chave[0]]
        if r["execucoes"] >= minimo(r["tokens_catalogo"]) and r["ociosas"] >= OCIOSO and _pesa(r):
            out[chave] = r
    return out


def do_projeto_por_repo(medidas: list[dict]) -> set[tuple[str, str]]:
    """(MCP, repositório) que o projeto declara (worker mcps.CATALOGO, do_projeto: o oráculo, a visão, o ambiente): ligado
    porque o projeto pede, e chamado só no item que precisa. A regra geral por trás dos FIXOS: o núcleo nunca o tira."""
    return {(m["mcp"], m["repo"]) for m in medidas if isinstance(m, dict) and m.get("do_projeto")
            and isinstance(m.get("mcp"), str) and isinstance(m.get("repo"), str)}


def _pesa(r: dict) -> bool:
    return (r.get("tokens_catalogo") or 0) >= TOKENS_MIN_OCIOSO


def baratos_por_repo(medidas: list[dict]) -> set[tuple[str, str]]:
    """(MCP, repositório) com o catálogo medido abaixo de TOKENS_MIN_OCIOSO: o que está fora por ocioso volta."""
    por: dict[tuple[str, str], list[dict]] = {}
    for m in medidas:
        if isinstance(m, dict) and isinstance(m.get("mcp"), str) and isinstance(m.get("repo"), str):
            por.setdefault((m["mcp"], m["repo"]), []).append(m)
    return {k for k, ms in por.items() if resumo(ms)[k[0]].get("tokens_catalogo") is not None
            and not _pesa(resumo(ms)[k[0]])}


_cache: dict[str, tuple[float, Any]] = {}


def _em_guarda(prefixo: str) -> list[dict]:
    agora = time.time()
    if prefixo in _cache and agora - _cache[prefixo][0] < 60:
        return _cache[prefixo][1]
    try:
        rows = db.q("SELECT alvo, degrau, desde FROM nucleo_degraus WHERE degrau IN ('guarda', 'aplicado') AND alvo LIKE %s", prefixo + "%%") or []
    except Exception:
        rows = []
    _cache[prefixo] = (agora, rows)
    return rows


def lugares() -> dict[str, str]:
    """Os MCPs que o núcleo pôs no serviço do projeto: {nome: "servico"}, para o task (mcp_lugares)."""
    return {r["alvo"].split(":", 1)[1]: "servico" for r in _em_guarda("mcp:") if "@" not in r["alvo"]}


def desligados(repo: str | None) -> list[str]:
    """Os MCPs que o núcleo tirou do repositório por não serem chamados nele (mcp_desligados)."""
    if not repo:
        return []
    nomes = (r["alvo"][4:].rsplit("@", 1)[0] for r in _em_guarda("mcp:") if r["alvo"].endswith("@" + repo))
    return sorted(n for n in nomes if n not in FIXOS)  # o fixo que saiu antes de ser fixo volta já, sem esperar a volta


def tick(atual: dict[str, dict], mudar: Callable, modo: str, medidas: list[dict] | None = None) -> int:
    """Uma volta: cada MCP no lugar que as medidas pedem e fora do repositório em que só gasta tokens. No modo sombra,
    só diz o que faria. Devolve quantos alvos mudaram de degrau."""
    try:
        medidas = amostras() if medidas is None else medidas
        decisoes = estado(medidas)
        ociosos = ociosos_por_repo(medidas)
        baratos = baratos_por_repo(medidas)
        do_projeto = do_projeto_por_repo(medidas)
    except Exception as e:  # medir ajuda, nunca derruba a volta do núcleo
        db.log("nucleo", f"medidas dos MCPs: {e}", "warn")
        return 0
    mudou = 0
    campos = ("execucoes", "partida_p50_s", "memoria_p50_mb", "ociosas", "tokens_catalogo")
    for nome, d in decisoes.items():
        alvo, r = f"mcp:{nome}", atual.get(f"mcp:{nome}") or {}
        degrau, ev = r.get("degrau", "sombra"), {**{k: d[k] for k in campos}, "organizacao": d["organizacao"]}
        if degrau == "recusado":
            continue
        if d["organizacao"] == "compartilhado" and degrau == "sombra":
            if modo == "auto":
                mudar(alvo, "guarda", d["motivo"], ev)
                mudou += 1
            elif r.get("motivo") != f"subiria para guarda: {d['motivo']}":
                mudar(alvo, "sombra", f"subiria para guarda: {d['motivo']}", {**ev, "proposto": d["motivo"]})
        elif d["organizacao"] == "job" and degrau in ("guarda", "aplicado"):
            mudar(alvo, "sombra", f"voltou sozinho: {d['motivo']}", ev)
            mudou += 1
        elif degrau == "sombra" and r.get("motivo") != d["motivo"]:
            mudar(alvo, "sombra", d["motivo"], ev)
    agora = time.time()
    for (nome, repo), v in ociosos.items():
        alvo, r = f"mcp:{nome}@{repo}", atual.get(f"mcp:{nome}@{repo}") or {}
        if r.get("degrau", "sombra") != "sombra" or modo != "auto":
            continue
        if (r.get("evidencia") or {}).get("voltou") and _idade_dias(r.get("desde"), agora) < DIAS:
            continue  # voltou para ser medido: a janela ainda tem as execuções de antes
        mudar(alvo, "guarda", f"sem chamada em {round(v['ociosas'] * 100)}% de {v['execucoes']} execuções em {repo}: sai dos "
              f"passos dele (~{v['tokens_catalogo'] or '?'} tokens de catálogo por turno)", {k: v[k] for k in campos})
        mudou += 1
    for alvo, r in atual.items():
        nome, _, repo = alvo[4:].partition("@") if alvo.startswith("mcp:") else ("", "", "")
        if repo and r.get("degrau") in ("guarda", "aplicado") and (nome in FIXOS or (nome, repo) in do_projeto):
            mudar(alvo, "sombra", f"volta: {nome} é fixo ou do projeto, e o núcleo não o tira de um repositório",
                  {**(r.get("evidencia") or {}), "voltou": True})
            mudou += 1
            continue
        if repo and r.get("degrau") in ("guarda", "aplicado") and (nome, repo) in baratos:
            # Saiu antes do piso de tokens: o catálogo barato não paga o item que fica sem ele.
            mudar(alvo, "sombra", f"volta: o catálogo de {nome} custa menos de {TOKENS_MIN_OCIOSO} tokens por turno",
                  {**(r.get("evidencia") or {}), "voltou": True})
            mudou += 1
            continue
        # A guarda do ocioso vence: o MCP volta ao repositório e é medido de novo (o repositório pode ter mudado).
        if alvo.startswith("mcp:") and "@" in alvo and r.get("degrau") in ("guarda", "aplicado") and _idade_dias(r.get("desde"), agora) >= EXPLORA_DIAS:
            mudar(alvo, "sombra", f"volta a ser medido depois de {EXPLORA_DIAS} dias fora", {**(r.get("evidencia") or {}), "voltou": True})
            mudou += 1
    if mudou:
        _cache.clear()
    return mudou


def _idade_dias(desde: Any, agora: float) -> float:
    try:
        return (agora - desde.timestamp()) / 86400
    except AttributeError:
        return 0.0
