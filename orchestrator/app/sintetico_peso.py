"""O peso da entrega contra o "parar cedo" do aprendiz na triagem: a partir de quanto vale uma entrega o aprendiz deixa de
ganhar do plano desistindo das tarefas?

No sintético do núcleo, o aprendiz com a triagem livre e o V do job (nucleo_job) chega perto do oráculo parando cedo:
no dw3 ele entrega 47 % das tarefas contra 78 % do plano, e corta o custo pela metade. Parar só compensa enquanto a
entrega perdida vale pouco, e o que ela vale é o peso da entrega (entrega.py: as horas humanas que ela poupa ×
LAMBDA_H, por nível do tipo). Aqui o peso de todo nível é multiplicado por FATORES e, em cada fator, o aprendiz aprende
com o V daquele peso:

    sombra            o plano (sintetico.sombra), o lado sem de toda comparação
    oraculo           o teto
    livre             o aprendiz em todos os pontos, com o V do job na hora
    triagem           o aprendiz só na triagem (os outros pontos no plano, onde ele já acerta), com o V do job na hora
    triagem_atrasada  o mesmo, com o V chegando ATRASO_JOB tarefas depois, como em produção

Duas saídas por política e fator: o V médio da tarefa naquele peso (em entregas de 4 h, o nível médio, que vale 1 no
fator 1), contra a sombra; e o abandono indevido, a fração das tarefas que o oráculo entrega certo e a política não
entrega. É o abandono que vira retrabalho humano: a tarefa parada não some, alguém a faz depois.

Depois da varredura, o Victor decidiu (07/11) que a entrega vale tudo (entrega.py): a moeda virou lexicográfica e o
"parar" saiu das opções do aprendiz (só o teto de rodadas para). A linha "lex" mede isso: o peso de entrega.PESO, acima
de qualquer custo, e duas políticas a mais, o aprendiz na triagem sem a opção de parar (com o V na hora e atrasado).
As linhas dos fatores seguem com o peso das horas do nível (HORAS_NIVEL × LAMBDA_H), o de antes da decisão.

As linhas escada_sem_parar são o mesmo aprendiz na escada de produção (sintetico_escada): começa na guarda e o juiz o
sobe ou desce. Uma com o V do job atrasado (a entrega perdida entra), outra com a recompensa de hoje da triagem em
produção (decisoes.resultado_triagem: os gates seguintes passaram), na forma da imediata do sintético.

    cd orchestrator && python3 -m app.sintetico_peso --mistura dw3 --tarefas 600
"""

from __future__ import annotations

import argparse
from typing import Any

from . import decisoes_replay as dr
from . import entrega
from . import sintetico as sn
from . import sintetico_nucleo as nu

FATORES = (0.5, 1.0, 2.0, 4.0, 8.0)
HORAS_NIVEL = {"simples": 1.0, "media": 4.0, "complexa": 8.0, "maxima": 16.0}  # as horas poupadas de antes do 07/11
ABANDONO_MAX = 0.10  # o abandono indevido aceitável: a marca da varredura
BARATOS = ("dividir", "modelo", "revisao", "recursos")


def peso(tipo: str, fator: float | None) -> float:
    """fator × as horas do nível do tipo × LAMBDA_H; sem fator, a entrega que vale tudo (entrega.PESO)."""
    if fator is None:
        return entrega.PESO
    from .condutancia_trajetos import NIVEL_DOS_TIPOS
    nivel = next((n for n, ts in NIVEL_DOS_TIPOS.items() if tipo in ts), "media")
    return fator * HORAS_NIVEL[nivel] * dr.LAMBDA_H


def v_no_peso(resultado: dict, fator: float | None) -> float:
    """O V da tarefa com a entrega e o castigo da errada no peso (a forma de Nucleo._v)."""
    p = peso(resultado["tipo"], fator)
    return resultado["valor"] + (p - 1.0) * (float(resultado["acertou"]) - entrega.ERRADA_FATOR * float(resultado["errada"]))


class NucleoNoPeso(nu.Nucleo):
    """O núcleo que aprende com o V no peso dado, em entregas equivalentes (V / peso), como o nucleo_job_peso."""

    def __init__(self, fator: float | None, **kw: Any) -> None:
        self.fator = fator
        super().__init__("atrasada" if kw.get("atraso") else "job", peso_entrega=True, **kw)

    def _v(self, resultado: dict) -> float:
        return v_no_peso(resultado, self.fator) / peso(resultado["tipo"], self.fator)


