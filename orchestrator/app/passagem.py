"""A medida da passagem entre etapas (worker/vvbuilder_worker/passagem.py): o Fixer e o Revisor começam mais rápido e leem
menos com ela? GET /api/metricas/passagem compara, por passo, as execuções com o bloco da passagem no prompt e as sem:

    ate_primeira_edicao_s   do começo da execução à primeira edição de arquivo (mediana; só as execuções que editaram)
    leituras                as leituras de arquivo (Read, Grep, Glob e o cat/sed -n/grep/find do shell), mediana

A execução de antes da passagem não tem a medida pronta: ela é calculada dos eventos guardados (agent_runs.data.events),
com as mesmas regras do worker. Só leitura.
"""

from __future__ import annotations

import json
import re
from statistics import median

from . import db

SHELL = {"Bash", "bash", "shell", "run_shell_command"}
EDICAO = {"Edit", "Write", "MultiEdit", "NotebookEdit", "edit", "write", "patch", "replace", "write_file"}
LEITURA = {"Read", "read", "read_file", "Glob", "glob", "Grep", "grep", "LS", "ls", "list", "view", "search_file_content", "list_directory"}
LEITURA_SHELL = re.compile(r"^(cat|head|tail|less|sed\s+-n|rg|grep|find|ls|tree|wc|nl|awk)\b")
# A escrita pelo shell (as do guarda.py do worker): sed -i, > e tee num arquivo do repositório. Redirecionar para um log,
# para /tmp ou /dev/null não é editar o código (o "make > build.log" contava como primeira edição).
ESCRITA_SHELL = (re.compile(r"\bsed\s+-i\S*\s+(?:(?:-e\s+)?(?:'[^']*'|\"[^\"]*\"|\S+)\s+)+?([\w./@-]+\.\w+)\s*$"),
                 re.compile(r"(?<![0-9&])>>?\s*([\w./@-]+\.\w+)"),
                 re.compile(r"\btee\s+(?:-a\s+)?([\w./@-]+\.\w+)"))
NAO_E_CODIGO = re.compile(r"^(/|\.\./)|\.(log|out|err|tmp)$")


def escreve(cmd: str) -> bool:
    """O comando do shell grava num arquivo do repositório."""
    for seg in re.split(r"&&|\|\||;", cmd):
        for rx in ESCRITA_SHELL:
            if any(not NAO_E_CODIGO.search(m.group(1)) for m in rx.finditer(seg)):
                return True
    return "apply_patch" in cmd or bool(re.search(r"\bpatch\s+-p", cmd))


def classe(e: dict) -> str:
    """leitura, edicao ou outro: a regra da medida, por chamada de ferramenta."""
    nome = str(e.get("name") or "")
    cmd = _comando(e.get("input")).strip() if nome in SHELL else ""
    if nome in EDICAO or (cmd and escreve(cmd)):
        return "edicao"
    if nome in LEITURA or (cmd and LEITURA_SHELL.match(cmd)):
        return "leitura"
    return "outro"


def _comando(raw) -> str:
    try:
        v = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return str(raw or "")
    if isinstance(v, dict):
        c = v.get("command")
        return " ".join(c) if isinstance(c, list) else str(c or "")
    return ""


def medir(events: list, inicio: float | None) -> dict:
    usos = [e for e in events or [] if isinstance(e, dict) and e.get("kind") == "tool_use" and not e.get("parent")]
    t0 = inicio if inicio is not None else (events[0].get("t") if events else None)
    leituras, primeira = 0, None
    for e in usos:
        c = classe(e)
        if c == "edicao" and primeira is None and t0 is not None and e.get("t"):
            primeira = round(float(e["t"]) - float(t0), 1)
        elif c == "leitura":
            leituras += 1
    return {"ate_primeira_edicao_s": primeira, "leituras": leituras, "chamadas": len(usos)}


