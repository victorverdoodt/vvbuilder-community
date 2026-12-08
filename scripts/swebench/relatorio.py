#!/usr/bin/env python3
"""O relatório da prova no SWE-bench: por braço (modelo × com ou sem a esteira), a taxa de resolução, os tokens, o
tempo e o custo por resolução; por modelo, a comparação pareada da esteira contra o puro instância a instância (onde a
esteira ganhou, onde perdeu, e o teste exato de McNemar); e as notas públicas só como referência, com as ressalvas.
Lê GET /api/benchmarks/{id}/export e grava o export inteiro (JSONL, uma linha por instância e braço) ao lado.

    python3 scripts/swebench/relatorio.py --rodada 12 [13 ...] [--saida relatorio.md]

Mais de uma rodada junta os exports: o pareamento é por modelo e instância, então a esteira de uma rodada e o braço puro
de outra (o mesmo conjunto) se comparam como se fossem uma.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from math import comb
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import comum  # noqa: E402
import desperdicios  # noqa: E402

# Referências públicas (SWE-bench Verified inteiro, 500 instâncias, outro andaime): só para situar, nunca para comparar.
REFERENCIAS = {
    "nemotron": "Nemotron 3 Ultra: 69,0% na Vals (mini-SWE-agent, bash-only, 500 instâncias); a NVIDIA diz 65 a 70,4% "
                "em cinco andaimes (OpenCode entre eles) e 70,7 no model card",
    "minimax": "MiniMax M3.1 Flash: sem nota pública no SWE-bench Verified até 08/11/2026 (o M3, outro modelo, tem 75% na Vals)",
}


def mcnemar(b: int, c: int) -> float:
    """p bilateral exato do teste de McNemar (binomial com p = 1/2 nas instâncias em que os braços discordam)."""
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    return min(1.0, 2 * sum(comb(n, i) for i in range(k + 1)) / 2 ** n)


def braco(linha: dict) -> tuple[str, bool]:
    return linha["tags"]["modelo"] or linha["tags"]["agente"], linha["tags"]["esteira"]


def fmt(v, casas: int = 0, pct: bool = False) -> str:
    if v is None:
        return "—"
    return f"{v * 100:.1f}%" if pct else f"{v:,.{casas}f}".replace(",", ".")


def resumo(linhas: list[dict]) -> dict:
    validas = [x for x in linhas if x["resolvido"] is not None]
    res = [x for x in validas if x["resultado"] == "acertou"]
    tokens = sum(sum((x["uso"].get(k) or 0) for k in ("tokens_in", "tokens_out", "cache_read", "cache_creation")) for x in validas)
    tempo = sorted(x["uso"].get("wall_s") or x["uso"].get("agent_s") or 0 for x in validas)
    custo = sum(x["uso"].get("cost_usd") or 0 for x in validas)
    return {"n": len(validas), "resolvidas": len(res), "taxa": len(res) / len(validas) if validas else None,
            "corrigiu": sum(1 for x in validas if x["resolvido"]), "tokens_por_res": tokens / len(res) if res else None,
            "tempo_p50": tempo[len(tempo) // 2] if tempo else None, "custo_por_res": custo / len(res) if res else None,
            "barradas": sum(1 for x in validas if x["resultado"] == "barrada"), "erradas": sum(1 for x in validas if x["resultado"] == "entrega_errada")}


def por_passo(linhas: list[dict]) -> list[dict]:
    """Onde o braço gastou: os tokens (entrada, saída e leitura de cache) e os turnos de cada passo (plan, code, gates,
    critique, fix...), somados nas instâncias; o "-N" das repetições do passo some no nome."""
    soma: dict[str, dict] = {}
    for x in linhas:
        for p in x.get("passos") or []:
            nome = str(p.get("step") or "?").split("-")[0]
            s = soma.setdefault(nome, {"passo": nome, "execucoes": 0, "turnos": 0, "tokens": 0})
            s["execucoes"] += 1
            s["turnos"] += p.get("turns") or 0
            s["tokens"] += sum(p.get(k) or 0 for k in ("input_tokens", "output_tokens", "cache_read_tokens"))
    total = sum(s["tokens"] for s in soma.values()) or 1
    return [{**s, "parte": s["tokens"] / total} for s in sorted(soma.values(), key=lambda s: -s["tokens"])]


def relatorio(rodada: int | str, linhas: list[dict]) -> str:
    grupos: dict[tuple[str, bool], list[dict]] = defaultdict(list)
    for x in linhas:
        grupos[braco(x)].append(x)
    out = [f"# SWE-bench Verified Mini, rodada #{rodada}", "",
           "Resolvida = o harness oficial passou FAIL_TO_PASS e PASS_TO_PASS. Na esteira, só conta o que ela entregou: o patch "
           "que ela barrou e estava certo aparece em \"barradas\".", "",
           "| Braço | Resolvidas | Taxa | Corrigiu (entregue ou não) | Barradas certas | Entregas erradas | Tokens/resolução | Tempo p50 (s) | Custo/resolução |",
           "|---|---|---|---|---|---|---|---|---|"]
    for (modelo, esteira), g in sorted(grupos.items()):
        s = resumo(g)
        out.append(f"| {modelo} {'pela esteira' if esteira else 'puro (OpenCode)'} | {s['resolvidas']}/{s['n']} | {fmt(s['taxa'], pct=True)} | "
                   f"{s['corrigiu']} | {s['barradas']} | {s['erradas']} | {fmt(s['tokens_por_res'])} | {fmt(s['tempo_p50'])} | "
                   f"{'US$ ' + fmt(s['custo_por_res'], 4) if s['custo_por_res'] is not None else '—'} |")
    for modelo in sorted({m for m, _ in grupos}):
        e = {x["instancia"]: x for x in grupos.get((modelo, True), []) if x["resolvido"] is not None}
        p = {x["instancia"]: x for x in grupos.get((modelo, False), []) if x["resolvido"] is not None}
        ambos = sorted(set(e) & set(p))
        if not ambos:
            continue
        ganhou = [i for i in ambos if e[i]["resultado"] == "acertou" and p[i]["resultado"] != "acertou"]
        perdeu = [i for i in ambos if e[i]["resultado"] != "acertou" and p[i]["resultado"] == "acertou"]
        out += ["", f"## {modelo}: esteira × puro, pareado em {len(ambos)} instância(s)", "",
                f"A esteira resolveu {len(ganhou)} que o puro não resolveu e perdeu {len(perdeu)} que o puro resolveu "
                f"(McNemar exato, p = {mcnemar(len(ganhou), len(perdeu)):.3f}).", ""]
        if ganhou:
            out.append("Ganhou: " + ", ".join(f"{i} ({e[i]['tags']['dificuldade'] or '?'})" for i in ganhou))
        if perdeu:
            out.append("Perdeu: " + ", ".join(f"{i} ({e[i]['resultado']}, parou em {e[i]['onde_parou']})" for i in perdeu))
    for (modelo, esteira), g in sorted(grupos.items()):
        passos = por_passo(g)
        if not passos:
            continue
        out += ["", f"## Onde o gasto foi: {modelo} {'pela esteira' if esteira else 'puro'}", "",
                "| Passo | Execuções | Turnos | Tokens | Parte |", "|---|---|---|---|---|"]
        out += [f"| {s['passo']} | {s['execucoes']} | {s['turnos']} | {fmt(s['tokens'])} | {fmt(s['parte'], pct=True)} |" for s in passos]
    for (modelo, esteira), g in sorted(grupos.items()):
        maiores = desperdicios.top(g)
        if not maiores:
            continue
        out += ["", f"## Os {len(maiores)} maiores desperdícios: {modelo} {'pela esteira' if esteira else 'puro'}", "",
                "| Tipo | O quê | Tokens (estimados) | Vezes | Instâncias | Ação sugerida |", "|---|---|---|---|---|---|"]
        for d in maiores:
            out.append(f"| {d['tipo']} | {d['detalhe'][:120].replace('|', '/')} | {fmt(d['tokens'])} | {d['vezes']} | {len(d['instancias'])} | {d['acao']} |")
    out += ["", "## Referências públicas (outro conjunto e outro andaime: só para situar)", ""]
    out += [f"- {v}" for v in REFERENCIAS.values()]
    out += ["", "Os jobs do benchmark param no teto de rodadas (teto.AUTOMATICOS): ninguém escreve a nota que daria mais rodadas."]
    return "\n".join(out) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--rodada", type=int, nargs="+", required=True)
    ap.add_argument("--saida", help="o relatório em Markdown (padrão: na tela)")
    a = ap.parse_args()
    linhas: list[dict] = []
    for r in a.rodada:
        linhas += comum.api("GET", f"/api/benchmarks/{r}/export", timeout=600)
    nome = "+".join(str(r) for r in a.rodada)
    destino = comum.CACHE / f"export-rodada-{nome}.jsonl"
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in linhas))
    texto = relatorio(nome, linhas)
    if a.saida:
        Path(a.saida).write_text(texto)
    print(texto if not a.saida else f"relatório em {a.saida}; export inteiro em {destino}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
