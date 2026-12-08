"""O aprendiz de cada ponto de decisão: aprende com o próprio histórico da tabela decisoes (decisoes.py), sem regra de
projeto. É a fase 1 do núcleo único (o desenho está no doc "Núcleo único do orquestrador").

Cada ponto já grava o contexto, as opções, a escolha, a política que agiu e a probabilidade dela (propensao), e o
fechamento grava a recompensa (0 a 1). Daqui sai, por ponto:

    posterior     uma Beta por opção: o que a frota inteira viu, encolhido para no máximo FROTA_MAX observações, mais o
                  que o projeto (ou o repositório, no job avulso) viu inteiro. O projeto novo parte da frota; o projeto
                  com histórico decide pelo dele
    sugestao      Thompson sampling: um sorteio de cada Beta, a maior ganha. A probabilidade da escolha (para avaliar
                  outra política depois, sem rodar) sai de SORTEIOS sorteios
    avaliacao     o valor do aprendiz e o da regra nas decisões fechadas, pelo estimador de importância autonormalizado
                  (SNIPS) com a propensão gravada, e o tamanho efetivo da amostra. Só a decisão em que a política que
                  agiu podia escolher outra coisa informa sobre a outra coisa: por isso o aprendiz explora

A escada do núcleo (alvo aprendiz:<ponto>):

    sombra    a regra decide; o aprendiz só grava o que escolheria (escolha_modelo)
    guarda    o aprendiz explora: com EXPLORA de probabilidade ele decide, senão a regra; a propensão de cada escolha
              vai para a decisão. Sobe com MIN_FECHADAS decisões fechadas no ponto
    aplicado  o aprendiz decide, explorando ainda EXPLORA_APLICADO para a volta ter dado. Sobe quando o limite de baixo
              do SNIPS dele (a − Z_SOBE·erro padrão) passa o da regra, com AMOSTRA_EFETIVA_MIN; cai para sombra sozinho
              quando fica MARGEM abaixo

Um ponto entra no aprendiz pelo decidir(): quem chama passa a escolha da regra e as opções e usa o que voltar.
"""

from __future__ import annotations

import hashlib
import math
import random
import time
from collections import defaultdict
from typing import Any, Callable

from . import db

DIAS = 60
FROTA_MAX = 10.0       # observações da frota que valem, no máximo, para o projeto que ainda não tem histórico
SORTEIOS = 256
EXPLORA = 0.10
EXPLORA_APLICADO = 0.03  # aplicado não desliga a exploração: a volta sozinha precisa de dado
MIN_FECHADAS = 30
AMOSTRA_EFETIVA_MIN = 30.0
MARGEM = 0.03
Z_SOBE = 1.64           # até o juiz único: sobe para aplicado só com o limite de baixo (a − 1,64·EP) acima da regra
CACHE_S = 120.0
# Os pontos que ficam na guarda: sobem ao aplicado só quando o sintético validar a subida pelo critério de produção (o
# SNIPS daqui). A triagem saiu em 08/11: no sintético com este aprendiz e este critério (sintetico_snips.py, 600 × 5),
# ela sobe no dw3 em todas as sementes, entregando 8,7 pontos a mais que a guarda, e não entrega menos no operador nem no
# uniforme.
SO_GUARDA: frozenset[str] = frozenset()

_cache: dict[str, tuple[float, Any]] = {}


# ------------------------------------------------------------------ o posterior

def _escopo(d: dict) -> str | None:
    if d.get("projeto") is not None:
        return f"p{d['projeto']}"
    return f"r{d['repo']}" if d.get("repo") else None


def contagens(decisoes: list[dict]) -> dict[str, dict[str, list[float]]]:
    """Por escopo ("*" é a frota) e opção: [sucessos, falhas], com a recompensa fracionária. A Beta só serve à
    recompensa em [0, 1]: a de fora (um ponto que recompensa em V) não entra, em vez de ser cortada e distorcer."""
    out: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(lambda: [0.0, 0.0]))
    for d in decisoes:
        somar(out, d)
    return out


