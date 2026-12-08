"""O replay de contexto (nível 2 do benchmark barato, US$ 0): cada execução gravada vira um caso com o que o passo recebeu
e o que ele usou, e uma política de contexto é pontuada pelo que teria servido.

Caso: o passo, os blocos servidos (nome, estabilidade, tokens, citados, usados), os arquivos que o agente foi buscar sem
nenhum bloco citar (fora) e os tokens reais da execução. Só números e nomes de bloco: nada do prompt nem dos eventos sai
daqui, para o arquivo de casos poder ir para o repositório.

A nota de um bloco que cita arquivos:

    servido e usado      acerto (o agente abriu ao menos um arquivo que o bloco cita)
    servido e não usado  desperdício: os tokens do bloco
    não servido e usado  falta: o agente teria de ir buscar; custa BUSCA_TOKENS por arquivo usado (a leitura e o turno)

O bloco que não cita arquivo (as regras, a issue, o diff) não tem medida de uso aqui e conta só o custo dele. A política
"hoje" serve tudo o que a esteira serviu; "oraculo" serve só o que foi usado (o teto do que um compositor pouparia sem
falta); "sem_<bloco>" tira um bloco para ver quanto ele vale por passo; "orcamento" é a escolha do D13 com os priores
(um bloco em ½ conta metade dos tokens e, se foi usado, metade de uma falta por arquivo).

    cd orchestrator && python3 -m app.contexto.replay --dias 30 [--repo dono/nome] [--exportar casos.json]
    cd orchestrator && python3 -m app.contexto.replay --casos casos.json [--politica sem_mapa]
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Callable, Iterable

from . import api

VERSAO = 1
# O que custa ir buscar um arquivo que o bloco teria dado: a leitura (um arquivo médio de 120 linhas, ~1.500 tokens) e o
# turno a mais, que relê o contexto. Prior da fase 0, a trocar pela leitura média medida (sintetico_tokens.calibrar).
BUSCA_TOKENS = 2500

Politica = Callable[[dict], "set[str] | dict[str, float]"]


def caso(r: dict) -> dict[str, Any]:
    m = api.medida(r)
    return {"id": r.get("id"), "job": r.get("job_id"), "passo": api.passo(r.get("step")), "agent": r.get("agent"), "turnos": r.get("turns"),
            "tokens_reais": {"entrada": r.get("input_tokens"), "cache_lido": r.get("cache_read_tokens"), "saida": r.get("output_tokens")},
            "usd": r.get("cost_usd"), "fora": m.get("fora") or 0, "lidos": m.get("lidos") or 0,
            "blocos": [{k: b.get(k) for k in ("nome", "estabilidade", "classe", "tokens", "citados", "usados")} for b in m["itens"]]}


def casos(execucoes: Iterable[dict]) -> dict[str, Any]:
    return {"versao": VERSAO, "casos": [caso(r) for r in execucoes]}


def hoje(c: dict) -> set[str]:
    return {b["nome"] for b in c["blocos"]}


def oraculo(c: dict) -> set[str]:
    return {b["nome"] for b in c["blocos"] if not b.get("citados") or b.get("usados")}


def sem(nome: str) -> Politica:
    return lambda c: hoje(c) - {nome}


def orcamento_d13(c: dict) -> dict[str, float]:
    """A escolha do orçamento de contexto (D13, contexto/orcamento.py) só com os priores e o nível médio: o que a sombra
    faria sem registro. O tamanho de cada bloco é o do caso; a classe de cache, a gravada."""
    from . import orcamento

    return orcamento.escolher(c["blocos"], c["passo"], c.get("nivel"), c.get("rodada") or 1)["escolha"]


def politica(nome: str) -> Politica:
    if nome == "hoje":
        return hoje
    if nome == "orcamento":
        return orcamento_d13
    if nome == "oraculo":
        return oraculo
    if nome.startswith("sem_"):
        return sem(nome[4:])
    raise ValueError(f"política desconhecida: {nome} (hoje, oraculo, orcamento ou sem_<bloco>)")


def pontuar(lista: list[dict], pol: Politica, busca: int = BUSCA_TOKENS) -> dict[str, Any]:
    """Por passo e no total: tokens servidos, desperdiçados (servido sem uso), faltas (não servido e usado) e o saldo em
    tokens (servidos + faltas × busca), que a política quer menor."""
    por: dict[str, dict[str, float]] = {}
    for c in lista:
        servir = pol(c)
        fracao = servir if isinstance(servir, dict) else {n: 1.0 for n in servir}
        p = por.setdefault(c["passo"], {"casos": 0, "servidos": 0, "desperdicio": 0, "faltas": 0, "acertos": 0, "sem_medida": 0})
        p["casos"] += 1
        for b in c["blocos"]:
            tok, f = b.get("tokens") or 0, fracao.get(b["nome"], 0.0)
            p["servidos"] += tok * f
            if not b.get("citados"):
                p["sem_medida"] += tok * f
            elif b.get("usados"):
                p["acertos"] += 1 if f > 0 else 0
                p["faltas"] += b["usados"] * (1 - f)
            else:
                p["desperdicio"] += tok * f
    for p in por.values():
        p["saldo"] = p["servidos"] + p["faltas"] * busca
    total = {k: sum(p[k] for p in por.values()) for k in ("casos", "servidos", "desperdicio", "faltas", "acertos", "sem_medida", "saldo")}
    return {"total": total, "por_passo": dict(sorted(por.items()))}


def comparar(lista: list[dict], nomes: list[str]) -> dict[str, Any]:
    """Cada política contra a de hoje, nos mesmos casos: o saldo e a diferença relativa por passo."""
    base = pontuar(lista, hoje)
    out = {"hoje": base}
    for n in nomes:
        if n == "hoje":
            continue
        r = pontuar(lista, politica(n))
        r["delta_saldo"] = {p: round(v["saldo"] / base["por_passo"][p]["saldo"] - 1, 3) if base["por_passo"][p]["saldo"] else None
                            for p, v in r["por_passo"].items()}
        out[n] = r
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--casos", help="arquivo de casos exportado (sem banco)")
    ap.add_argument("--dias", type=int, default=30)
    ap.add_argument("--repo")
    ap.add_argument("--exportar", help="grava os casos neste arquivo")
    ap.add_argument("--politica", action="append", default=[], help="hoje, oraculo, orcamento ou sem_<bloco>; pode repetir")
    a = ap.parse_args(argv)
    if a.casos:
        with open(a.casos, encoding="utf-8") as f:
            dados = json.load(f)
    else:
        from .. import db

        db.pool.open(wait=True, timeout=60)
        dados = casos(api.execucoes(a.dias, a.repo))
    if a.exportar:
        with open(a.exportar, "w", encoding="utf-8") as f:
            json.dump(dados, f, ensure_ascii=False, indent=1)
    blocos = sorted({b["nome"] for c in dados["casos"] for b in c["blocos"] if b.get("citados")})
    nomes = a.politica or ["oraculo", "orcamento", *(f"sem_{b}" for b in blocos)]
    print(json.dumps(comparar(dados["casos"], nomes), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
