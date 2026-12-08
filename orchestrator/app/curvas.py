"""A curva tempo × núcleos de cada grupo de gates, calibrada no tempo real por repositório, e a sombra do ponto "recursos".

Fase 2 do plano da esteira que decide sozinha. O worker devolve em cada passo o que usou (sandbox.medida: os núcleos
dados, o p90 de CPU, o pico de memória, a CPU da máquina e a fila), e os gates devolvem o tempo de cada grupo de testes
e quantos rodaram juntos (largura). Daqui sai, por repositório e grupo, a curva de Amdahl T(c) = S + P/c:

    com dois ou mais valores de c    mínimos quadrados em x = 1/c, e a fração serial σ = S/(S+P) encolhida para o prior
                                     da frota (σ0 = 0,3 para o passo inteiro e os grupos) com K_PRIOR pseudo-observações
    com um valor só                  σ = σ0, e só a escala T1 vem dos tempos medidos

O "_passo" é o passo de gates inteiro (os grupos dividem as CPUs: cada um conta CPUs/largura). O c_eff, acima do qual
o passo não usa mais núcleos, é 1,25 vezes o maior p90 lido.

No fim de cada rodada de gates, a sombra grava a decisão "recursos" (decisoes.py): o que a regra deu (os núcleos de
hoje) e o que a camada global daria (alocacao.nucleos com a curva do repositório, a fila do despacho e as CPUs da
máquina). A decisão fecha na hora com o tempo real, o previsto pela curva para os núcleos dados e o erro: é a medida
walk-forward da calibragem, que decide quando o ponto sai da sombra (mediana do erro ≤ 30 % com 30 rodadas por projeto).

    GET /api/alocacao/curvas?repo=&dias=   as curvas, o c* sugerido e o erro da calibragem
"""

from __future__ import annotations

import statistics
from typing import Any

from fastapi import APIRouter

from . import alocacao, db, decisoes

router = APIRouter()

SIGMA0 = 0.3
K_PRIOR = 3
Y_FILA = 1.0  # o valor por CPU·hora da task que espera, quando o despacho tinha fila (a primeira aproximação)
PASSO = "_passo"


QUENTE = "@quente"


def estado(key: str | None) -> str:
    """A primeira rodada de gates de um job builda do zero; as seguintes acham a pasta de trabalho da anterior (no DW3,
    job 424: o grupo GPU levou 881,8 s frio no gates-0 e 52,0 s quente no gates-1). São duas curvas: misturar as duas
    joga o erro da previsão lá em cima."""
    return "" if not key or key == "gates-0" else QUENTE


def observacoes(linhas: list[dict]) -> dict[str, list[dict]]:
    """As linhas de tasks (result com medida) viram pontos (c, T, uso) por grupo, com @quente nas rodadas depois da
    primeira do job."""
    out: dict[str, list[dict]] = {}
    for x in linhas:
        q = estado(x.get("key"))
        r = x.get("result") or {}
        m = r.get("medida") or {}
        cpus = float(m.get("cpus") or 0)
        if cpus <= 0:
            continue
        if m.get("segundos"):
            out.setdefault(PASSO + q, []).append({"c": cpus, "t": float(m["segundos"]), "uso_p90": m.get("uso_p90")})
        testes = ((r.get("gates") or {}).get("tests") or {})
        largura = max(1, int(testes.get("largura") or 1))
        for nome, g in (testes.get("grupos") or {}).items():
            if not isinstance(g, dict) or g.get("reaproveitado") or not g.get("segundos"):
                continue
            uso = (m.get("uso_p90") or 0) / largura if m.get("uso_p90") else None
            out.setdefault(nome + q, []).append({"c": cpus / largura, "t": float(g["segundos"]), "uso_p90": uso})
    return out


def ajustar(pontos: list[dict], sigma0: float = SIGMA0) -> dict[str, Any] | None:
    """A curva de um grupo: S e P em segundos, σ, quantos pontos e o c_eff."""
    pts = [p for p in pontos if p["c"] > 0 and p["t"] > 0]
    if not pts:
        return None
    cs = sorted({round(p["c"], 3) for p in pts})
    sigma = sigma0
    if len(cs) >= 2:
        xs, ts = [1 / p["c"] for p in pts], [p["t"] for p in pts]
        mx, mt = statistics.fmean(xs), statistics.fmean(ts)
        vx = sum((x - mx) ** 2 for x in xs)
        b = sum((x - mx) * (t - mt) for x, t in zip(xs, ts)) / vx if vx else 0.0
        a = mt - b * mx
        par, ser = max(b, 0.0), max(a, 0.0)
        if par + ser > 0:
            sig_hat = ser / (par + ser)
            sigma = (len(pts) * sig_hat + K_PRIOR * sigma0) / (len(pts) + K_PRIOR)
    t1 = statistics.median(p["t"] / (sigma + (1 - sigma) / p["c"]) for p in pts)
    usos = [p["uso_p90"] for p in pts if p.get("uso_p90")]
    return {"serial_s": round(sigma * t1, 1), "paralelo_s": round((1 - sigma) * t1, 1), "sigma": round(sigma, 3),
            "n": len(pts), "cs": cs, "c_eff": round(1.25 * max(usos), 2) if usos else None}