def _r01(d: dict) -> float | None:
    r = d.get("recompensa")
    if not isinstance(r, (int, float)) or isinstance(r, bool) or not d.get("escolha") or not 0.0 <= r <= 1.0:
        return None
    return float(r)


def somar(cont: dict, d: dict) -> None:
    """Soma uma decisão fechada nas contagens (incremental)."""
    if (r := _r01(d)) is None:
        return
    for esc in ("*", _escopo(d)):
        if esc:
            c = cont[esc][d["escolha"]]
            c[0] += r
            c[1] += 1.0 - r


def posterior(cont: dict[str, dict[str, list[float]]], opcoes: list[str], escopo: str | None) -> dict[str, tuple[float, float]]:
    """A Beta de cada opção no escopo: Beta(1, 1), mais a frota encolhida, mais o escopo inteiro."""
    frota, local = cont.get("*", {}), cont.get(escopo or "", {}) if escopo else {}
    out = {}
    for o in opcoes:
        fs, ff = frota.get(o, [0.0, 0.0])
        ls, lf = local.get(o, [0.0, 0.0])
        fs, ff = fs - ls, ff - lf  # a frota sem o próprio escopo
        n = fs + ff
        k = min(1.0, FROTA_MAX / n) if n else 0.0
        out[o] = (1.0 + k * fs + ls, 1.0 + k * ff + lf)
    return out


# ------------------------------------------------------------------ o hierárquico (revisão do núcleo, 3.3 e passo 4)
#
# A célula de baixo (o repositório, o nível) começa na posterior da de cima, encolhida para no máximo FROTA_MAX
# observações pelo peso (não pela contagem bruta): a média da de cima fica, a confiança cai para a de um prior. Sem
# dado próprio, a célula decide como a de cima; com dado, diverge quando o dado pede. Duas verossimilhanças:
#
#     beta_hierarquico    recompensa em [0, 1] (entrega do job, chamada do MCP): cada célula dá (sucessos, fracassos)
#     normal_hierarquico  recompensa em V (ilimitada): cada célula dá (soma ponderada, peso); o prior é (média, peso)

def encolher(peso: float, teto: float = FROTA_MAX) -> float:
    """O fator que leva um peso efetivo para no máximo `teto`."""
    return min(1.0, teto / peso) if peso > 0 else 0.0


def beta_hierarquico(celulas: list[dict[str, tuple[float, float]]], opcoes: list[str],
                     raiz: dict[str, tuple[float, float]], teto: float = FROTA_MAX) -> dict[str, tuple[float, float]]:
    """A Beta de cada opção na célula mais específica. `celulas` vai da mais geral à mais específica; cada uma dá, por
    opção, (sucessos, fracassos) já com o decaimento. `raiz` é o prior de cima de todas (o de hoje: Beta(3, 1) para o
    primeiro da lista)."""
    post = {o: raiz.get(o, (1.0, 1.0)) for o in opcoes}
    for i, cel in enumerate(celulas):
        novo = {}
        for o in opcoes:
            a, b = post[o]
            k = encolher(a + b, teto) if i else 1.0  # a raiz é prior, não dado: só a posterior de uma célula encolhe
            s, f = cel.get(o, (0.0, 0.0))
            novo[o] = (a * k + s, b * k + f)
        post = novo
    return post


def normal_hierarquico(celulas: list[dict[str, tuple[float, float]]], raiz: dict[str, tuple[float, float]],
                       teto: float = FROTA_MAX) -> dict[str, tuple[float, float]]:
    """(média, peso) de cada opção na célula mais específica: a média ponderada de V com a da célula de cima como prior,
    encolhida para no máximo `teto` de peso."""
    post = dict(raiz)
    for i, cel in enumerate(celulas):
        novo = {}
        for o, (m, w) in post.items():
            w = w * (encolher(w, teto) if i else 1.0)
            soma, peso = cel.get(o, (0.0, 0.0))
            novo[o] = ((m * w + soma) / (w + peso) if w + peso else m, w + peso)
        post = novo
    return post