def _p(valores: list, q: float):
    if not valores:
        return None
    v = sorted(valores)
    return round(float(v[min(len(v) - 1, int(round(q * (len(v) - 1))))]), 1)


def _resumo(medidas: list[dict]) -> dict:
    edicao = [m["ate_primeira_edicao_s"] for m in medidas if m.get("ate_primeira_edicao_s") is not None]
    leituras = [m.get("leituras") or 0 for m in medidas]
    duracao = [m["duracao_s"] for m in medidas if m.get("duracao_s") is not None]
    return {"execucoes": len(medidas), "sem_edicao": len(medidas) - len(edicao),
            "ate_primeira_edicao_s": _p(edicao, 0.5), "ate_primeira_edicao_p90_s": _p(edicao, 0.9),
            "leituras": _p(leituras, 0.5), "leituras_p90": _p(leituras, 0.9),
            "duracao_s": _p(duracao, 0.5), "duracao_p90_s": _p(duracao, 0.9)}


_SQL = """SELECT a.id, a.job_id, a.step, a.agent, extract(epoch FROM a.started_at) AS inicio,
                 extract(epoch FROM a.ended_at - a.started_at) AS duracao, a.data->'passagem' AS p, a.data->'events' AS ev,
                 coalesce((a.data->>'events_truncated')::boolean, false) AS cortado
          FROM agent_runs a JOIN jobs j ON j.id = a.job_id"""


def _medida(r: dict) -> dict:
    """A medida da execução: os eventos guardados mandam (a regra de agora vale para as antigas e as novas); sem eles,
    a que o worker mandou."""
    ev = r["ev"] if isinstance(r["ev"], list) else []
    p = r["p"] if isinstance(r["p"], dict) else {}
    m = medir(ev, float(r["inicio"]) if r["inicio"] is not None else None) if ev else {k: p.get(k) for k in ("ate_primeira_edicao_s", "leituras", "chamadas")}
    return {**m, "duracao_s": round(float(r["duracao"]), 1) if r["duracao"] is not None else None, "com_passagem": bool(p.get("com_passagem")),
            "eventos_cortados": bool(r["cortado"])}


def comparar(dias: int = 14, repo: str | None = None) -> dict:
    rows = db.q(_SQL + """ WHERE a.started_at > now() - make_interval(days => %s) AND (%s::text IS NULL OR j.repo = %s)
                             AND split_part(a.step, '-', 1) IN ('code', 'fix', 'critique')""", dias, repo, repo)
    grupos: dict[str, dict[str, list]] = {}
    for r in rows:
        m = _medida(r)
        passo = str(r["step"] or "").split("-")[0]
        grupos.setdefault(passo, {"com": [], "sem": []})["com" if m["com_passagem"] else "sem"].append(m)
    return {"dias": dias, "repo": repo,
            "passos": {passo: {k: _resumo(v) for k, v in g.items()} for passo, g in sorted(grupos.items())}}


def execucoes(job_id: int) -> list[dict]:
    """Cada execução de agente do job, com a medida e a classe de cada chamada (para conferir a regra contra o log)."""
    out = []
    for r in db.q(_SQL + " WHERE a.job_id = %s ORDER BY a.id", job_id):
        ev = r["ev"] if isinstance(r["ev"], list) else []
        t0 = float(r["inicio"]) if r["inicio"] is not None else None
        chamadas = [{"t_s": round(float(e["t"]) - t0, 1) if t0 is not None and e.get("t") else None, "ferramenta": e.get("name"),
                     "classe": classe(e), "resumo": (_comando(e.get("input")) if str(e.get("name")) in SHELL else str(e.get("input") or ""))[:160]}
                    for e in ev if isinstance(e, dict) and e.get("kind") == "tool_use" and not e.get("parent")]
        out.append({"execucao": r["id"], "passo": r["step"], "agente": r["agent"], **_medida(r), "chamadas": chamadas[:300]})
    return out
