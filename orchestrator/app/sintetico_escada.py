"""A escada no sintético do núcleo: o aprendiz começa na guarda e é o juiz quem o sobe ao aplicado ou o desce de volta.

O sintético do núcleo (sintetico_nucleo.py) põe o aprendiz direto no degrau escolhido. Nos tipos em que ele perde da
regra (o operador), a pergunta certa não é "quanto ele perde", é "o juiz o deixaria decidir?". Aqui ele percorre a
escada como em produção. Cada degrau é a fração das tarefas em que o aprendiz decide (por hash da semente e da tarefa);
nas outras decide o plano (sintetico.sombra, o que o aprendiz devolve fora do aplicado; a política `sombra` do
sintético), e é o lado sem que o juiz compara:

    binária   guarda (aprendiz.EXPLORA) e aplicado (1 − aprendiz.EXPLORA_APLICADO), pelo juiz.julgar de produção:
              sobe com P(não pior) ≥ P_SOBE no observável, desce com P(pior) ≥ P_DESCE
    de ε      DEGRAUS_EPS: guarda, 25 %, 50 % e aplicado. Sobe um degrau com P(não pior) > P_SOBE_EPS e desce com
              P(pior) ≥ juiz.P_DESCE, com juiz.N_MIN tarefas de cada lado. A exposição cresce aos poucos, então cada
              degrau pede pouca prova; o que protege é a descida.
              No observável: as Betas do juiz. No V: a normal com a variância agrupada (juiz.p_nao_pior_normal), com
              o observável de trava: só sobe se o observável também não estiver pior (P > P_SOBE_EPS), e desce se
              qualquer um dos dois estiver pior.

A cada TIQUE tarefas o juiz compara as tarefas com o aprendiz e sem ele desde o último degrau; um veredito muda o degrau
e a comparação recomeça. O aprendiz aprende com todas as tarefas (o plano também é dado). O observável é o que a
produção vê (`observavel`, a forma de condutancia.resultado): entregue de primeira 1, entregue com correção 0,5, não
entregue 0. A entrega errada conta como entregue, porque a esteira só sabe dela depois. O V do job chega à produção
atrasado (a entrega errada aparece depois); aqui ele chega na hora, o que favorece o juiz no V.

Quem decide é por tarefa (todos os pontos da tarefa do mesmo lado), não pelo ε por (alvo, job) da produção: é escolha,
para o juiz comparar tarefas inteiras, não réplica.

As políticas entram no rodar do sintético do núcleo: escada_prod e escada_prod_mista (a binária, com o V do job
atrasado e a recompensa mista), escada_eps_obs e escada_eps_v (a de ε, no observável e no V, com o V atrasado).
"""

from __future__ import annotations

import hashlib
from typing import Any, Callable

from . import juiz
from .aprendiz import EXPLORA, EXPLORA_APLICADO

TIQUE = 25  # tarefas entre dois julgamentos (o tique do juiz em produção é de 10 min; o job do dw3, ~2,6 h)
BINARIA = (("guarda", EXPLORA), ("aplicado", 1 - EXPLORA_APLICADO))
DEGRAUS_EPS = (("guarda", EXPLORA), ("25%", 0.25), ("50%", 0.50), ("aplicado", 1 - EXPLORA_APLICADO))
P_SOBE_EPS = 0.5  # subir um degrau de ε pede só "mais provável não pior que pior"


def observavel(resultado: dict) -> float:
    """O resultado da tarefa como o juiz de produção o vê (condutancia.resultado), sem o oráculo."""
    if resultado["acertou"] or resultado["errada"]:
        return 1.0 if not resultado.get("rodadas") else 0.5
    return 0.0


# Os julgadores recebem a escada e devolvem (+1 sobe, −1 desce, 0 fica, o motivo).

def julgar_binario(e: "Escada") -> tuple[int, str]:
    veredito, motivo, _ = juiz.julgar(e.com, e.sem)
    return {"aplicar": 1, "voltar": -1}.get(veredito or "", 0), motivo


def _poucos(e: "Escada") -> bool:
    return len(e.com) < juiz.N_MIN or len(e.sem) < juiz.N_MIN


def julgar_eps_obs(e: "Escada") -> tuple[int, str]:
    if _poucos(e):
        return 0, "poucas tarefas"
    p = juiz.p_nao_pior(juiz._beta(e.com), juiz._beta(e.sem))
    if 1 - p >= juiz.P_DESCE:
        return -1, f"observável: P(pior) = {1 - p:.2f}"
    return (1, f"observável: P(não pior) = {p:.2f}") if p > P_SOBE_EPS else (0, "")