def thompson(post: dict[str, tuple[float, float]], rng: random.Random, sorteios: int = SORTEIOS) -> tuple[str, dict[str, float]]:
    """A escolha de um sorteio e a probabilidade de cada opção ganhar (a frequência em `sorteios` sorteios)."""
    opcoes = sorted(post)
    escolha = max(opcoes, key=lambda o: rng.betavariate(*post[o]))
    ganhos: dict[str, int] = defaultdict(int)
    for _ in range(sorteios):
        ganhos[max(opcoes, key=lambda o: rng.betavariate(*post[o]))] += 1
    return escolha, {o: ganhos[o] / sorteios for o in opcoes}


def media(post: dict[str, tuple[float, float]]) -> dict[str, float]:
    return {o: round(a / (a + b), 3) for o, (a, b) in post.items()}


# ------------------------------------------------------------------ o histórico

def historico(ponto: str, dias: int = DIAS) -> list[dict]:
    agora = time.time()
    chave = f"h:{ponto}:{dias}"
    if chave in _cache and agora - _cache[chave][0] < CACHE_S:
        return _cache[chave][1]
    rows = db.q("""SELECT id, projeto, repo, opcoes, escolha, escolha_regra, politica, propensao, recompensa
                   FROM decisoes WHERE ponto = %s AND status = 'fechada' AND recompensa IS NOT NULL
                     AND criada > now() - make_interval(days => %s) ORDER BY id""", ponto, dias)
    _cache[chave] = (agora, rows)
    return rows


# ------------------------------------------------------------------ a avaliação fora da política

def avaliar(decisoes: list[dict], rng: random.Random | None = None) -> dict[str, Any]:
    """O valor do aprendiz e o da regra nas decisões fechadas. O aprendiz de cada decisão só vê as anteriores a ela
    (sem olhar o futuro). SNIPS: soma(w·r) / soma(w), w = π(escolha) / propensão gravada."""
    rng = rng or random.Random(0)
    ws, wr, rs, rr, n = 0.0, 0.0, 0.0, 0.0, 0
    w2 = 0.0
    antes: dict = defaultdict(lambda: defaultdict(lambda: [0.0, 0.0]))  # as contagens das anteriores, incrementais
    rs2 = 0.0
    for d in decisoes:
        opcoes = [str(o) for o in d.get("opcoes") or []] or [d["escolha"]]
        mu = float(d.get("propensao") or 0)
        r = _r01(d)
        if mu <= 0 or r is None or d["escolha"] not in opcoes:
            somar(antes, d)
            continue
        post = posterior(antes, opcoes, _escopo(d))
        _, pi = thompson(post, rng, 64)
        w = pi.get(d["escolha"], 0.0) / mu
        ws += w
        w2 += w * w
        rs += w * r
        rs2 += w * r * r
        wreg = (1.0 if d["escolha"] == (d.get("escolha_regra") or d["escolha"]) else 0.0) / mu
        wr += wreg
        rr += wreg * float(r)
        n += 1
        somar(antes, d)
    ess = ws * ws / w2 if w2 else 0.0
    va = rs / ws if ws else None
    # O erro padrão do valor do aprendiz pela amostra efetiva (a variância ponderada da recompensa).
    ep = math.sqrt(max(0.0, rs2 / ws - va * va) / ess) if ws and ess else None
    return {"decisoes": n,
            "aprendiz": round(va, 4) if va is not None else None,
            "regra": round(rr / wr, 4) if wr else None,
            "erro_padrao": round(ep, 4) if ep is not None else None,
            "amostra_efetiva": round(ess, 1)}


# ------------------------------------------------------------------ decidir