def prever(curva: dict, c: float) -> float:
    return alocacao.tempo(curva["serial_s"], curva["paralelo_s"], max(1, int(round(c))), curva.get("c_eff"))


def sugerir(curva: dict, livres: int, na_fila: bool) -> int:
    """O c* da camada global para o passo: sobe enquanto o ganho paga o que o núcleo renderia na fila."""
    return alocacao.nucleos(curva["serial_s"] / 60, curva["paralelo_s"] / 60, 1.0, Y_FILA if na_fila else 0.0, max(1, livres),
                            c_eff=curva.get("c_eff"))


def _linhas(repo: str | None, dias: int, excluir: tuple[int, str] | None = None) -> list[dict]:
    return db.q("""SELECT t.job_id, t.key, t.result, j.repo FROM tasks t JOIN jobs j ON j.id = t.job_id
                   WHERE t.step = 'gates' AND t.status = 'done' AND t.result ? 'medida'
                     AND t.finished_at > now() - make_interval(days => %s) AND (%s::text IS NULL OR j.repo = %s)
                     AND NOT (t.job_id = %s AND t.key = %s)
                   ORDER BY t.id DESC LIMIT 500""",
                dias, repo, repo, (excluir or (0, ""))[0], (excluir or (0, ""))[1])


def curvas(repo: str | None, dias: int = 30, excluir: tuple[int, str] | None = None) -> dict[str, dict]:
    return {g: c for g, pts in observacoes(_linhas(repo, dias, excluir)).items() if (c := ajustar(pts))}


def registrar_sombra(job: dict, n: int, r: dict) -> int | None:
    """No fim da rodada de gates: a regra (os núcleos dados) contra a camada global, fechada na hora com o erro da curva.
    Nunca derruba os gates."""
    try:
        m = r.get("medida") or {}
        if not m.get("cpus") or not m.get("segundos"):
            return None
        chave = f"gates-{n}"
        curva = curvas(job.get("repo"), excluir=(job["id"], chave)).get(PASSO + estado(chave))
        cpus = float(m["cpus"])
        livres = int(m.get("cpus_maquina") or cpus)
        sugerido = sugerir(curva, livres, bool(m.get("na_fila"))) if curva else None
        from . import triagem

        did = decisoes.registrar("recursos", str(int(round(cpus))), regra=str(int(round(cpus))),
                                 modelo=str(sugerido) if sugerido else None, opcoes=[str(c) for c in range(1, livres + 1)],
                                 job_id=job["id"], task_key=chave, repo=job.get("repo"), projeto=triagem.projeto_do(job),
                                 contexto={"cpus": cpus, "quente": bool(estado(chave)), "uso_p90": m.get("uso_p90"), "cpus_maquina": m.get("cpus_maquina"),
                                           "na_fila": m.get("na_fila"), "ocupacao": m.get("ocupacao"),
                                           "curva": {k: curva[k] for k in ("sigma", "n", "c_eff")} if curva else None})
        if did and curva:
            previsto = prever(curva, cpus)
            real = float(m["segundos"])
            decisoes.fechar(did, {"real_s": real, "previsto_s": round(previsto, 1), "erro": round(abs(real - previsto) / real, 3),
                                  "previsto_sugerido_s": round(prever(curva, sugerido), 1) if sugerido else None}, None)
        elif did:
            decisoes.fechar(did, {"real_s": float(m["segundos"]), "sem_curva": True}, None, "sem_dado")
        return did
    except Exception as e:
        db.log("decisoes", f"job #{job.get('id')}: sombra de recursos não gravada: {e}", "warn")
        return None


def erro_da_calibragem(repo: str | None = None, dias: int = 30) -> dict[str, Any]:
    """A mediana do erro da curva (walk-forward) e a fração dentro de 30 %, das decisões "recursos" fechadas."""
    erros = [float(x["erro"]) for x in db.q("""SELECT (resultado->>'erro') AS erro FROM decisoes
                                               WHERE ponto = 'recursos' AND status = 'fechada' AND resultado ? 'erro'
                                                 AND criada > now() - make_interval(days => %s)
                                                 AND (%s::text IS NULL OR repo = %s)""", dias, repo, repo) if x["erro"] is not None]
    return {"n": len(erros), "mediana": round(statistics.median(erros), 3) if erros else None,
            "dentro_30": round(sum(e <= 0.3 for e in erros) / len(erros), 3) if erros else None,
            "sai_da_sombra": bool(erros) and len(erros) >= 30 and statistics.median(erros) <= 0.3}


@router.get("/api/alocacao/curvas")
def listar(repo: str | None = None, dias: int = 30):
    dias = max(1, min(dias, 365))
    cs = curvas(repo, dias)
    return {"repo": repo, "dias": dias, "curvas": cs, "calibragem": erro_da_calibragem(repo, dias)}
