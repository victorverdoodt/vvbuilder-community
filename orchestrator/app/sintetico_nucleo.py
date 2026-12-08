"""O núcleo no sintético: uma política que aprende enquanto as tarefas passam, com o código do aprendiz de produção.

As réguas do sintético (regra, sombra, oráculo) são funções fixas. Esta não: cada decisão sai de aprendiz.escolher (o
mesmo que decide na esteira), no degrau `aplicado` ou `guarda`, sobre a posterior de aprendiz.beta_hierarquico com duas
células (o ponto na frota inteira e, por baixo, o contexto observável do ponto). Depois de cada tarefa, as decisões dela
entram nas contagens. A sombra é a "regra" do escolher: o que a esteira decide hoje, e de onde o aprendiz parte.

    nucleo        a recompensa de cada decisão é a nota dela (certa 1, parcial ½, errada 0): o caso otimista, em que o
                  replay de produção diz logo se a decisão foi boa
    nucleo_job    a recompensa é o V da tarefa (a moeda única: entrega − US$/2,50 − h/4 − 3·errada), igual para todas
                  as decisões dela: o retorno de hoje, atrasado e sem saber qual decisão pesou
    nucleo_imediata  a recompensa imediata de cada decisão (revisão do núcleo, seção 4.3), a mesma forma da do D14
                  (sessao.recompensa): (1 − PESO_CUSTO) · os gates seguintes passaram + PESO_CUSTO · (1 − custo do
                  trecho / CUSTO_REF), com o custo em V até a decisão seguinte. Só o observável: é o que a produção
                  pode medir sem esperar a nota do replay; sem gate depois (a revisão), a entrega faz de gate
    nucleo_mista  as duas em dois tempos: a imediata entra como adiantamento no fim do gate seguinte e, quando o job
                  fecha (ATRASO_JOB tarefas depois), é trocada pelo V do job (subtrai a imediata, soma o V, na mesma
                  célula: as somas são lineares). Na triagem, que decide parar e não tem gate seguinte, só o V do job
    nucleo_prod_atrasada  o V do job que chega ATRASO_JOB tarefas depois, como em produção (o job leva horas e as
                  decisões seguintes já saem sem ele); a base de comparação da mista
    nucleo_job_peso, nucleo_prod_peso   o V do job com a entrega que vale tudo (entrega.PESO, acima de qualquer custo),
                  no lugar do 1 de toda entrega. A coluna valor da tabela segue a moeda de antes, para comparar; o
                  acerto mostra se o aprendiz parou de desistir. Sem a opção de parar: sintetico_peso.py (a linha lex)
    nucleo_prod, nucleo_prod_imediata, nucleo_prod_mista   as anteriores com triagem e dividir na regra, como em produção (pontos
                  caros: aprendiz.decidir com caro=True). São a política que existe, e as que valem como regressão

O V vai para [0, 1] (a Beta) pela escala fixa V_MIN..1 do sintético. Leituras da medida de 07/11 (300 × 3), para a
tabela não ser lida como "o aprendiz perde da regra":

1. A recompensa do job sem custo (só "acertou") fazia o aprendiz escolher a opção cara que acerta igual à barata: no
   operador, o nucleo_prod perdia da regra por −0,29. Com o V da tarefa, a perda cai para −0,06, e no dw3 ganha +0,52.
2. Com o V e a triagem livre (nucleo_job), o aprendiz descobre que desistir cedo das tarefas difíceis rende mais V que
   insistir: no dw3, o valor sobe para −0,25 (perto do oráculo, −0,09), mas o acerto cai para 48 %. É a moeda única
   dizendo que, aos preços de hoje, uma entrega vale menos que as rodadas que custa. Isso é uma pergunta sobre os λ da
   moeda (decisoes_replay), não um defeito do aprendiz, e é mais uma razão para a triagem ficar na regra.
3. A distância entre `nucleo` (a nota de cada decisão) e `nucleo_job` (o V da tarefa) é o custo da atribuição de
   crédito; a `nucleo_imediata` mede quanto dele as recompensas imediatas recuperam (ver a tabela da doc).

A raiz da posterior é o prior da regra, como na condutância (a opção da regra com PRIOR_PRIMEIRO, as outras com
PRIOR_OUTROS): em produção o aprendiz chega ao degrau aplicado depois da sombra e da guarda, nunca numa partida fria
uniforme, e o braço não deve medir o custo de uma partida que não existe.

O que este braço mostra é a velocidade de aprendizado (a distância ao oráculo por terço das tarefas, `ate_o_teto`) e o quanto o aprendiz
chega perto do oráculo, com os ~30 parâmetros escritos à mão do sintético. Não é prova para promover: é regressão e
bússola, como o resto do sintético, nunca critério de promoção.

    cd orchestrator && python3 -m app.sintetico_nucleo --mistura dw3 --tarefas 300 --sementes 3
    GET /api/esteira/sintetico/nucleo?mistura=dw3&tarefas=200&sementes=2
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import random
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException

from . import aprendiz
from . import decisoes_replay as dr
from .condutancia import PRIOR_OUTROS, PRIOR_PRIMEIRO
from . import sintetico as sn

router = APIRouter()

TRIAGEM = ("fix", "medir", "replanejar", "corrigir_infra", "parar")
RECURSOS = ("hoje", "curva", "hoje_ccache", "curva_ccache")
TERCOS = 3
TAREFAS_MAX = 600
SEMENTES_MAX = 5
PESO_CUSTO = 0.3   # como sessao.PESO_TOKENS: quanto da recompensa imediata é o custo do trecho
CUSTO_REF = 2.0    # o custo de trecho, em V, que zera a parte de custo (US$ 5 ou 8 h)
PAINEL_CACHE_S = 3600  # o painel guarda o resultado de cada (mistura, tarefas, sementes) por uma hora
ATRASO_JOB = 20   # tarefas que passam entre a decisão e o V do job chegar (o job do dw3 leva ~2,6 h)
V_MIN = -9.0      # o V de tarefa mais baixo do sintético (o p1 do dw3 com a sombra é −8,2): a escala para [0, 1]
CAROS = ("triagem", "dividir")  # os pontos que, em produção, ficam na regra (aprendiz.decidir com caro=True)


def opcoes(ponto: str) -> tuple[str, ...]:
    return {"triagem": TRIAGEM, "dividir": ("dividir", "nao_dividir"), "modelo": tuple(sn.MODELOS),
            "revisao": ("aprovar", "conferir"), "recursos": RECURSOS}[ponto]


def peso_do_tipo(tipo: str) -> float:
    from . import entrega
    from .condutancia_trajetos import NIVEL_DOS_TIPOS
    nivel = next((n for n, ts in NIVEL_DOS_TIPOS.items() if tipo in ts), None)
    return entrega.peso(None, nivel, {})


def escala(v: float) -> float:
    return min(1.0, max(0.0, (v - V_MIN) / (1.0 - V_MIN)))


def contexto(ponto: str, x: dict) -> str:
    """A célula de baixo: só o observável que a esteira teria no ponto."""
    if ponto == "triagem":
        return f"{x['classe']}|rep={int(bool(x['repetida']))}|nota={int(bool(x['nota_nova']))}|mediu={int(bool(x['mediu']))}"
    if ponto == "dividir":
        return f"proibe={int(bool(x['nota_proibe']))}|mec={min(int(x['mecanismos']), 2)}"
    if ponto == "modelo":
        return f"{x['tipo_observado']}|visual={int(bool(x['visual']))}"
    if ponto == "revisao":
        return f"vazios={int(bool(x['quadros_vazios']))}|visual={int(bool(x['visual']))}"
    return x.get("cache", "")


def para_rotulo(ponto: str, escolha: str, x: dict) -> str:
    """A opção concreta do ponto de recursos (j4_ccache) vira o rótulo que se aprende (curva_ccache)."""
    if ponto != "recursos":
        return escolha
    n, cc = escolha.split("_")[0][1:], "_ccache" if escolha.endswith("_ccache") else ""
    base = "curva" if int(n) == int(x["nucleos_curva"]) else "hoje"
    return base + cc


def do_rotulo(ponto: str, rotulo: str, x: dict) -> str:
    if ponto != "recursos":
        return rotulo
    n = x["nucleos_curva"] if rotulo.startswith("curva") else x["nucleos_hoje"]
    return f"j{n}" + ("_ccache" if rotulo.endswith("_ccache") else "")


class Nucleo:
    """A política que aprende. `recompensa` é "decisao", "job" ou "imediata"; `degrau`, o do escolher ("aplicado" ou "guarda");
    `caros`, os pontos que ficam na regra."""

    def __init__(self, recompensa: str = "decisao", degrau: str = "aplicado", caros: tuple[str, ...] = (),
                 atraso: int = 0, peso_entrega: bool = False, tirar: tuple[str, ...] = ()) -> None:
        self.recompensa, self.degrau, self.caros, self.atraso = recompensa, degrau, caros, atraso
        self.peso_entrega, self.tirar = peso_entrega, tirar  # tirar: opções que o aprendiz não tem (o "parar")
        self.nova_semente(0)

    def nova_semente(self, semente: int) -> None:
        self.semente, self.n = semente, 0
        self.vistas: list[tuple[str, str, str] | None] = []  # (ponto, célula, rótulo) de cada decisão da tarefa
        self.pendentes: list[tuple[int, list[tuple[str, str, str, float, float]]]] = []  # (vence, [(ponto, cél, rót, s, f)])
        self.tarefas = 0
        self.cont: dict[str, dict[str, dict[str, list[float]]]] = defaultdict(
            lambda: defaultdict(lambda: defaultdict(lambda: [0.0, 0.0])))

    def _ops(self, ponto: str) -> list[str]:
        return [o for o in opcoes(ponto) if o not in self.tirar]

    def _rng(self) -> random.Random:
        self.n += 1
        h = hashlib.blake2b(f"nucleo|{self.recompensa}|{self.semente}|{self.n}".encode(), digest_size=8).digest()
        return random.Random(int.from_bytes(h, "big"))

    def posterior(self, ponto: str, x: dict, regra: str) -> dict[str, tuple[float, float]]:
        ops = self._ops(ponto)
        cel = self.cont[ponto]
        frota = {o: tuple(v) for o, v in cel["*"].items()}
        local = {o: tuple(v) for o, v in cel[contexto(ponto, x)].items()}
        # A frota sem a célula de baixo: cada observação conta uma vez, na mais específica.
        frota = {o: (v[0] - local.get(o, (0.0, 0.0))[0], v[1] - local.get(o, (0.0, 0.0))[1]) for o, v in frota.items()}
        raiz = {o: PRIOR_PRIMEIRO if o == regra else PRIOR_OUTROS for o in ops}
        return aprendiz.beta_hierarquico([frota, local], ops, raiz)

    def __call__(self, ponto: str, x: dict, verdade: dict) -> str:
        regra = sn.sombra(ponto, x, verdade)
        if ponto == "triagem" and x["rodada"] >= x["max_fixes"]:
            self.vistas.append(None)
            return "parar"  # o teto de rodadas é guarda da esteira, não decisão do aprendiz
        if ponto in self.caros:
            self.vistas.append(None)
            return regra
        rot = para_rotulo(ponto, regra, x)
        escolha, *_ = aprendiz.escolher(rot, self._ops(ponto), self.posterior(ponto, x, rot), self.degrau, self._rng())
        self.vistas.append((ponto, contexto(ponto, x), escolha))
        return do_rotulo(ponto, escolha, x)

    def _recompensa(self, d: dict, resultado: dict, ultima: bool) -> float:
        if self.recompensa == "decisao":
            return {"certa": 1.0, "parcial": 0.5, "errada": 0.0}[d["nota"]]
        if self.recompensa in ("job", "atrasada"):
            return escala(self._v(resultado))
        return self._recompensa_imediata(d, resultado, ultima)

    def aprender(self, resultado: dict) -> None:
        """As decisões da tarefa, na ordem em que a política as tomou (o resultado não traz o observável)."""
        vistas, self.vistas = self.vistas, []
        if len(vistas) != len(resultado["decisoes"]):  # o simulador gravou uma decisão a mais ou a menos que as tomadas
            raise ValueError(f"tarefa {resultado.get('id')}: {len(resultado['decisoes'])} decisões gravadas, "
                             f"{len(vistas)} tomadas")
        self.tarefas += 1
        depois: list[tuple[str, str, str, float, float]] = []
        v_job = escala(self._v(resultado))
        for d, v in zip(resultado["decisoes"], vistas):
            if v is None or d.get("nota") is None:
                continue
            ponto, cel, rot = v
            if self.recompensa == "mista":
                if ponto != "triagem":  # o adiantamento; a correção troca pelo V do job quando ele fechar
                    r = self._recompensa_imediata(d, resultado, d is resultado["decisoes"][-1])
                    self._somar(ponto, cel, rot, r, 1.0 - r)
                    depois.append((ponto, cel, rot, v_job - r, r - v_job))
                else:
                    depois.append((ponto, cel, rot, v_job, 1.0 - v_job))
            elif self.recompensa == "atrasada":
                depois.append((ponto, cel, rot, v_job, 1.0 - v_job))
            else:
                r = self._recompensa(d, resultado, ultima=d is resultado["decisoes"][-1])
                self._somar(ponto, cel, rot, r, 1.0 - r)
        if depois:
            self.pendentes.append((self.tarefas + self.atraso, depois))
        while self.pendentes and self.pendentes[0][0] <= self.tarefas:
            for ponto, cel, rot, ds, df in self.pendentes.pop(0)[1]:
                self._somar(ponto, cel, rot, ds, df)

    def _v(self, resultado: dict) -> float:
        """O V da tarefa; com peso_entrega, a entrega e o castigo da errada valem o peso do tipo (peso_do_tipo), e o V
        volta em entregas (V / peso, entrega.normalizado)."""
        if not self.peso_entrega:
            return resultado["valor"]
        from . import entrega
        p = peso_do_tipo(resultado["tipo"])  # a errada escala com o mesmo peso (entrega.ERRADA_FATOR)
        v = resultado["valor"] + (p - 1.0) * (float(resultado["acertou"]) - entrega.ERRADA_FATOR * float(resultado["errada"]))
        return v / p  # em entregas equivalentes: o custo pesa menos onde a entrega vale mais, e a escala não satura

    def _somar(self, ponto: str, cel: str, rot: str, ds: float, df: float) -> None:
        for c in ("*", cel):
            s = self.cont[ponto][c][rot]
            s[0] += ds
            s[1] += df

    def _recompensa_imediata(self, d: dict, resultado: dict, ultima: bool) -> float:
        custo = dr.custo({"custo": d.get("custo") or {}})
        passou = bool(d.get("gates_seguintes")) and not (ultima and resultado["errada"])
        return (1 - PESO_CUSTO) * float(passou) + PESO_CUSTO * (1 - min(1.0, custo / CUSTO_REF))


def rodar(mistura: str = "dw3", n: int = 200, sementes: int = 3, receita: sn.Receita = sn.HOJE) -> dict[str, Any]:
    """As réguas fixas e as duas versões do núcleo nas mesmas tarefas; cada núcleo começa do zero em cada semente e
    aprende tarefa a tarefa. `curva` é o valor médio por terço das tarefas, na ordem em que passaram."""
    politicas: dict[str, Any] = {**sn.POLITICAS, "nucleo": Nucleo("decisao"), "nucleo_job": Nucleo("job"),
                                     "nucleo_imediata": Nucleo("imediata"),
                                     "nucleo_mista": Nucleo("mista", atraso=ATRASO_JOB),
                                     "nucleo_prod": Nucleo("job", caros=CAROS),
                                     "nucleo_prod_imediata": Nucleo("imediata", caros=CAROS),
                                     "nucleo_prod_atrasada": Nucleo("atrasada", caros=CAROS, atraso=ATRASO_JOB),
                                     "nucleo_prod_mista": Nucleo("mista", caros=CAROS, atraso=ATRASO_JOB),
                                     "nucleo_job_peso": Nucleo("job", peso_entrega=True),
                                     "nucleo_prod_peso": Nucleo("job", caros=CAROS, peso_entrega=True)}
    from . import sintetico_escada  # a escada: guarda → aplicado pelo juiz (sintetico_escada.py)
    politicas.update(sintetico_escada.politicas(Nucleo, CAROS, ATRASO_JOB))
    por_pol: dict[str, list[dict]] = {k: [] for k in politicas}
    por_semente: dict[str, list[float]] = {k: [] for k in politicas}
    tercos: dict[str, list[list[float]]] = {k: [[] for _ in range(TERCOS)] for k in politicas}
    for s in range(sementes):
        lote = sn.tarefas(mistura, n, s)
        for nome, pol in politicas.items():
            if hasattr(pol, "nova_semente"):
                pol.nova_semente(s)
            rs = []
            for i, t in enumerate(lote):
                r = sn.simular_tarefa(t, receita, pol, s)
                if hasattr(pol, "aprender"):
                    pol.aprender(r)
                rs.append(r)
                tercos[nome][min(TERCOS - 1, i * TERCOS // max(1, n))].append(r["valor"])
            por_pol[nome].extend(rs)
            por_semente[nome].append(sum(r["valor"] for r in rs) / max(1, n))
    out: dict[str, Any] = {"mistura": mistura, "receita": receita.nome, "tarefas": n, "sementes": sementes, "politicas": {}}
    for nome in politicas:
        a = sn.agregar(por_pol[nome])
        if nome != "regra":
            d = [x - y for x, y in zip(por_semente[nome], por_semente["regra"])]
            a["delta_vs_regra"] = round(sum(d) / len(d), 4)
            a["delta_erro_padrao"] = round(statistics.stdev(d) / len(d) ** 0.5, 4) if len(d) > 1 else None
        a["curva"] = [round(sum(v) / len(v), 4) if v else None for v in tercos[nome]]
        if hasattr(politicas[nome], "relatorio"):
            a["escada"] = politicas[nome].relatorio()
        out["politicas"][nome] = a
    # A curva sozinha mistura o aprendizado com a ordem das tarefas (um terço com mais tarefas difíceis cai para todas
    # as políticas): a distância ao oráculo no mesmo terço é o que mostra o aprendizado.
    teto = out["politicas"]["oraculo"]["curva"]
    for a in out["politicas"].values():
        a["ate_o_teto"] = [round(v - t, 4) if v is not None and t is not None else None for v, t in zip(a["curva"], teto)]
    return out


def tabela(r: dict[str, Any]) -> str:
    linhas = [f"{r['mistura']} (receita {r['receita']}, {r['tarefas']} tarefas × {r['sementes']} sementes)",
              "  política               valor   Δ regra  acertou  errada    US$  horas  distância ao teto, por terço"]
    for nome, a in r["politicas"].items():
        d = a.get("delta_vs_regra")
        curva = " → ".join(f"{v:+.2f}" for v in a["ate_o_teto"] if v is not None)
        linhas.append(f"  {nome:<20} {a['valor']:>7.3f} {('—' if d is None else f'{d:+.3f}'):>9} {a['acertou']:>8.2f} "
                      f"{a['entrega_errada']:>7.2f} {a['usd']:>6.2f} {a['horas']:>6.2f}  {curva}")
    pontos = sorted({p for a in r["politicas"].values() for p in a["pontos"]})
    linhas.append("  acerto por ponto: " + "  ".join(pontos))
    for nome, a in r["politicas"].items():
        linhas.append(f"  {nome:<20} " + "  ".join(f"{a['pontos'].get(p, {}).get('acerto', 0):.2f}" for p in pontos))
    for nome, a in r["politicas"].items():
        if e := a.get("escada"):
            passos = "; ".join(f"s{p['semente']} t{p['tarefa']} {p['de']}→{p['para']}" for p in e["passos"]) or "nenhum"
            linhas.append(f"  {nome}: o aprendiz decidiu {e['fracao_aplicado']:.0%} das tarefas, fim {'/'.join(e['degrau_final'])}; {passos}")
    return "\n".join(linhas)


# O painel roda o sintético (uns 20 s de CPU em Python) num subprocesso, um por vez: no processo do orquestrador ele
# seguraria o GIL e o SSE, o tique do líder e os webhooks engasgariam. A segunda chamada enquanto roda recebe 409.
_painel_lock = asyncio.Lock()
_painel_cache: dict[tuple, tuple[float, dict[str, Any]]] = {}


@router.get("/api/esteira/sintetico/nucleo")
async def api_nucleo_sintetico(mistura: str = "dw3", tarefas: int = 200, sementes: int = 2) -> dict[str, Any]:
    chave = (mistura, max(10, min(tarefas, TAREFAS_MAX)), max(1, min(sementes, SEMENTES_MAX)))
    if mistura not in sn.MISTURAS:
        raise HTTPException(422, f"mistura desconhecida: {mistura}")
    guardado = _painel_cache.get(chave)
    if guardado and time.time() - guardado[0] < PAINEL_CACHE_S:
        return guardado[1]
    if _painel_lock.locked():
        raise HTTPException(409, "o sintético já está rodando")
    async with _painel_lock:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "app.sintetico_nucleo", "--mistura", chave[0], "--tarefas", str(chave[1]), "--sementes", str(chave[2]),
            "--json", cwd=str(Path(__file__).resolve().parents[1]), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        saida, erro = await proc.communicate()
    if proc.returncode != 0:
        raise HTTPException(500, f"o sintético falhou: {erro.decode(errors='replace')[-300:]}")
    r = json.loads(saida)
    for a in r["politicas"].values():
        a.pop("por_tipo", None)
    _painel_cache[chave] = (time.time(), r)
    return r


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--mistura", default="dw3")
    ap.add_argument("--tarefas", type=int, default=200)
    ap.add_argument("--sementes", type=int, default=3)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    r = rodar(a.mistura, a.tarefas, a.sementes)
    print(json.dumps(r, ensure_ascii=False, indent=1) if a.json else tabela(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
