"""O replay das decisões: as políticas da esteira contra casos reais, em segundos, sem LLM e sem gasto.

É o primeiro degrau do funil de avaliação do plano da esteira que decide sozinha: antes de um modelo ou uma regra nova
sair da sombra, ele passa por aqui. Cada caso (replay/casos-*.json) é uma decisão que a esteira tomou num job real, com
o que ela sabia na hora, o que fez, o que custou e o que era o certo (dito pelo gerente, pelo coordenador ou pelo
Victor). Cada política escolhe de novo, com a mesma entrada, e ganha:

    certa       0                 escolheu uma das ações certas
    parcial     metade do custo   evitou o desperdício, mas não do jeito certo
    errada      o custo inteiro   repetiu o que custou caro

O custo é o valor único do plano: US$/2,50 + horas/4, mais 3 quando a ação levou a uma entrega errada. As políticas:

    regra   o que a esteira faz hoje (na triagem, triagem.regra_de_hoje; nos outros pontos, o que ela fez no caso)
    sombra  o que o modelo do ponto sugere (na triagem, triagem.classificar); o ponto sem sombra não pontua por ela

    cd orchestrator && python3 -m app.decisoes_replay           a tabela por ponto e o detalhe de cada caso
    cd orchestrator && python3 -m app.decisoes_replay --json    o mesmo em JSON
    cd orchestrator && python3 -m app.decisoes_replay --projeto dw3   só os casos de um projeto

Cada arquivo de casos é de um projeto (casos-dw3.json): a esteira aprende por projeto, e uma política nova tem de ganhar
nos casos do projeto em que vai agir. Os casos do ACME entram num arquivo próprio quando houver decisões medidas lá.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Callable

PASTA = Path(__file__).parent / "replay"
LAMBDA_USD = 1 / 2.5
LAMBDA_H = 1 / 4
LAMBDA_ERRADA = 3.0


def casos(pasta: Path = PASTA, projeto: str | None = None) -> list[dict]:
    out: list[dict] = []
    for arq in sorted(pasta.glob("casos-*.json")):
        d = json.loads(arq.read_text())
        out.extend({"projeto": d.get("projeto"), **c} for c in d["casos"])
    return [c for c in out if projeto is None or c.get("projeto") == projeto]


def custo(caso: dict) -> float:
    c = caso.get("custo") or {}
    return round((c.get("usd") or 0) * LAMBDA_USD + (c.get("minutos") or 0) / 60 * LAMBDA_H
                 + (LAMBDA_ERRADA if caso.get("errada") else 0), 4)


def _triagem(caso: dict) -> tuple[str, str]:
    from . import projetos, triagem

    e = caso["entrada"]
    t = triagem.classificar(e["gates"], e["historia"], projetos.POR_TEMPO, nota_nova=bool(e.get("nota_nova")))
    regra = triagem.regra_de_hoje(e["rodada"], e.get("max_fixes"))
    return regra, (t["sugestao"] if regra == "fix" else "parar")


def _recursos(caso: dict) -> tuple[str, str | None]:
    """A camada global (alocacao.py) no caso de recursos. "nucleos": os núcleos do passo pela curva, com a máquina e a
    fila do caso (a fórmula não decide o ccache: os núcleos certos sem ele são j<c>, parcial). "vagas": as tasks que
    esperavam entram juntas se a CPU e a memória livres comportam (a fórmula não tem teto de vagas, só de recursos)."""
    from . import alocacao

    e = caso.get("entrada")
    if not e:
        return caso.get("esteira"), None
    if e["tipo"] == "nucleos":
        c = alocacao.nucleos(e["serial_min"], e["paralelo_min"], 1.0, 1.0 if e.get("na_fila") else 0.0, e["livres"],
                             teto=e.get("teto"), c_eff=e.get("c_eff"))
        return caso.get("esteira"), (f"j{min(c, 4)}_ccache" if e.get("ccache") else f"j{min(c, 4)}")
    pedidos = [alocacao.Pedido(f"p{i}", "c", e["cpu"], mem=e["mem_gb"]) for i in range(e["tasks"])]
    entrou = alocacao.alocar([alocacao.Cliente("c")], pedidos, {"cpu": e["cpus"], "mem": e["mem_total_gb"]},
                             {"cpu": e["cpus_livres"], "mem": e["mem_livre_gb"]})
    return caso.get("esteira"), {1: "esperar_vaga", 2: "duas_vagas"}.get(len(entrou), f"{len(entrou)}_vagas")


# O ponto que tem sombra: a entrada do caso vira (regra, sombra). Os outros só têm o que a esteira fez.
POLITICAS: dict[str, Callable[[dict], tuple[str, str | None]]] = {"triagem": _triagem, "recursos": _recursos}


def nota(escolha: str | None, caso: dict) -> tuple[str, float]:
    if escolha in caso.get("certas") or []:
        return "certa", 0.0
    if escolha in caso.get("parciais") or []:
        return "parcial", round(-custo(caso) / 2, 4)
    return "errada", -custo(caso)


def rodar(lista: list[dict] | None = None) -> dict[str, Any]:
    detalhe, pontos = [], {}
    for caso in lista if lista is not None else casos():
        politica = POLITICAS.get(caso["ponto"])
        regra, sombra = politica(caso) if politica else (caso.get("esteira"), None)
        nr, vr = nota(regra, caso)
        ns, vs = nota(sombra, caso) if sombra is not None else (None, None)
        detalhe.append({"id": caso["id"], "ponto": caso["ponto"], "regra": regra, "nota_regra": nr, "sombra": sombra,
                        "nota_sombra": ns, "certas": caso.get("certas"), "custo": custo(caso)})
        p = pontos.setdefault(caso["ponto"], {"ponto": caso["ponto"], "casos": 0, "tem_sombra": politica is not None,
                                              "regra": {"certa": 0, "parcial": 0, "errada": 0, "valor": 0.0},
                                              "sombra": {"certa": 0, "parcial": 0, "errada": 0, "valor": 0.0}})
        p["casos"] += 1
        p["regra"][nr] += 1
        p["regra"]["valor"] = round(p["regra"]["valor"] + vr, 4)
        if ns is not None:
            p["sombra"][ns] += 1
            p["sombra"]["valor"] = round(p["sombra"]["valor"] + vs, 4)
    total = {k: round(sum(p[k]["valor"] for p in pontos.values() if p["tem_sombra"]), 4) for k in ("regra", "sombra")}
    return {"pontos": list(pontos.values()), "casos": detalhe, "com_sombra": total,
            "regra_total": round(sum(p["regra"]["valor"] for p in pontos.values()), 4)}


def tabela(r: dict) -> str:
    linhas = [f"{'ponto':<10} {'casos':>5}  {'regra certa/parc/err':>21} {'valor':>7}  {'sombra certa/parc/err':>22} {'valor':>7}"]
    for p in r["pontos"]:
        rg, sb = p["regra"], p["sombra"]
        sombra = f"{sb['certa']:>3}/{sb['parcial']}/{sb['errada']:<3} {sb['valor']:>16.3f}" if p["tem_sombra"] else f"{'sem sombra ainda':>30}"
        linhas.append(f"{p['ponto']:<10} {p['casos']:>5}  {rg['certa']:>12}/{rg['parcial']}/{rg['errada']:<3} {rg['valor']:>8.3f}  {sombra}")
    linhas.append(f"\nnos pontos com sombra: regra {r['com_sombra']['regra']:.3f}, sombra {r['com_sombra']['sombra']:.3f} "
                  f"(0 é o máximo; o valor é US$/2,50 + horas/4 + 3 por entrega errada)")
    linhas.append("")
    for d in r["casos"]:
        s = f"  sombra {d['sombra']} ({d['nota_sombra']})" if d["sombra"] is not None else ""
        linhas.append(f"{d['id']}  {d['ponto']:<9} regra {d['regra']} ({d['nota_regra']}){s}  certas: {', '.join(d['certas'] or [])}")
    return "\n".join(linhas)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="replay das decisões da esteira contra casos reais")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--projeto")
    a = ap.parse_args(argv)
    r = rodar(casos(projeto=a.projeto))
    print(json.dumps(r, ensure_ascii=False, indent=1) if a.json else tabela(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