def _degrau(ponto: str) -> str:
    from . import nucleo_mcp  # o mesmo cache dos degraus em guarda ou aplicado

    for r in nucleo_mcp._em_guarda("aprendiz:"):
        if r["alvo"] == f"aprendiz:{ponto}":
            d = r.get("degrau") or "guarda"
            return "guarda" if d == "aplicado" and ponto in SO_GUARDA else d
    return "sombra"


def escolher(regra: str, opcoes: list[str], post: dict[str, tuple[float, float]], degrau: str,
             rng: random.Random) -> tuple[str, str, float, str]:
    """(escolha, política, propensão, o que o aprendiz escolheria). Pura."""
    sugestao, pi = thompson(post, rng)
    if degrau == "aplicado":
        # O aprendiz decide; em EXPLORA_APLICADO das vezes, uma opção qualquer, para a avaliação seguir tendo dado.
        uniforme = 1.0 / len(opcoes)
        explora = rng.random() < EXPLORA_APLICADO
        escolha = rng.choice(opcoes) if explora else sugestao
        prob = EXPLORA_APLICADO * uniforme + (1 - EXPLORA_APLICADO) * pi.get(escolha, 0.0)
        return escolha, "exploracao" if explora else "modelo", max(prob, 1e-6), sugestao
    if degrau == "guarda":
        explora = rng.random() < EXPLORA
        escolha = sugestao if explora else regra
        prob = EXPLORA * pi.get(escolha, 0.0) + (1 - EXPLORA) * (1.0 if escolha == regra else 0.0)
        return escolha, "exploracao" if explora else "regra", max(prob, 1e-6), sugestao
    return regra, "regra", 1.0, sugestao


def _rng(ponto: str, registro: dict) -> random.Random:
    """O sorteio de cada decisão vem do job (ou do item) e do ponto: o replay reproduz a mesma escolha."""
    base = f"{ponto}|{registro.get('job_id')}|{registro.get('item')}|{registro.get('task_key')}|" \
           f"{(registro.get('contexto') or {}).get('tentativas', '')}"
    if registro.get("job_id") is None and registro.get("item") is None:
        return random.Random()
    return random.Random(int(hashlib.sha256(base.encode()).hexdigest()[:16], 16))


def decidir(ponto: str, regra: str, opcoes: list[str], rng: random.Random | None = None, caro: bool = False,
            modelo: str | None = None, **registro: Any) -> tuple[str, int | None]:
    """A escolha do ponto e o id da decisão gravada. Nunca derruba quem chama: no erro, a regra. O ponto `caro` (errar
    custa um item parado ou um job inteiro, como parar e dividir) nunca explora: a regra decide e o aprendiz só grava o
    que escolheria, até o juiz ter o replay para ele. `modelo`: o ponto que já tem uma sombra própria (a triagem e o
    classificador dela) grava a dele em escolha_modelo, e a do aprendiz vai para contexto.aprendiz."""
    from . import decisoes

    escolha, politica, prob, sugestao = regra, "regra", 1.0, None
    try:
        opcoes = [str(o) for o in opcoes]
        if regra in opcoes and len(opcoes) > 1:
            esc = _escopo({"projeto": registro.get("projeto"), "repo": registro.get("repo")})
            post = posterior(contagens(historico(ponto)), opcoes, esc)
            degrau = "sombra" if caro else _degrau(ponto)
            escolha, politica, prob, sugestao = escolher(regra, opcoes, post, degrau, rng or _rng(ponto, registro))
    except Exception as e:
        db.log("aprendiz", f"{ponto}: a regra decide ({e})", "warn")
    if modelo is not None:
        registro["contexto"] = {**(registro.get("contexto") or {}), "aprendiz": sugestao}
    did = decisoes.registrar(ponto, escolha, regra=regra, modelo=sugestao if modelo is None else modelo, opcoes=opcoes,
                             politica=politica, propensao=prob, **registro)
    return escolha, did