def politicas(fator: float | None) -> dict[str, Any]:
    p = {"sombra": sn.sombra, "oraculo": sn.oraculo, "livre": NucleoNoPeso(fator),
         "triagem": NucleoNoPeso(fator, caros=BARATOS),
         "triagem_atrasada": NucleoNoPeso(fator, caros=BARATOS, atraso=nu.ATRASO_JOB)}
    if fator is None:
        p["triagem_sem_parar"] = NucleoNoPeso(None, caros=BARATOS, tirar=("parar",))
        p["triagem_sem_parar_atrasada"] = NucleoNoPeso(None, caros=BARATOS, atraso=nu.ATRASO_JOB, tirar=("parar",))
        # A escada de produção: o aprendiz começa na guarda e o juiz o sobe ou desce (sintetico_escada). Duas
        # recompensas: o V do job em entregas, atrasado (a entrega perdida entra), e a de hoje da triagem em produção
        # (decisoes.resultado_triagem: os gates seguintes passaram), na forma da imediata do sintético.
        from .sintetico_escada import Escada
        p["escada_sem_parar_job"] = Escada(NucleoNoPeso(None, caros=BARATOS, atraso=nu.ATRASO_JOB, tirar=("parar",)))
        p["escada_sem_parar_gates"] = Escada(nu.Nucleo("imediata", caros=BARATOS, tirar=("parar",)))
    return p


def entregue(r: dict) -> bool:
    return bool(r["acertou"] or r["errada"])


def rodar(mistura: str = "dw3", n: int = 600, sementes: int = 3,
          fatores: tuple[float | None, ...] = (*FATORES, None)) -> dict[str, Any]:
    out: dict[str, Any] = {"mistura": mistura, "tarefas": n, "sementes": sementes, "fatores": {}}
    for f in fatores:
        res: dict[str, list[dict]] = {}
        pols = politicas(f)
        for nome, pol in pols.items():
            rs = []
            for s in range(sementes):
                if hasattr(pol, "nova_semente"):
                    pol.nova_semente(s)
                for t in sn.tarefas(mistura, n, s):
                    r = sn.simular_tarefa(t, sn.HOJE, pol, s)
                    if hasattr(pol, "aprender"):
                        pol.aprender(r)
                    rs.append(r)
            res[nome] = rs
        certas = [i for i, r in enumerate(res["oraculo"]) if r["acertou"]]
        base = sum(v_no_peso(r, f) for r in res["sombra"]) / len(res["sombra"])
        linha = {}
        for nome, rs in res.items():
            v = sum(v_no_peso(r, f) for r in rs) / len(rs)
            linha[nome] = {"v": round(v, 4), "v_vs_sombra": round(v - base, 4),
                           "entregou": round(sum(map(entregue, rs)) / len(rs), 3),
                           "abandono_indevido": round(sum(not entregue(rs[i]) for i in certas) / max(1, len(certas)), 3)}
            if hasattr(pols[nome], "relatorio"):
                e = pols[nome].relatorio()
                linha[nome]["escada"] = {"fracao_aplicado": e["fracao_aplicado"], "degrau_final": e["degrau_final"],
                                         "passos": [f"s{x['semente']} t{x['tarefa']} {x['de']}→{x['para']}" for x in e["passos"]]}
        out["fatores"]["lex" if f is None else str(f)] = linha
    return out


def tabela(r: dict[str, Any]) -> str:
    linhas = [f"{r['mistura']}: o V no peso (fator × o peso do nível) contra a sombra e o abandono indevido "
              f"({r['tarefas']} tarefas × {r['sementes']} sementes)",
              "  fator  política                     V      Δ sombra  entregou  abandono indevido"]
    for f, linha in r["fatores"].items():
        for nome, a in linha.items():
            marca = " *" if nome not in ("sombra", "oraculo") and a["v_vs_sombra"] > 0 and a["abandono_indevido"] <= ABANDONO_MAX else ""
            linhas.append(f"  {f:<6} {nome:<26} {a['v']:>7.3f} {a['v_vs_sombra']:>+9.3f} {a['entregou']:>9.2f} "
                          f"{a['abandono_indevido']:>18.2f}{marca}")
            if e := a.get("escada"):
                linhas.append(f"         o aprendiz decidiu {e['fracao_aplicado']:.0%} das tarefas, fim {'/'.join(e['degrau_final'])}; "
                              + ("; ".join(e["passos"]) or "o juiz não mudou o degrau"))
    linhas.append(f"  * ganha da sombra com abandono indevido até {ABANDONO_MAX:.0%}; lex: o peso de entrega.PESO")
    return "\n".join(linhas)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--mistura", default="dw3")
    ap.add_argument("--tarefas", type=int, default=600)
    ap.add_argument("--sementes", type=int, default=3)
    a = ap.parse_args()
    print(tabela(rodar(a.mistura, a.tarefas, a.sementes)))
