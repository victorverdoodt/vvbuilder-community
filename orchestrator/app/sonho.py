"""O sonho: de tempos em tempos, a memória e os fatos se consolidam, sem LLM e em sombra.

A memória do repositório (memory.py) e os fatos do projeto (fatos.py) crescem por acréscimo: cada job escreve o que viu,
com a chave do texto exato. O mesmo achado do Revisor dito com outras palavras, o mesmo fato do ambiente visto de outro
jeito e o mesmo fato do projeto reescrito por outro item viram entradas separadas, e o bloco do prompt, que tem teto,
gasta espaço com repetição. O sonho é a passada que junta isso, como a consolidação da memória no sono (e como o
"sleep-time compute" dos agentes): fora do caminho do job, com o registro inteiro à vista.

Determinístico. Duas entradas são o mesmo quando:

    as palavras (4 letras ou mais) se parecem   Jaccard ≥ LIMIAR
    e os números e identificadores são iguais   o conjunto dos termos com dígito, de qualquer tamanho ("0x80048564",
                                                "net10", "v2", "10") é o mesmo: "...0x80048564" nunca se junta com "...65"

O que ele propõe, por escopo (repo:<dono/r> ou projeto:<id>):

    fundir     memória (revisor, ambiente) e fatos vigentes, em estrela (sem cadeia): fica a de mais jobs (na memória) ou
               a medida (nos fatos), a outra é encerrada como substituída por ela, e a contagem soma
    encerrar   falha de gate ou achado do Revisor visto uma vez só e parado há mais de VELHA_DIAS: nunca vai ao prompt
               (o bloco pede dois jobs) e só ocupa a lista do painel
    conflito   fato vigente parecido com um que caiu depois dele: não muda nada, aponta para alguém medir de novo

As convenções e as recusas são da equipe e o sonho não toca nelas; as falhas de gate têm uma chave por gate e não se
juntam. Em sombra: grava em sonho_sombra o que faria e quantos caracteres o bloco elegível tem antes e depois; nada muda
no registro. Roda quando o escopo teve JOBS_MIN jobs encerrados desde o último sonho, ou HORAS_MIN horas com algum job
novo. GET /api/esteira/sonho lista o último de cada escopo; ?escopo= o histórico de um.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

from fastapi import APIRouter

from . import db

router = APIRouter()

SCHEMA = """
CREATE TABLE IF NOT EXISTS sonho_sombra (
  id serial PRIMARY KEY,
  escopo text NOT NULL,
  em timestamptz NOT NULL DEFAULT now(),
  propostas jsonb NOT NULL DEFAULT '[]',
  chars_antes int NOT NULL DEFAULT 0,
  chars_depois int NOT NULL DEFAULT 0,
  jobs_desde int NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS sonho_sombra_escopo ON sonho_sombra (escopo, id);
"""

LIMIAR = 0.6        # Jaccard das palavras para contar como a mesma entrada
VELHA_DIAS = 30     # achado ou falha de gate vista uma vez e parada há mais que isso: encerrar
JOBS_MIN = 10       # jobs encerrados no escopo desde o último sonho
HORAS_MIN = 24      # ou tanto tempo, com ao menos um job novo
TICK_S = 3600.0
FUNDIVEIS = ("revisor", "ambiente")
_PALAVRA = re.compile(r"[a-zà-ú0-9_]{4,}", re.I)
# Os números e identificadores com dígito, de qualquer tamanho ("v2", "10", "net8", "0x80048564"): têm de ser os mesmos.
_COM_DIGITO = re.compile(r"[\wà-ú.]*\d[\wà-ú.]*", re.I)
_FIM = ("delivered", "awaiting_production", "released", "release_failed", "release_rejected", "gates_failed", "rejected", "failed")


def init() -> None:
    db.script(SCHEMA)
    from . import replicas
    replicas.leader_loop("sonho", tick, TICK_S)


def palavras(texto: str) -> set[str]:
    return {w.lower() for w in _PALAVRA.findall(texto or "")}


def mesma(a: str, b: str, limiar: float = LIMIAR) -> bool:
    pa, pb = palavras(a), palavras(b)
    if not pa or not pb:
        return False
    if {w.lower().strip(".") for w in _COM_DIGITO.findall(a)} != {w.lower().strip(".") for w in _COM_DIGITO.findall(b)}:
        return False
    return len(pa & pb) / len(pa | pb) >= limiar


def _grupos(rows: list[dict], chave: Any, texto: str = "text") -> list[list[dict]]:
    """Os grupos em estrela: na ordem de `chave` (o que deve ficar primeiro), cada entrada entra no primeiro grupo cujo
    representante ela casa, ou abre um. Sem cadeia (A~B e B~C não juntam A e C) e determinístico; o representante é o
    primeiro do grupo, o que fica."""
    grupos: list[list[dict]] = []
    for r in sorted(rows, key=chave):
        for g in grupos:
            if mesma(g[0][texto], r[texto]):
                g.append(r)
                break
        else:
            grupos.append([r])
    return [g for g in grupos if len(g) > 1]


def propostas_memoria(rows: Iterable[dict]) -> list[dict]:
    """rows: as entradas vigentes do repositório (id, kind, text, count, dias = dias desde a última vez)."""
    rows = [r for r in rows if r.get("valid_to") is None]
    out: list[dict] = []
    fundidas: set[int] = set()
    for kind in FUNDIVEIS:
        for g in _grupos([r for r in rows if r["kind"] == kind], lambda r: (-r["count"], r["id"])):
            fica = g[0]
            fundidas |= {r["id"] for r in g}
            out.append({"acao": "fundir", "kind": kind, "fica": fica["id"], "saem": sorted(r["id"] for r in g[1:]),
                        "count": sum(r["count"] for r in g), "texto": fica["text"][:160]})
    for r in rows:
        if r["id"] in fundidas:  # a fusão já decide dela
            continue
        if r["kind"] in ("gate", "revisor") and r["count"] < 2 and float(r.get("dias") or 0) > VELHA_DIAS:
            out.append({"acao": "encerrar", "kind": r["kind"], "id": r["id"], "dias": round(float(r["dias"])), "texto": r["text"][:160]})
    return out


def propostas_fatos(rows: Iterable[dict]) -> list[dict]:
    """rows: os fatos do projeto (id, texto, medido, caiu, fonte)."""
    rows = list(rows)
    vivos = [r for r in rows if not r["caiu"]]
    out: list[dict] = []
    for g in _grupos(vivos, lambda r: (not r["medido"], not r.get("fonte"), r["id"]), "texto"):
        fica = g[0]
        out.append({"acao": "fundir", "kind": "fato", "fica": fica["id"], "saem": sorted(r["id"] for r in g[1:]),
                    "medido": any(r["medido"] for r in g), "texto": fica["texto"][:160]})
    for v in vivos:
        # Só o que caiu depois do vivo: o vivo mais novo que o caído é a remedição dele ("X=3" caiu, "X=4" vale).
        for c in (r for r in rows if r["caiu"] and r["id"] > v["id"]):
            if mesma(v["texto"], c["texto"]):
                out.append({"acao": "conflito", "kind": "fato", "id": v["id"], "caiu": c["id"], "texto": v["texto"][:160]})
    return out


def chars(rows: Iterable[dict], propostas: list[dict], texto: str = "text") -> tuple[int, int]:
    """Os caracteres das entradas antes e depois das propostas (as que saem e as encerradas deixam de contar)."""
    rows = list(rows)
    fora = {i for p in propostas if p["acao"] == "fundir" for i in p["saem"]} | {p["id"] for p in propostas if p["acao"] == "encerrar"}
    antes = sum(len(r[texto] or "") for r in rows)
    return antes, antes - sum(len(r[texto] or "") for r in rows if r["id"] in fora)


# ------------------------------------------------------------------ banco

def _ultimo(escopo: str) -> dict | None:
    return db.one("SELECT em FROM sonho_sombra WHERE escopo = %s ORDER BY id DESC LIMIT 1", escopo)


def _jobs_desde(filtro: str, valor: Any, desde: Any) -> dict:
    return db.one(f"""SELECT count(*) AS n, extract(epoch FROM now() - %s::timestamptz) / 3600 AS horas
                      FROM jobs WHERE {filtro} AND status = ANY(%s) AND (%s::timestamptz IS NULL OR updated_at > %s::timestamptz)""",
                  desde, valor, list(_FIM), desde, desde) or {"n": 0, "horas": None}


def vez(n: int, horas: float | None) -> bool:
    """Sonha com JOBS_MIN jobs novos, ou com HORAS_MIN horas e algum job novo (o primeiro sonho: com qualquer job)."""
    return n >= JOBS_MIN or (n > 0 and (horas is None or horas >= HORAS_MIN))


def sonhar_repo(repo: str, jobs: int = 0) -> dict:
    rows = db.q("""SELECT id, kind, text, count, valid_to, extract(epoch FROM now() - updated_at) / 86400 AS dias
                   FROM repo_memory WHERE repo = %s AND valid_to IS NULL AND kind <> ALL(%s)""", repo, ["convencao", "recusa"])
    props = propostas_memoria(rows)
    antes, depois = chars(rows, props)
    return _gravar(f"repo:{repo}", props, antes, depois, jobs)


def sonhar_projeto(projeto: int, jobs: int = 0) -> dict:
    rows = db.q("SELECT id, texto, medido, caiu, fonte FROM fatos WHERE projeto = %s", int(projeto))
    props = propostas_fatos(rows)
    antes, depois = chars([r for r in rows if not r["caiu"]], props, "texto")
    return _gravar(f"projeto:{projeto}", props, antes, depois, jobs)


def _gravar(escopo: str, props: list[dict], antes: int, depois: int, jobs: int) -> dict:
    return db.one("""INSERT INTO sonho_sombra (escopo, propostas, chars_antes, chars_depois, jobs_desde)
                     VALUES (%s, %s, %s, %s, %s) RETURNING id, escopo, em, propostas, chars_antes, chars_depois, jobs_desde""",
                  escopo, db.j(props), antes, depois, jobs)


def tick() -> None:
    for r in db.q("SELECT DISTINCT repo FROM repo_memory WHERE valid_to IS NULL"):
        try:
            u = _ultimo(f"repo:{r['repo']}")
            j = _jobs_desde("repo = %s", r["repo"], u["em"] if u else None)
            if vez(int(j["n"] or 0), None if not u else float(j["horas"])):
                sonhar_repo(r["repo"], int(j["n"] or 0))
        except Exception as e:  # noqa: BLE001 - em sombra: um escopo com defeito não para os outros
            db.log("sonho", f"{r['repo']}: {e}", "warn")
    for r in db.q("SELECT DISTINCT projeto FROM fatos"):
        try:
            u = _ultimo(f"projeto:{r['projeto']}")
            j = _jobs_desde("ticket->>'projeto' = %s", str(r["projeto"]), u["em"] if u else None)
            if vez(int(j["n"] or 0), None if not u else float(j["horas"])):
                sonhar_projeto(int(r["projeto"]), int(j["n"] or 0))
        except Exception as e:  # noqa: BLE001
            db.log("sonho", f"projeto {r['projeto']}: {e}", "warn")


@router.get("/api/esteira/sonho")
def api_sonho(escopo: str | None = None, limite: int = 20) -> dict:
    if escopo:
        return {"escopo": escopo, "sonhos": db.q("SELECT * FROM sonho_sombra WHERE escopo = %s ORDER BY id DESC LIMIT %s", escopo, int(limite))}
    rows = db.q("""SELECT DISTINCT ON (escopo) * FROM sonho_sombra ORDER BY escopo, id DESC""")
    return {"sonhos": rows, "limiar": LIMIAR, "velha_dias": VELHA_DIAS, "jobs_min": JOBS_MIN, "horas_min": HORAS_MIN}
