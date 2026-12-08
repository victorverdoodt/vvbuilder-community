"""As vagas dos grupos pesados de gates como recurso, no tick do líder, em sombra (fase 2 do plano da esteira que decide
sozinha, seção 8: "vagas de gates viram recurso, com maximo_no_worker como teto").

Hoje a regra é o teto do vvbuilder.json (test.grupos[].maximo_no_worker, worker/vvbuilder_worker/vagas.py): o grupo roda
em até N sandboxes do mesmo worker ao mesmo tempo. A cada tick, para cada worker vivo com gates rodando, a camada global
diria quantas vagas o grupo deveria ter: tantas quanto cabem nas CPUs da máquina com os núcleos que o grupo consegue
usar (o c_eff da curva do grupo, curvas.py), nunca acima do teto e nunca abaixo de uma:

    vagas = max(1, min(maximo_no_worker, CPUs da máquina ÷ ⌈c_eff⌉))

Sem curva do grupo, a sombra concorda com a regra. A decisão "vagas" só é gravada quando muda o que a sombra ou a regra
dizem para o mesmo worker, repositório e grupo (no máximo uma por REPETE_H horas igual), e fecha depois de JANELA_H
horas com o que os gates daquele grupo, naquele worker, mediram na janela: a espera pela vaga e o tempo do grupo. O
critério de saída (saida_sombra.py) ainda não tem o valor dessa troca: o ponto fica em sombra. Nunca segura nada.
"""

from __future__ import annotations

import math
import statistics
from typing import Any, Callable

from . import db, decisoes

REPETE_H = 6
JANELA_H = 2


def sugerir(cpus_maquina: int | None, maximo: int, c_eff: float | None) -> int:
    """Pura: as vagas que a camada global daria ao grupo neste worker."""
    if not c_eff or not cpus_maquina:
        return maximo
    return max(1, min(maximo, int(cpus_maquina) // max(1, math.ceil(c_eff))))


def _rodando() -> list[dict]:
    return db.q("""SELECT t.worker, j.repo, (w.info->'carga'->>'cpus')::int AS cpus, count(*) AS rodando,
                          max(CASE WHEN j.ticket->>'projeto' ~ '^[0-9]+$' THEN (j.ticket->>'projeto')::int END) AS projeto
                   FROM tasks t JOIN jobs j ON j.id = t.job_id JOIN workers w ON w.name = t.worker
                   WHERE t.step = 'gates' AND t.status = 'running' AND w.last_seen > now() - interval '5 minutes'
                   GROUP BY t.worker, j.repo, w.info->'carga'->>'cpus'""")


def _repetida(chave: str, regra: str, modelo: str) -> bool:
    r = db.one("""SELECT escolha_regra, escolha_modelo FROM decisoes WHERE ponto = 'vagas' AND contexto->>'chave' = %s
                    AND criada > now() - make_interval(hours => %s) ORDER BY id DESC LIMIT 1""", chave, REPETE_H)
    return bool(r) and r["escolha_regra"] == regra and r["escolha_modelo"] == modelo


def tick(grupos_do_repo: Callable[[str], dict[str, int]] | None = None,
         curvas_do_repo: Callable[[str], dict[str, dict]] | None = None) -> int:
    """Uma volta: grava as decisões "vagas" que mudaram. Devolve quantas gravou."""
    if grupos_do_repo is None:
        from .grafo_entrega import vagas_da_principal as grupos_do_repo
    if curvas_do_repo is None:
        from . import curvas
        curvas_do_repo = curvas.curvas
    n = 0
    for r in _rodando():
        try:
            grupos = grupos_do_repo(r["repo"]) or {}
            if not grupos:
                continue
            cs = curvas_do_repo(r["repo"]) or {}
            fila = db.one("""SELECT count(*) AS n FROM tasks t JOIN jobs j ON j.id = t.job_id
                             WHERE t.step = 'gates' AND t.status = 'queued' AND j.repo = %s""", r["repo"])
            for grupo, maximo in sorted(grupos.items()):
                c_eff = (cs.get(grupo) or {}).get("c_eff")
                sugerido = sugerir(r["cpus"], maximo, c_eff)
                chave = f"{r['worker']}|{r['repo']}|{grupo}"
                if _repetida(chave, str(maximo), str(sugerido)):
                    continue
                did = decisoes.registrar("vagas", str(maximo), regra=str(maximo), modelo=str(sugerido),
                                         opcoes=[str(k) for k in range(1, maximo + 1)], repo=r["repo"], projeto=r["projeto"],
                                         contexto={"chave": chave, "worker": r["worker"], "grupo": grupo, "maximo": maximo,
                                                   "cpus_maquina": r["cpus"], "c_eff": c_eff, "gates_rodando": int(r["rodando"]),
                                                   "gates_na_fila": int((fila or {}).get("n") or 0)})
                n += bool(did)
        except Exception as e:
            db.log("decisoes", f"sombra das vagas em {r.get('worker')} ({r.get('repo')}): {e}", "warn")
    return n


def medir(resultados: list[dict], grupo: str) -> dict[str, Any] | None:
    """Pura: a espera pela vaga e o tempo do grupo nas rodadas de gates da janela."""
    esperas, tempos = [], []
    for res in resultados:
        g = (((res or {}).get("gates") or {}).get("tests") or {}).get("grupos", {}).get(grupo)
        if not isinstance(g, dict) or g.get("reaproveitado") or not g.get("segundos"):
            continue
        tempos.append(float(g["segundos"]))
        esperas.append(float(g.get("espera_vaga") or 0.0))
    if not tempos:
        return None
    return {"rodadas": len(tempos), "segundos_mediana": round(statistics.median(tempos), 1),
            "espera_mediana_s": round(statistics.median(esperas), 1), "espera_max_s": round(max(esperas), 1)}


def fechar(d: dict) -> tuple[dict[str, Any], float | None] | None:
    """Fecha depois de JANELA_H horas com a medida da janela; sem rodada do grupo na janela, fecha sem dado."""
    ctx = d.get("contexto") or {}
    janela = db.one("""SELECT criada, criada < now() - make_interval(hours => %s) AS passou FROM decisoes WHERE id = %s""",
                    JANELA_H, d["id"])
    if not janela or not janela["passou"]:
        return None
    rows = db.q("""SELECT t.result FROM tasks t JOIN jobs j ON j.id = t.job_id
                   WHERE t.step = 'gates' AND t.status = 'done' AND t.worker = %s AND j.repo = %s
                     AND t.finished_at BETWEEN %s AND %s + make_interval(hours => %s)""",
                ctx.get("worker"), ctx.get("repo") or d.get("repo"), janela["criada"], janela["criada"], JANELA_H)
    m = medir([r["result"] for r in rows], ctx.get("grupo") or "")
    return (m, None) if m else ({"rodadas": 0}, None)