def sugerir(ponto: str, opcoes: list[str], projeto: int | None = None, repo: str | None = None) -> str | None:
    """O que o aprendiz escolheria, para o ponto que grava a sombra sem modelo próprio. None sem histórico."""
    try:
        hist = historico(ponto)
        if not hist or len(opcoes) < 2:
            return None
        post = posterior(contagens(hist), [str(o) for o in opcoes], _escopo({"projeto": projeto, "repo": repo}))
        return thompson(post, random.Random(), 1)[0]
    except Exception:
        return None


# ------------------------------------------------------------------ o núcleo

def estado(pontos: list[str] | None = None) -> dict[str, dict]:
    if pontos is None:
        pontos = [r["ponto"] for r in db.q("SELECT DISTINCT ponto FROM decisoes WHERE criada > now() - make_interval(days => %s)", DIAS)]
    out = {}
    for p in sorted(pontos):
        hist = historico(p)
        cont = contagens(hist)
        opcoes = sorted({o for d in hist for o in (d.get("opcoes") or [])} | set(cont.get("*", {})))
        out[p] = {"fechadas": len(hist), "media_frota": media(posterior(cont, opcoes, None)) if opcoes else {},
                  **avaliar(hist)}
    return out


def decidir_degrau(e: dict, degrau: str) -> tuple[str, str] | None:
    """O próximo degrau do ponto e o motivo, ou None. Pura."""
    a, r, ess = e.get("aprendiz"), e.get("regra"), e.get("amostra_efetiva") or 0
    pior = a is not None and r is not None and ess >= AMOSTRA_EFETIVA_MIN and a <= r - MARGEM
    if degrau == "sombra":
        # Sem a trava, o ponto que voltou sozinho subia de novo no tick seguinte (as fechadas já passam de MIN_FECHADAS)
        # e voltava no outro: no sintético da triagem (sintetico_snips.py), 26 idas e vindas em 600 tarefas no
        # operador. Ele fica na sombra enquanto a avaliação disser que é pior; sai quando a janela (DIAS) renova.
        if e["fechadas"] >= MIN_FECHADAS and not pior:
            return "guarda", f"{e['fechadas']} decisões fechadas: o aprendiz passa a explorar em {EXPLORA:.0%} delas"
        return None
    if a is None or r is None or ess < AMOSTRA_EFETIVA_MIN:
        return None
    ep = e.get("erro_padrao")
    if degrau == "guarda" and ep is not None and a - Z_SOBE * ep > r:
        return "aplicado", (f"vale {a} ± {ep} contra {r} da regra (amostra efetiva {ess}; o limite de baixo passa a "
                            "regra): o aprendiz decide")
    if degrau in ("guarda", "aplicado") and pior:
        return "sombra", f"voltou sozinho: vale {a} contra {r} da regra (amostra efetiva {ess})"
    return None


def tick(atual: dict[str, dict], mudar: Callable, modo: str, est: dict[str, dict] | None = None) -> int:
    """Uma volta: cada ponto no degrau que a avaliação pede. No modo sombra, só diz o que faria."""
    try:
        est = estado() if est is None else est
    except Exception as e:
        db.log("nucleo", f"aprendiz: {e}", "warn")
        return 0
    mudou = 0
    for ponto, e in est.items():
        alvo = f"aprendiz:{ponto}"
        r = atual.get(alvo) or {}
        degrau = r.get("degrau", "sombra")
        if degrau == "recusado":
            continue
        prox = decidir_degrau(e, degrau)
        if not prox or (prox[0] == "aplicado" and ponto in SO_GUARDA):
            continue
        ev = {k: e.get(k) for k in ("fechadas", "aprendiz", "regra", "amostra_efetiva", "media_frota")}
        if modo == "auto" or prox[0] == "sombra":
            mudar(alvo, prox[0], prox[1], ev)
            mudou += 1
        elif r.get("motivo") != f"subiria para {prox[0]}: {prox[1]}":
            mudar(alvo, degrau, f"subiria para {prox[0]}: {prox[1]}", ev)
    if mudou:
        from . import nucleo_mcp

        nucleo_mcp._cache.clear()
    return mudou
