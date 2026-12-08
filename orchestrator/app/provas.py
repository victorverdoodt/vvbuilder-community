"""A memória entre itens (esteira nova memoria_itens): como o projeto já provou critérios parecidos.

O caso é o DW3 (04/11): o item 35 já comparava as telas das duas instâncias, e o 62, que precisava da mesma prova, não
reaproveitou nada; a técnica saiu de novo do zero, em várias rodadas. Os "jobs parecidos" (memory.similar_block) olham
a issue do repositório inteiro e dizem o que mudou; aqui o índice é das provas aprovadas do projeto: cada item que entra
grava o critério, os arquivos que provam (os testes, as ferramentas, as evidências e os cenários do diff), o mapeamento
da auditoria (frase -> campo -> arquivo) e o resumo do Revisor. O plano e o discover do item novo recebem as provas mais
parecidas com o título e o critério dele (palavras em comum e, com o modelo local, o sentido).

O índice nasce sozinho: na primeira consulta de um projeto, os itens já feitos que ainda não estão nele entram.
"""

from __future__ import annotations

import math
import re

from fastapi import APIRouter, HTTPException

from . import db, embedding

router = APIRouter()

SCHEMA = """
CREATE TABLE IF NOT EXISTS provas (
  projeto int NOT NULL,
  item text NOT NULL,
  job_id int NOT NULL,
  titulo text NOT NULL,
  criterio text NOT NULL DEFAULT '',
  arquivos jsonb NOT NULL DEFAULT '[]',
  como text NOT NULL DEFAULT '',
  pr text,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (projeto, item, job_id)
);
"""

# O que, no diff do item, é a prova: o teste, a ferramenta que grava a evidência, a evidência e o cenário.
PROVA = re.compile(r"(^|/)(tests?|spec|e2e|tools?|scripts?|evidencias?|cenarios?|flows?|smoke)(/|$)|(^|/)test_|_test\.|\.spec\.|smoke", re.I)
MAX = 3
BLOCO_MAX = 3500
_PALAVRA = re.compile(r"[a-zà-ú0-9_]{4,}", re.I)


def init() -> None:
    db.script(SCHEMA)


def montar(item: dict, job: dict) -> dict:
    """A prova do item pelo job que entrou."""
    r = job.get("result") or {}
    arquivos = [a for a in ((r.get("evidence") or {}).get("files") or []) if PROVA.search(str(a))][:20]
    partes = []
    if (a := r.get("auditoria") or {}).get("summary"):
        partes.append(f"Auditoria: {a['summary']}")
    if (c := r.get("critique") or {}).get("summary"):
        partes.append(f"Revisor: {c['summary']}")
    if linhas := (r.get("testes_criterio") or {}).get("linhas"):
        partes.append("Testes do critério: " + "; ".join(f"{l.get('teste')} ({l.get('fonte')})" for l in linhas[:6]))
    if not partes and (s := (r.get("code") or {}).get("summary")):
        partes.append(f"Coder: {s}")
    return {"item": str(item["id"]), "job_id": int(job["id"]), "titulo": str(item.get("titulo") or job.get("title") or "")[:300],
            "criterio": str(item.get("criterio") or "")[:1500], "arquivos": arquivos,
            "como": " ".join(" ".join(str(p).split()) for p in partes)[:1500], "pr": (r.get("delivery") or {}).get("pr_url")}


def registrar(projeto: int, item: dict) -> dict | None:
    """Grava a prova do item que entrou. Nunca derruba o tick: o erro vai para o log do projeto."""
    if not item.get("job_id"):
        return None
    try:
        job = db.one("SELECT id, title, result FROM jobs WHERE id = %s", int(item["job_id"]))
        if job is None:
            return None
        p = montar(item, job)
        db.q("""INSERT INTO provas (projeto, item, job_id, titulo, criterio, arquivos, como, pr) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (projeto, item, job_id) DO UPDATE SET titulo = EXCLUDED.titulo, criterio = EXCLUDED.criterio,
                  arquivos = EXCLUDED.arquivos, como = EXCLUDED.como, pr = EXCLUDED.pr""",
             int(projeto), p["item"], p["job_id"], p["titulo"], p["criterio"], db.j(p["arquivos"]), p["como"], p["pr"])
        return p
    except Exception as e:  # noqa: BLE001 - a memória ajuda, não decide nada
        db.log("projetos", f"projeto #{projeto}: a prova do item {item.get('id')} não entrou na memória: {e}", "warn")
        return None


