#!/usr/bin/env python3
"""Quanto do tempo dos jobs é ambiente (criar o sandbox, preparo, subir os serviços, instalar dependências, subir a
aplicação) e quanto é trabalho (o agente, os testes, os cenários). A medida que decide o `sandbox: workspace` (o
ambiente do repositório de pé entre os jobs). Lê a API do orquestrador: os passos de cada job e os eventos do log de cada
passo, com a hora de cada linha. Só biblioteca padrão.

    python3 scripts/tempo_ambiente.py                     os últimos 50 jobs terminados no orquestrador local
    python3 scripts/tempo_ambiente.py --jobs 200 --repo loja --json
    VVBUILDER_URL=https://builder.exemplo.com python3 scripts/tempo_ambiente.py

As fases saem dos marcadores que o worker já escreve no log (a hora de cada evento é a do orquestrador, então cada fase
vai de um marcador ao seguinte):

    sandbox      do começo do passo até "[sandbox] ...: contêiner do job criado"
    preparo      os "[preparo] <item>: pronto em N s" e "semeado ... em N s" (os números do próprio worker)
    servicos     de "[gates] como testar e subir" até "== Preparação 1" ou o primeiro gate depois dele
    preparacao   de "== Preparação 1" até o primeiro gate depois (a instalação de dependências, o setup do vvbuilder.json)
    aplicacao    de "[gates] subindo a aplicação" até a linha seguinte (a aplicação respondeu o health)

O resto do passo é trabalho. Um passo sem os marcadores (log cortado, versão antiga do worker) conta só no total.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime

FASES = ("sandbox", "preparo", "servicos", "preparacao", "aplicacao")
SANDBOX = re.compile(r"^\[sandbox\] .*contêiner do job criado")
PREPARO_S = re.compile(r"^\[preparo\] [^:]+: (?:pronto em|.*semeado .* em) ([\d.]+) s")
SUBIR = "[gates] como testar e subir"
PREPARACAO = re.compile(r"^== Preparação \d+")
GATE = re.compile(r"^== Gate [2-9]")
APP = "[gates] subindo a aplicação"


def api(url: str, caminho: str):
    with urllib.request.urlopen(url.rstrip("/") + caminho, timeout=60) as r:
        return json.loads(r.read())


def hora(s: str | None) -> float | None:
    if not s:
        return None
    return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()


def fases(inicio: float | None, fim: float | None, eventos: list[dict]) -> dict[str, float]:
    """As fases de ambiente de um passo, em segundos, pelos marcadores do log."""
    out = {f: 0.0 for f in FASES}
    linhas = [(hora(e.get("at")), str(e.get("text") or "")) for e in eventos]
    linhas = [(t, x) for t, x in linhas if t is not None]
    for i, (t, x) in enumerate(linhas):
        if SANDBOX.match(x) and inicio is not None:
            out["sandbox"] += max(0.0, t - inicio)
        elif m := PREPARO_S.match(x):
            out["preparo"] += float(m.group(1))
        elif x.startswith(SUBIR):
            fim_servicos = next((u for u, y in linhas[i + 1:] if PREPARACAO.match(y) or GATE.match(y)), None)
            if fim_servicos is not None:
                out["servicos"] += max(0.0, fim_servicos - t)
        elif PREPARACAO.match(x) and not any(PREPARACAO.match(y) for _, y in linhas[:i]):
            fim_prep = next((u for u, y in linhas[i + 1:] if GATE.match(y)), fim)
            if fim_prep is not None:
                out["preparacao"] += max(0.0, fim_prep - t)
        elif x.startswith(APP) and i + 1 < len(linhas):
            out["aplicacao"] += max(0.0, linhas[i + 1][0] - t)
    return out


def logs(url: str, job_id: int, passo: str) -> list[dict]:
    """O log inteiro do passo: a API devolve 5000 linhas por vez."""
    out: list[dict] = []
    while True:
        parte = api(url, f"/api/jobs/{job_id}/logs?step={urllib.parse.quote(passo)}&after={out[-1]['id'] if out else 0}")
        out += parte
        if len(parte) < 5000:
            return out


def medir_job(url: str, job_id: int) -> dict:
    d = api(url, f"/api/jobs/{job_id}")
    job = d.get("job") or {}
    res = {"job": job_id, "repo": job.get("repo"), "status": job.get("status"), "total": 0.0, "passos": 0,
           **{f: 0.0 for f in FASES}, "por_passo": {}}
    for t in d.get("tasks") or []:
        inicio, fim = hora(t.get("claimed_at")), hora(t.get("finished_at"))
        if inicio is None or fim is None or fim <= inicio:
            continue
        eventos = logs(url, job_id, t["key"])
        f = fases(inicio, fim, eventos)
        res["total"] += fim - inicio
        res["passos"] += 1
        passo = res["por_passo"].setdefault(t["step"], {"total": 0.0, "ambiente": 0.0, "n": 0})
        passo["total"] += fim - inicio
        passo["ambiente"] += sum(f.values())
        passo["n"] += 1
        for k, v in f.items():
            res[k] += v
    res["ambiente"] = sum(res[f] for f in FASES)
    return res


def resumo(medidas: list[dict]) -> dict:
    total = sum(m["total"] for m in medidas)
    soma = {f: sum(m[f] for m in medidas) for f in FASES}
    ambiente = sum(soma.values())
    por_passo: dict[str, dict] = {}
    for m in medidas:
        for p, v in m["por_passo"].items():
            a = por_passo.setdefault(p, {"total": 0.0, "ambiente": 0.0, "n": 0})
            for k in a:
                a[k] += v[k]
    return {"jobs": len(medidas), "horas": round(total / 3600, 2), "ambiente_horas": round(ambiente / 3600, 2),
            "fracao_ambiente": round(ambiente / total, 3) if total else None,
            "fases_horas": {f: round(v / 3600, 2) for f, v in soma.items()},
            "por_passo": {p: {"n": v["n"], "min_medio": round(v["total"] / v["n"] / 60, 1),
                              "ambiente_min_medio": round(v["ambiente"] / v["n"] / 60, 1)} for p, v in sorted(por_passo.items())},
            "por_job_min_medio": round(total / len(medidas) / 60, 1) if medidas else None,
            "ambiente_por_job_min_medio": round(ambiente / len(medidas) / 60, 1) if medidas else None}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--url", default=os.environ.get("VVBUILDER_URL", "http://localhost:8090"))
    ap.add_argument("--jobs", type=int, default=50, help="quantos jobs terminados, dos mais novos (padrão 50)")
    ap.add_argument("--repo", default="")
    ap.add_argument("--json", action="store_true", help="o resumo e cada job em JSON")
    a = ap.parse_args(argv)
    status = "delivered,done,gates_failed,failed,rejected,awaiting_approval,released"
    ids, pagina = [], 0
    while len(ids) < a.jobs:
        q = urllib.parse.urlencode({"page": pagina, "size": 50, "status": status, "repo": a.repo})
        rows = api(a.url, f"/api/jobs/page?{q}").get("rows") or []
        if not rows:
            break
        ids += [r["id"] for r in rows]
        pagina += 1
    medidas = []
    for i in ids[:a.jobs]:
        try:
            medidas.append(medir_job(a.url, i))
        except Exception as e:  # um job que sumiu ou não abre não derruba a medida
            print(f"job {i}: {e}", file=sys.stderr)
    r = resumo(medidas)
    if a.json:
        print(json.dumps({"resumo": r, "jobs": medidas}, ensure_ascii=False, indent=2))
        return 0
    print(f"{r['jobs']} jobs, {r['horas']} h de passos; ambiente {r['ambiente_horas']} h "
          f"({(r['fracao_ambiente'] or 0) * 100:.0f}%), {r['ambiente_por_job_min_medio']} de {r['por_job_min_medio']} min por job")
    for f, h in r["fases_horas"].items():
        print(f"  {f:<11} {h:>7} h")
    for p, v in r["por_passo"].items():
        print(f"  passo {p:<9} {v['n']:>4} × {v['min_medio']:>6} min, ambiente {v['ambiente_min_medio']} min")
    return 0


if __name__ == "__main__":
    sys.exit(main())
