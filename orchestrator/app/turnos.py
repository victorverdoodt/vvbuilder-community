"""A taxonomia dos turnos (revisão de arquitetura do núcleo, passo 3 e seção 4.1): em que o agente gasta cada chamada de
ferramenta, por passo, sobre o que o registro já guarda (agent_runs.data.events). Custa US$ 0 e diz qual alavanca puxar
por tipo, em vez de só multiplicar o teto de turnos.

    leitura_citada  ler um arquivo que o prompt já citava (o contexto poderia ter trazido)
    leitura         ler outro arquivo
    busca           grep, glob, ls, find: achar onde está
    edicao          mudar um arquivo (ferramenta de edição, sed -i, >, tee, patch)
    verificacao     teste, build, lint, typecheck
    espera          sleep, wait, watch, tail -f: esperar um comando longo (a receita "esperar" troca a sondagem por uma
                    chamada que volta quando o comando termina)
    repeticao       a mesma chamada, com a mesma entrada, sem nenhuma edição desde a anterior (a guarda em círculo)
    outro           o resto

E o sinal de progresso, em sombra, só no code e no fix (os passos que editam): a cauda de cada execução (as chamadas
depois da última edição, fora a verificação). Na execução que bateu
no teto de turnos, a cauda longa é o que parar por falta de progresso pouparia; a curta diz que o teto cortou um agente
que ainda editava. É o complemento do teto que o juiz (passo 5) pesa.

    GET /api/esteira/turnos?repo=dono/r&dias=30
"""

from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any, Iterable

from fastapi import APIRouter

from . import db, forja, passagem, registro, teto_turnos
from .contexto import blocos

router = APIRouter()

TIPOS = ("leitura_citada", "leitura", "busca", "edicao", "verificacao", "espera", "repeticao", "outro")
EXECUCOES = 1500
ESPERA_PORTAO = 0.05   # a fração de espera no passo acima da qual a receita "esperar" vale o portão (plano, passo 3)
# Os passos em que progresso é editar: no plan e no critique o agente não edita, e toda execução seria "sem progresso".
PASSOS_QUE_EDITAM = ("code", "fix")
CAUDA_MIN = 5          # chamadas sem edição (fora a verificação) no fim de uma execução que bateu no teto para contar como sem progresso

BUSCA = {"Glob", "glob", "Grep", "grep", "LS", "ls", "list", "search_file_content", "list_directory"}
BUSCA_SHELL = re.compile(r"^(rg|grep|find|ls|tree|fd)\b")
ESPERA_NOMES = {"BashOutput", "check_output", "wait"}
ESPERA_SHELL = re.compile(r"(^|[;&|]\s*)(sleep|wait|watch)\b|\btail\s+-[fF]\b")
VERIFICACAO = re.compile(
    r"\b(pytest|unittest|jest|vitest|mocha|playwright|tsc|eslint|ruff|mypy|flake8|"
    r"(npm|yarn|pnpm|bun)\s+(run\s+)?(test|build|lint|typecheck|verify|check|qa)|"
    r"(go|cargo|dotnet|mix|deno)\s+(test|build|check)|make\s+(test|check|build)?|gradle\w*|mvn|ctest)\b")
CAMPOS_ARQUIVO = ("file_path", "path", "filePath", "absolute_path", "file")


def _entrada(e: dict) -> Any:
    v = e.get("input")
    if isinstance(v, str) and v.lstrip().startswith("{"):
        try:
            return json.loads(v)
        except ValueError:
            return v
    return v


def _arquivo(entrada: Any) -> str | None:
    if isinstance(entrada, dict):
        for k in CAMPOS_ARQUIVO:
            if isinstance(entrada.get(k), str):
                return entrada[k].removeprefix("./")
    return None


def tipo(e: dict, citados: set[str], vistos: set[str]) -> str:
    """O tipo da chamada (tool_use). `vistos` guarda as chamadas desde a última edição e é atualizado: a repetição é a
    mesma chamada sem nenhuma edição entre as duas (rodar os testes de novo depois de editar é progresso), e a espera
    repetida continua espera (a sondagem é o caso típico)."""
    nome = str(e.get("name") or "")
    entrada = _entrada(e)
    chave = f"{nome}\x00{json.dumps(entrada, sort_keys=True, default=str)}"
    shell = nome.lower() in forja.SHELL or nome in passagem.SHELL
    cmd = str(forja._comando(entrada) or "").strip() if shell else ""
    if passagem.classe(e) == "edicao":
        vistos.clear()
        return "edicao"
    if nome in ESPERA_NOMES or (cmd and ESPERA_SHELL.search(cmd)):
        return "espera"
    repetida = chave in vistos
    vistos.add(chave)
    if repetida:
        return "repeticao"
    if cmd and VERIFICACAO.search(cmd):
        return "verificacao"
    if nome in BUSCA or (cmd and BUSCA_SHELL.match(cmd)):
        return "busca"
    if passagem.classe(e) == "leitura":
        alvo = _arquivo(entrada) or next(iter(blocos.caminhos(cmd)), None)
        return "leitura_citada" if alvo and blocos._casa(alvo, citados) else "leitura"
    return "outro"


