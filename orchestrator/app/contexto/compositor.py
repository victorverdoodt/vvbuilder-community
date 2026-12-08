"""O compositor do contexto: monta o prompt do passo com os blocos que o orçamento escolheu, e, em sombra, grava em
decisoes (ponto "contexto", D13) o que escolheria e o que isso teria poupado ou feito faltar.

montar() é a peça que a fase 3 liga (guarda): com todo bloco inteiro, devolve o prompt de hoje byte a byte; um bloco em
¼ ou ½ fica com as primeiras linhas e a nota de quantas saíram; um bloco em 0 sai inteiro. A ordem é a do prompt (já é a
canônica: o que muda menos primeiro, o job por último); fora_de_ordem conta os blocos mais estáveis que vêm depois de um
menos estável, o que quebra o prefixo do cache.

Na fase 1, sombra() roda no registro de cada execução (observability.record_run), com o prompt que a execução recebeu e
as utilidades do registro de antes dela. Como o uso de cada bloco já está medido, a decisão fecha na hora:

    poupado     tokens (no preço do orçamento) que a escolha tiraria
    faltas      arquivos que o agente usou e que só um bloco cortado citava (cada um custa replay.BUSCA_TOKENS)
    recompensa  (saldo de hoje − saldo da sombra) / saldo de hoje, com saldo = custo + faltas × busca: > 0, a sombra ganha
"""

from __future__ import annotations

from typing import Any

from .. import db, decisoes
from . import blocos, orcamento, replay

PASSOS = ("plan", "code", "fix", "critique")


def fora_de_ordem(itens: list[dict]) -> int:
    pior, n = 0, 0
    for it in itens:
        e = blocos.ESTABILIDADE.index(it["estabilidade"])
        if e < pior:
            n += 1
        pior = max(pior, e)
    return n


def montar(prompt: str, escolha: dict[str, float]) -> str:
    """O prompt com cada bloco na fração escolhida (sem a chave, inteiro)."""
    partes = []
    for b in blocos.segmentar(prompt):
        texto = prompt[b["inicio"]:b["fim"]]
        f = escolha.get(b["nome"], 1.0)
        if f >= 1.0:
            partes.append(texto)
        elif f > 0.0:
            linhas = texto.splitlines(keepends=True)
            manter = max(1, int(len(linhas) * f))
            nota = f"(bloco {b['nome']} cortado pelo orçamento de contexto: {len(linhas) - manter} de {len(linhas)} linhas ficaram de fora)\n"
            mantido = "".join(linhas[:manter])
            partes.append(mantido + ("" if mantido.endswith("\n") else "\n") + nota + "\n")
    return "".join(partes)


def avaliar(medida: dict, passo: str, nivel: str | None, rodada: int, stats: dict | None) -> dict[str, Any]:
    """A escolha do orçamento sobre a medida da execução e a nota dela contra o que o agente usou."""
    itens = medida.get("itens") or []
    r = orcamento.escolher(itens, passo, nivel, rodada, stats)
    poupado, faltas = 0.0, 0.0
    for it in itens:
        f = r["escolha"].get(it["nome"], 1.0)
        poupado += orcamento.preco(it) * (1 - f)
        if f < 1.0 and it.get("usados"):
            faltas += it["usados"] * (1 - f)
    saldo_hoje = r["custo_hoje"]
    saldo_sombra = r["custo"] + faltas * replay.BUSCA_TOKENS
    return {**r, "poupado": round(poupado), "faltas": round(faltas, 2), "fora_de_ordem": fora_de_ordem(itens),
            "recompensa": round((saldo_hoje - saldo_sombra) / saldo_hoje, 4) if saldo_hoje else None}


def rotulo(escolha: dict[str, float]) -> str:
    """A escolha como texto curto e estável: só os blocos que não ficam inteiros ("tudo" quando nenhum)."""
    cortes = [f"{n}:{int(f * 100)}" for n, f in sorted(escolha.items()) if f < 1.0]
    return ",".join(cortes) or "tudo"


def _job(task: dict) -> tuple[str | None, int, str | None, int | None]:
    """O nível do passo (a rota do roteador, nos jobs auto), a rodada do Fixer, o repo e o projeto."""
    job = db.one("""SELECT result->'rotas'->%s->>'nivel' AS nivel, repo, CASE WHEN ticket->>'projeto' ~ '^[0-9]+$'
                           THEN (ticket->>'projeto')::int END AS projeto FROM jobs WHERE id = %s""", task["key"], task["job_id"]) or {}
    head, _, n = str(task["key"]).partition("-")
    return job.get("nivel"), int(n) if head == "fix" and n.isdigit() else 1, job.get("repo"), job.get("projeto")


def sombra(task: dict, run: dict, medida: dict) -> int | None:
    """Grava e fecha a decisão D13 desta execução. Nunca muda o prompt nem derruba o registro."""
    passo = blocos_passo(task.get("key"))
    if passo not in PASSOS or not medida.get("itens"):
        return None
    nivel, rodada, repo, projeto = _job(task)
    a = avaliar(medida, passo, nivel, rodada, orcamento.utilidades())
    contexto = {"passo": passo, "nivel": nivel or "media", "rodada": rodada, "agente": run.get("agent"),
                "tokens_prompt": medida.get("tokens"), "contexto_sessao": run.get("contexto"),
                "blocos": {it["nome"]: it["tokens"] for it in medida["itens"]}, "orcamento": a["orcamento"]}
    escolha = rotulo(a["escolha"])
    did = decisoes.registrar("contexto", "tudo", contexto=contexto, opcoes=["tudo", escolha] if escolha != "tudo" else ["tudo"],
                             regra="tudo", modelo=escolha, job_id=task["job_id"], task_key=task["key"], repo=repo, projeto=projeto)
    if did is not None:
        decisoes.fechar(did, {k: a[k] for k in ("custo_hoje", "custo", "custo_obrigatorio", "poupado", "faltas", "fora_de_ordem", "escolha")},
                        a["recompensa"])
    return did


def blocos_passo(key: str | None) -> str:
    from .api import passo

    return passo(key)