def julgar_eps_v(e: "Escada") -> tuple[int, str]:
    if _poucos(e):
        return 0, "poucas tarefas"
    pv = juiz.p_nao_pior_normal(e.v_com, e.v_sem)
    po = juiz.p_nao_pior(juiz._beta(e.com), juiz._beta(e.sem))
    if 1 - pv >= juiz.P_DESCE or 1 - po >= juiz.P_DESCE:
        return -1, f"V: P(pior) = {1 - pv:.2f}; observável: P(pior) = {1 - po:.2f}"
    if pv > P_SOBE_EPS and po > P_SOBE_EPS:
        return 1, f"V: P(não pior) = {pv:.2f}; observável: {po:.2f}"
    return 0, ""


class Escada:
    """Envolve um Nucleo: escolhe, por tarefa, quem decide, e leva o degrau pelo juiz."""

    def __init__(self, nucleo: Any, tique: int = TIQUE, degraus: tuple[tuple[str, float], ...] = BINARIA,
                 julgador: Callable[["Escada"], tuple[int, str]] = julgar_binario) -> None:
        self.nucleo, self.tique, self.degraus, self.julgador = nucleo, tique, degraus, julgador
        self.passos: list[dict] = []  # as subidas e descidas de todas as sementes
        self.finais: list[str] = []
        self.no_aplicado = self.total = 0
        self.nova_semente(0)

    @property
    def degrau(self) -> str:
        return self.degraus[self.i][0]

    def nova_semente(self, semente: int) -> None:
        if self.total:
            self.finais.append(self.degrau)
        self.nucleo.nova_semente(semente)
        self.semente, self.i, self.tarefa = semente, 0, 0
        self._zerar()
        self.modo = self._modo()

    def _zerar(self) -> None:
        self.com: list[float] = []
        self.sem: list[float] = []
        self.v_com: list[float] = []
        self.v_sem: list[float] = []

    def _modo(self) -> str:
        h = hashlib.blake2b(f"escada|{self.semente}|{self.tarefa}".encode(), digest_size=8).digest()
        u = int.from_bytes(h, "big") / 2 ** 64
        return "aprendiz" if u < self.degraus[self.i][1] else "regra"

    def __call__(self, ponto: str, x: dict, verdade: dict) -> str:
        self.nucleo.degrau = "aplicado" if self.modo == "aprendiz" else "sombra"
        return self.nucleo(ponto, x, verdade)

    def aprender(self, resultado: dict) -> None:
        self.nucleo.aprender(resultado)
        com = self.modo == "aprendiz"
        (self.com if com else self.sem).append(observavel(resultado))
        (self.v_com if com else self.v_sem).append(float(resultado["valor"]))
        self.no_aplicado += self.modo == "aprendiz"
        self.total += 1
        self.tarefa += 1
        if self.tarefa % self.tique == 0:
            self._julgar()
        self.modo = self._modo()

    def _julgar(self) -> None:
        passo, motivo = self.julgador(self)
        para = max(0, min(len(self.degraus) - 1, self.i + passo))
        if para == self.i:
            return
        media = lambda xs: round(sum(xs) / len(xs), 3) if xs else None  # noqa: E731
        self.passos.append({"semente": self.semente, "tarefa": self.tarefa, "de": self.degrau, "para": self.degraus[para][0],
                            "motivo": motivo, "v_com": media(self.v_com), "v_sem": media(self.v_sem)})
        self.i = para
        self._zerar()

    def relatorio(self) -> dict:
        """As subidas e descidas, o degrau em que cada semente terminou e a fração das tarefas em que o aprendiz decidiu."""
        return {"degrau_final": self.finais + [self.degrau], "passos": list(self.passos),
                "fracao_aplicado": round(self.no_aplicado / self.total, 3) if self.total else 0.0}


def politicas(nucleo_cls: Any, caros: tuple[str, ...], atraso: int) -> dict[str, Escada]:
    return {"escada_prod": Escada(nucleo_cls("atrasada", caros=caros, atraso=atraso)),
            "escada_prod_mista": Escada(nucleo_cls("mista", caros=caros, atraso=atraso)),
            "escada_eps_obs": Escada(nucleo_cls("atrasada", caros=caros, atraso=atraso), degraus=DEGRAUS_EPS,
                                     julgador=julgar_eps_obs),
            "escada_eps_v": Escada(nucleo_cls("atrasada", caros=caros, atraso=atraso), degraus=DEGRAUS_EPS,
                                   julgador=julgar_eps_v)}