def _completar(projeto: int) -> None:
    """Os itens feitos do projeto que ainda não estão no índice (o projeto que ligou a flag com itens já entregues)."""
    p = db.one("SELECT itens FROM projetos WHERE id = %s", int(projeto)) or {}
    tem = {(r["item"], r["job_id"]) for r in db.q("SELECT item, job_id FROM provas WHERE projeto = %s", int(projeto))}
    for it in p.get("itens") or []:
        if it.get("status") == "feito" and it.get("job_id") and (str(it["id"]), int(it["job_id"])) not in tem:
            registrar(projeto, it)


def _texto(p: dict) -> str:
    return f"{p['titulo']}\n{p['criterio']}\n{' '.join(p.get('arquivos') or [])}\n{p['como']}"


def _cos(a: list[float], b: list[float]) -> float:
    n = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(x * x for x in b))
    return sum(x * y for x, y in zip(a, b)) / n if n else 0.0


def parecidas(projeto: int, item: dict, n: int = MAX) -> list[dict]:
    """As provas do projeto mais parecidas com o título e o critério do item (fora o próprio item)."""
    _completar(projeto)
    todas = [r for r in db.q("SELECT item, job_id, titulo, criterio, arquivos, como, pr FROM provas WHERE projeto = %s "
                             "ORDER BY created_at DESC LIMIT 200", int(projeto)) if r["item"] != str(item.get("id"))]
    if not todas:
        return []
    consulta = f"{item.get('titulo') or ''}\n{item.get('criterio') or ''}\n{item.get('descricao') or ''}"
    termos = {w.lower() for w in _PALAVRA.findall(consulta)}
    pontos = {id(r): len(termos & {w.lower() for w in _PALAVRA.findall(_texto(r))}) / max(1, len(termos)) for r in todas}
    vetores = embedding.embed([consulta, *(_texto(r) for r in todas)])
    if vetores:
        for r, v in zip(todas, vetores[1:]):
            pontos[id(r)] = 0.5 * pontos[id(r)] + 0.5 * max(0.0, _cos(vetores[0], v))
    escolhidas = sorted((r for r in todas if pontos[id(r)] > 0.1), key=lambda r: -pontos[id(r)])[:n]
    return [{**r, "pontos": round(pontos[id(r)], 3)} for r in escolhidas]


def bloco(projeto: int, item: dict) -> tuple[str, list[str]]:
    """A seção do prompt do Planner e do discover, e os itens que entraram; ("", []) sem nenhuma prova parecida."""
    provas = parecidas(projeto, item)
    if not provas:
        return "", []
    linhas = ["## Como o projeto já provou critérios parecidos",
              "", "Itens deste projeto que já entraram, com o critério e o que o provou. Reaproveite a técnica e as ferramentas "
              "da prova (leia os arquivos antes) em vez de inventar outra; não copie a mudança.", ""]
    for p in provas:
        arq = ", ".join(p.get("arquivos") or []) or "(sem arquivo de prova no diff)"
        linhas.append(f"- Item {p['item']} \"{p['titulo']}\" (job #{p['job_id']}" + (f", {p['pr']}" if p.get("pr") else "") + ")."
                      f" Critério: {p['criterio'][:400]} Prova: {arq}." + (f" {p['como'][:600]}" if p.get("como") else ""))
    texto = "\n".join(linhas)
    return (texto if len(texto) <= BLOCO_MAX else texto[:BLOCO_MAX - 1] + "…"), [p["item"] for p in provas]


@router.get("/api/projetos/{projeto_id}/provas")
def listar(projeto_id: int):
    if db.one("SELECT id FROM projetos WHERE id = %s", projeto_id) is None:
        raise HTTPException(404)
    _completar(projeto_id)
    return db.q("SELECT item, job_id, titulo, criterio, arquivos, como, pr, created_at FROM provas WHERE projeto = %s "
                "ORDER BY created_at", projeto_id)
