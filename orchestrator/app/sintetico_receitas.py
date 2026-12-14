"""O catálogo de receitas da esteira (D11) no benchmark sintético: cada receita é uma forma válida da esteira montada só
com passos e esteiras novas que já existem, e a tabela receita × tipo de tarefa diz qual forma serve a qual demanda.

O catálogo é fechado: o cérebro escolhe uma receita, não inventa grafo. Uma receita só entra como candidata a padrão se não perde da
de hoje em nenhum tipo (poda por não regressão, a regra do Self-Harness) e ganha em algum; a melhor por tipo é o mapa
que D11 aplicaria se soubesse o tipo, e a de menor arrependimento máximo entre as misturas é a que serve para tudo.

    cd orchestrator && python3 -m app.sintetico_receitas                       todas as receitas, política sombra
    cd orchestrator && python3 -m app.sintetico_receitas --politica regra --mistura dw3
    cd orchestrator && python3 -m app.sintetico_receitas --json

Receita nova: uma entrada em CATALOGO. O que ela muda no destino está em sintetico.simular_tarefa.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from typing import Any

from . import sintetico as sn
from .sintetico_tipos import MISTURAS, TIPOS

EPSILON = 0.05  # a perda por tipo que ainda conta como empate (em valor por tarefa)

CATALOGO: dict[str, sn.Receita] = {r.nome: r for r in (
    sn.HOJE,
    replace(sn.HOJE, nome="sem_plano", plan=False),
    replace(sn.HOJE, nome="mapa_fluxo", mapa_fluxo=True),
    replace(sn.HOJE, nome="evidencia_antes", evidencia_antes=True),
    replace(sn.HOJE, nome="revisor_junto", revisor_junto=True),
    replace(sn.HOJE, nome="compactar", compactar=True, compactar_limite=0),  # o de 06/11 a 10/11: sessão nova toda rodada
    sn.HOJE_PRODUCAO,
    # O limite do compactar (compactar.LIMITE): a sessão do Fixer começa nova só depois de passar dele.
    replace(sn.HOJE, nome="compactar_60k", compactar=True, compactar_limite=60_000),
    replace(sn.HOJE, nome="compactar_150k", compactar=True, compactar_limite=150_000),
    replace(sn.HOJE, nome="compactar_300k", compactar=True, compactar_limite=300_000),
    replace(sn.HOJE, nome="bloqueante_verificado", verificar_bloqueantes=True),
    replace(sn.HOJE, nome="fixes_curtos", max_fixes=4),
    replace(sn.HOJE, nome="dividir_cedo", rodadas_dividir=2),
    replace(sn.HOJE, nome="nucleos_4", c_hoje=4),
    replace(sn.HOJE, nome="auditor_da_prova", auditar=True),
    replace(sn.HOJE, nome="criterio_no_plano", criterio_plano=True),
    replace(sn.HOJE, nome="escalar_modelo", escalar=True),
    replace(sn.HOJE, nome="descobrir", descobrir=True),
    replace(sn.HOJE, nome="fatos_projeto", fatos=True),
    replace(sn.HOJE, nome="fix_exige_diff", fix_diff=True),
    replace(sn.HOJE, nome="gate_uma_passada", uma_passada=True),
    replace(sn.HOJE, nome="explorador", explorador=True),
    replace(sn.HOJE, nome="memoria_itens", memoria=True),
    replace(sn.HOJE, nome="nota_viva", nota_viva=True),
    replace(sn.HOJE, nome="gate_no_turno", gate_turno=True),
    replace(sn.HOJE, nome="plano_no_coder", plano_junto=True),
    replace(sn.HOJE, nome="fixer_com_conselheiro", conselheiro=True),
    replace(sn.HOJE, nome="medir_e_evidencia", mapa_fluxo=True, evidencia_antes=True, compactar=True),
    replace(sn.HOJE, nome="tudo", mapa_fluxo=True, evidencia_antes=True, revisor_junto=True, compactar=True,
            verificar_bloqueantes=True, c_hoje=4),
)}


def rodar(mistura: str = "uniforme", politica: str = "sombra", n: int = 200, sementes: int = 3,
          catalogo: dict[str, sn.Receita] | None = None) -> dict[str, Any]:
    """Cada receita nas mesmas tarefas e sementes, com a mesma política: a tabela receita × tipo e a poda."""
    catalogo = catalogo or CATALOGO
    pol = sn.POLITICAS[politica]
    lotes = [sn.tarefas(mistura, n, s) for s in range(sementes)]
    por_receita: dict[str, dict] = {}
    for nome, rec in catalogo.items():
        rs = [sn.simular_tarefa(t, rec, pol, s) for s, lote in enumerate(lotes) for t in lote]
        por_receita[nome] = sn.agregar(rs)
    hoje = por_receita.get("hoje") or {"por_tipo": {}, "acerto_por_tipo": {}}
    for nome, a in por_receita.items():
        # A poda do Self-Harness: não perde valor nem qualidade (acerto) em nenhum tipo, e ganha valor em algum. Sem a
        # qualidade, desistir cedo ganharia: a moeda não cobra o item que volta para uma pessoa.
        perde = sorted({z for z, v in hoje["por_tipo"].items() if a["por_tipo"].get(z, v) < v - EPSILON}
                       | {z for z, v in hoje["acerto_por_tipo"].items() if a["acerto_por_tipo"].get(z, v) < v - EPSILON})
        ganha = [z for z, v in hoje["por_tipo"].items() if a["por_tipo"].get(z, v) > v + EPSILON]
        a["perde_em"], a["ganha_em"] = perde, ganha
        a["candidata"] = nome != "hoje" and not perde and bool(ganha)
    tipos = sorted({z for a in por_receita.values() for z in a["por_tipo"]}, key=lambda z: int(z[1:]))
    # A melhor por tipo (o mapa de D11) só entre as receitas que não perdem qualidade naquele tipo.
    melhor_por_tipo = {z: max((r for r, a in por_receita.items()
                               if a["acerto_por_tipo"].get(z, 0) >= hoje["acerto_por_tipo"].get(z, 0) - EPSILON),
                              key=lambda r: por_receita[r]["por_tipo"].get(z, -1e9)) for z in tipos}
    candidatas = [r for r, a in por_receita.items() if a["candidata"]] or ["hoje"]
    uma = max(candidatas, key=lambda r: por_receita[r]["valor"])
    total = sum(hoje.get("n_por_tipo", por_receita[uma]["n_por_tipo"]).values()) or 1
    pesos = {z: por_receita[uma]["n_por_tipo"].get(z, 0) / total for z in tipos}
    return {"mistura": mistura, "politica": politica, "tarefas": n, "sementes": sementes, "receitas": por_receita,
            "melhor_por_tipo": melhor_por_tipo, "uma_para_tudo": uma,
            "ganho_d11": round(sum(pesos[z] * por_receita[melhor_por_tipo[z]]["por_tipo"][z] for z in tipos)
                               - por_receita[uma]["valor"], 4)}


def arrependimento(resultados: list[dict[str, Any]]) -> dict[str, Any]:
    """Entre misturas: para cada receita, o quanto ela perde da melhor receita de cada mistura; a de menor máximo é a
    robusta. A mistura em que a robusta mais perde é a adversária."""
    receitas = sorted({r for res in resultados for r in res["receitas"]})
    tabela = {}
    for r in receitas:
        perdas = {}
        for res in resultados:
            melhor = max(a["valor"] for a in res["receitas"].values())
            perdas[res["mistura"]] = round(melhor - res["receitas"][r]["valor"], 4)
        tabela[r] = {"por_mistura": perdas, "maximo": max(perdas.values())}
    robusta = min(tabela, key=lambda r: tabela[r]["maximo"])
    adversaria = max(tabela[robusta]["por_mistura"], key=tabela[robusta]["por_mistura"].get)
    return {"receitas": tabela, "robusta": robusta, "adversaria": adversaria}


def tabela(r: dict[str, Any]) -> str:
    tipos = sorted({z for a in r["receitas"].values() for z in a["por_tipo"]}, key=lambda z: int(z[1:]))
    linhas = [f"\n{r['mistura']} com a política {r['politica']} ({r['tarefas']} tarefas × {r['sementes']} sementes); "
              f"✓ não perde de hoje em nenhum tipo e ganha em algum",
              f"  {'receita':<22} {'valor':>7} {'acertou':>8} {'US$':>6} {'horas':>6}  " + " ".join(f"{z:>6}" for z in tipos) + "  poda"]
    for nome, a in r["receitas"].items():
        marca = "✓" if a["candidata"] else ("—" if nome == "hoje" else "✗ " + ",".join(a["perde_em"]))
        linhas.append(f"  {nome:<22} {a['valor']:>7.3f} {a['acertou']:>8.2f} {a['usd']:>6.2f} {a['horas']:>6.2f}  "
                      + " ".join(f"{a['por_tipo'].get(z, 0):>6.2f}" for z in tipos) + f"  {marca}")
    linhas.append("  melhor por tipo (D11): " + ", ".join(f"{z}→{r['melhor_por_tipo'][z]}" for z in tipos))
    linhas.append(f"  uma para tudo: {r['uma_para_tudo']}; ganho de escolher por tipo: {r['ganho_d11']:+.3f} por tarefa")
    return "\n".join(linhas)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="o catálogo de receitas da esteira no benchmark sintético")
    ap.add_argument("--mistura", choices=sorted(MISTURAS), help="só uma mistura (padrão: todas, com o arrependimento)")
    ap.add_argument("--politica", choices=sorted(sn.POLITICAS), default="sombra")
    ap.add_argument("--tarefas", type=int, default=200)
    ap.add_argument("--sementes", type=int, default=3)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    rs = [rodar(m, a.politica, a.tarefas, a.sementes) for m in ([a.mistura] if a.mistura else sorted(MISTURAS))]
    arr = arrependimento(rs) if len(rs) > 1 else None
    if a.json:
        print(json.dumps({"misturas": rs, "arrependimento": arr}, ensure_ascii=False, indent=1))
        return 0
    print("\n".join(tabela(r) for r in rs))
    if arr:
        print(f"\nreceita robusta (menor arrependimento máximo entre as misturas): {arr['robusta']}, "
              f"{arr['receitas'][arr['robusta']]['maximo']:.3f}; mistura adversária: {arr['adversaria']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