def classificar(events: Iterable[Any] | None, prompt: str | None = None) -> dict[str, Any]:
    """Uma execução: quantas chamadas de cada tipo e a cauda, as chamadas depois da última edição que não são
    verificação (testar e buildar depois de editar é legítimo), com a composição dela por tipo."""
    citados = blocos.caminhos(prompt or "")
    vistos: set[str] = set()
    tipos = [tipo(e, citados, vistos) for e in events or [] if isinstance(e, dict) and e.get("kind") == "tool_use"]
    ultima = max((i for i, t in enumerate(tipos) if t == "edicao"), default=-1)
    cauda = Counter(t for t in tipos[ultima + 1:] if t != "verificacao")
    return {"tipos": Counter(tipos), "chamadas": len(tipos), "cauda": sum(cauda.values()), "cauda_tipos": cauda,
            "editou": ultima >= 0}


def observar_execucao(step: str | None, events: Iterable[Any] | None, prompt: str | None) -> None:
    """A projeção no registro (registro.py): por passo, as chamadas de cada tipo (alvo turno_tipo, opção = o tipo) e, nos
    passos que editam, a cauda (alvo cauda)."""
    passo = str(step or "?").split("-", 1)[0]
    c = classificar(events, prompt)
    if not c["chamadas"]:
        return
    for t in TIPOS:
        registro.observar("turno_tipo", [passo], c["tipos"][t], opcao=t)
    if passo in PASSOS_QUE_EDITAM:
        registro.observar("cauda", [passo], c["cauda"])


def agregar(execucoes: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Por passo: as chamadas de cada tipo (total e fração), a receita "esperar" no portão e o sinal de progresso nas
    execuções que bateram no teto."""
    passos: dict[str, dict[str, Any]] = {}
    for x in execucoes:
        p = passos.setdefault(x["passo"], {"execucoes": 0, "chamadas": 0, "tipos": Counter(), "teto": 0,
                                           "teto_sem_progresso": 0, "caudas_teto": [], "cauda_tipos": Counter()})
        c = classificar(x.get("events"), x.get("prompt"))
        p["execucoes"] += 1
        p["chamadas"] += c["chamadas"]
        p["tipos"].update(c["tipos"])
        if x.get("teto") and x["passo"] in PASSOS_QUE_EDITAM:
            p["teto"] += 1
            p["caudas_teto"].append(c["cauda"])
            p["cauda_tipos"].update(c["cauda_tipos"])
            p["teto_sem_progresso"] += c["cauda"] >= CAUDA_MIN
    out = {}
    for passo, p in sorted(passos.items()):
        n = p["chamadas"] or 1
        caudas = sorted(p.pop("caudas_teto"))
        out[passo] = {"execucoes": p["execucoes"], "chamadas": p["chamadas"],
                      "tipos": {t: {"n": p["tipos"][t], "fracao": round(p["tipos"][t] / n, 3)} for t in TIPOS},
                      "esperar": p["tipos"]["espera"] / n > ESPERA_PORTAO,
                      "progresso": {"teto": p["teto"], "sem_progresso": p["teto_sem_progresso"],
                                    "cauda_p50": caudas[len(caudas) // 2] if caudas else None,
                                    "cauda_tipos": dict(p["cauda_tipos"]),
                                    "chamadas_poupadas": sum(max(0, c - CAUDA_MIN) for c in caudas)}
                      if passo in PASSOS_QUE_EDITAM else None}
    return out


def execucoes(repo: str | None, dias: int, limite: int = EXECUCOES) -> list[dict[str, Any]]:
    rows = db.q("""
        SELECT r.step, r.data->'events' AS events, r.data->>'prompt' AS prompt, t.error
        FROM agent_runs r JOIN jobs j ON j.id = r.job_id LEFT JOIN tasks t ON t.id = r.task_id
        WHERE r.created_at > now() - make_interval(days => %s) AND (%s::text IS NULL OR j.repo = %s)
          AND jsonb_typeof(r.data->'events') = 'array'
        ORDER BY r.id DESC LIMIT %s""", dias, repo, repo, limite)
    return [{"passo": str(r["step"] or "?").split("-")[0], "events": r["events"], "prompt": r["prompt"],
             "teto": teto_turnos.e_teto(r["error"])} for r in rows]


@router.get("/api/esteira/turnos")
def api_turnos(repo: str | None = None, dias: int = 30) -> dict[str, Any]:
    dias = max(1, min(dias, 180))
    return {"repo": repo, "dias": dias, "passos": agregar(execucoes(repo, dias))}
