"""Os fatos do projeto (esteira nova fatos_projeto): o que um passo mediu fica para todos os passos e itens seguintes.

O caso é o DW3 (06/11): cada passo começa só com o prompt, e o que o projeto já sabia (o endereço do inventário, a
fórmula do dano, "o jogo não tem flag que trava o Item", "test_modo_jogavel é sensível à carga do PC") só atravessava
de um item para outro pelas notas do gerente. O caderno do item (worker caderno.py) passa de tentativa em tentativa do
mesmo item, em texto livre; as provas parecidas (provas.py) vão só ao Planner. Aqui fica o registro curto do projeto,
com selo: cada fato diz de onde veio e se foi medido, e o que caiu fica marcado como caído, para ninguém medir de novo
nem confiar no que já foi desmentido.

Quem escreve:
- o agente, na seção "## Fatos" do NOTAS.md do caderno (o worker manda o arquivo como artefato "caderno"), uma linha
  por fato: "- MEDIDO (fonte): texto", "- NÃO MEDIDO: texto" ou "- CAIU: texto (por quê)";
- quem acompanha o projeto, pelo POST /api/projetos/{id}/fatos (o gerente com o que mediu fora da esteira);
- o mesmo POST com "caiu": o fato desmentido.

Quem lê: todo passo de agente (plan, code, fix, critique, analyze) de item do projeto, com o bloco antes da parte do job
(graph.before_job), onde o prompt muda pouco entre os passos e o cache do provedor aproveita. O bloco tem teto
(BLOCO_MAX): os fatos do próprio item primeiro, depois os do projeto mais parecidos com o item, os medidos antes dos
não medidos, e as hipóteses que caíram por último.
"""

from __future__ import annotations

import hashlib
import re

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import db, embedding

router = APIRouter()

SCHEMA = """
CREATE TABLE IF NOT EXISTS fatos (
  id serial PRIMARY KEY,
  projeto int NOT NULL,
  item text,
  chave text NOT NULL,
  texto text NOT NULL,
  fonte text NOT NULL DEFAULT '',
  medido boolean NOT NULL DEFAULT false,
  caiu boolean NOT NULL DEFAULT false,
  motivo text NOT NULL DEFAULT '',
  origem text NOT NULL DEFAULT '',
  job_id int,
  autor text NOT NULL DEFAULT '',
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (projeto, chave)
);
"""

TEXTO_MAX = 500
BLOCO_MAX = 6000  # ~1.500 tokens
DO_PROJETO = 12  # fatos de outros itens no bloco, no máximo
CAIDOS = 6
_PALAVRA = re.compile(r"[a-zà-ú0-9_]{4,}", re.I)
# Uma linha da seção "## Fatos" do caderno.
_LINHA = re.compile(r"^\s*[-*]\s*(MEDIDO|N[ÃA]O MEDIDO|CAIU)\b\s*(?:\(([^)]*)\))?\s*[:\-–]\s*(.+?)\s*$", re.I)
_SECAO = re.compile(r"^#{1,6}\s*fatos\b", re.I)


def init() -> None:
    db.script(SCHEMA)


def _limpo(texto: str) -> str:
    return " ".join(str(texto).split())[:TEXTO_MAX]


def chave(texto: str) -> str:
    """O mesmo fato escrito de novo (outra rodada, outro item) não duplica: caixa, espaços e pontuação não contam."""
    base = " ".join(w.lower() for w in _PALAVRA.findall(texto)) or texto.strip().lower()
    return hashlib.sha1(base.encode()).hexdigest()[:20]


def do_caderno(conteudo: str) -> list[dict]:
    """Os fatos da seção "## Fatos" do NOTAS.md. Fora dela, o caderno é texto livre e nada vira fato."""
    fatos, dentro = [], False
    for linha in (conteudo or "").splitlines():
        if linha.lstrip().startswith("#"):
            dentro = bool(_SECAO.match(linha.strip()))
            continue
        if not dentro or not (m := _LINHA.match(linha)):
            continue
        selo, fonte, texto = m.group(1).upper(), _limpo(m.group(2) or ""), m.group(3)
        caiu = selo == "CAIU"
        motivo = ""
        if caiu and (mm := re.match(r"^(.*?)\s*\(([^()]*)\)\s*$", texto)):
            texto, motivo = mm.group(1), mm.group(2)
        fatos.append({"texto": _limpo(texto), "fonte": fonte, "medido": selo == "MEDIDO", "caiu": caiu, "motivo": _limpo(motivo)})
    return [f for f in fatos if f["texto"]]


def gravar(projeto: int, item: str | None, fato: dict, origem: str, job_id: int | None = None, autor: str = "") -> dict:
    """Grava ou atualiza o fato. O que caiu não volta a valer por uma linha nova sem selo de medido: só um MEDIDO o revive."""
    texto = _limpo(fato["texto"])
    k = chave(texto)
    caiu, medido = bool(fato.get("caiu")), bool(fato.get("medido"))
    row = db.one("""INSERT INTO fatos (projeto, item, chave, texto, fonte, medido, caiu, motivo, origem, job_id, autor)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (projeto, chave) DO UPDATE SET
                      texto = EXCLUDED.texto,
                      fonte = CASE WHEN EXCLUDED.fonte <> '' THEN EXCLUDED.fonte ELSE fatos.fonte END,
                      medido = fatos.medido OR EXCLUDED.medido,
                      caiu = CASE WHEN EXCLUDED.caiu THEN true WHEN EXCLUDED.medido THEN false ELSE fatos.caiu END,
                      motivo = CASE WHEN EXCLUDED.caiu THEN EXCLUDED.motivo ELSE fatos.motivo END,
                      job_id = coalesce(EXCLUDED.job_id, fatos.job_id), updated_at = now()
                    RETURNING *""",
                 int(projeto), None if item in (None, "") else str(item), k, texto, _limpo(fato.get("fonte") or ""),
                 medido, caiu, _limpo(fato.get("motivo") or ""), origem, job_id, _limpo(autor)[:120])
    return row


def do_artefato(job_id: int, kind: str, conteudo: str) -> int:
    """O caderno que o worker mandou: os fatos dele vão para o registro do projeto, se a flag estiver ligada no projeto
    do job. Nunca derruba o envio do artefato; devolve quantos fatos entraram."""
    if kind != "caderno":
        return 0
    try:
        from . import esteira_nova
        t = (db.one("SELECT ticket FROM jobs WHERE id = %s", int(job_id)) or {}).get("ticket") or {}
        if t.get("kind") != "projeto" or not esteira_nova.ligada(t, "fatos_projeto"):
            return 0
        fatos = do_caderno(conteudo)
        item = t.get("caderno") or t.get("item")
        for f in fatos:
            gravar(int(t["projeto"]), item, f, "caderno", int(job_id))
        if fatos:
            db.event(int(job_id), "info", f"Fatos do projeto: {len(fatos)} fato(s) do caderno do item {item} no registro.", None)
        return len(fatos)
    except Exception as e:  # noqa: BLE001 - o registro ajuda, não decide nada
        db.log("projetos", f"job #{job_id}: os fatos do caderno não entraram no registro: {e}", "warn")
        return 0


def _pontos(consulta: str, fatos: list[dict]) -> dict[int, float]:
    termos = {w.lower() for w in _PALAVRA.findall(consulta)}
    pontos = {f["id"]: len(termos & {w.lower() for w in _PALAVRA.findall(f["texto"])}) / max(1, len(termos)) for f in fatos}
    if fatos and (vetores := embedding.embed([consulta, *(f["texto"] for f in fatos)])):
        from .provas import _cos
        for f, v in zip(fatos, vetores[1:]):
            pontos[f["id"]] = 0.5 * pontos[f["id"]] + 0.5 * max(0.0, _cos(vetores[0], v))
    return pontos


def _linha(f: dict) -> str:
    if f["caiu"]:
        return f"- CAIU: {f['texto']}" + (f" ({f['motivo']})" if f.get("motivo") else "")
    selo = "MEDIDO" + (f" ({f['fonte']})" if f.get("fonte") else "") if f["medido"] else "NÃO MEDIDO" + (f" ({f['fonte']})" if f.get("fonte") else "")
    return f"- {selo}: {f['texto']}" + ("" if f.get("item") in (None, "") else f" [item {f['item']}]")


def escolher(projeto: int, item: dict) -> list[dict]:
    """Os fatos que entram no prompt do item: todos os dele, os do projeto mais parecidos e as hipóteses que caíram."""
    todos = db.q("SELECT * FROM fatos WHERE projeto = %s ORDER BY updated_at DESC LIMIT 500", int(projeto))
    if not todos:
        return []
    proprio = str(item.get("id")) if item.get("id") is not None else None
    meus = [f for f in todos if f["item"] == proprio]
    outros = [f for f in todos if f["item"] != proprio]
    consulta = f"{item.get('titulo') or ''}\n{item.get('criterio') or ''}\n{item.get('descricao') or ''}"
    pontos = _pontos(consulta, outros)
    # Os fatos sem item (do projeto inteiro, como a infraestrutura) entram com um pouco de vantagem.
    for f in outros:
        if f["item"] is None:
            pontos[f["id"]] = pontos[f["id"]] + 0.15
    vivos = sorted((f for f in outros if not f["caiu"] and pontos[f["id"]] > 0.1), key=lambda f: (-f["medido"], -pontos[f["id"]]))
    caidos = sorted((f for f in outros if f["caiu"] and pontos[f["id"]] > 0.1), key=lambda f: -pontos[f["id"]])
    meus = sorted(meus, key=lambda f: (f["caiu"], not f["medido"]))
    return meus + vivos[:DO_PROJETO] + caidos[:CAIDOS]


def bloco(projeto: int, item: dict) -> tuple[str, int]:
    """A seção do prompt e quantos fatos entraram; ("", 0) sem fato."""
    fatos = escolher(projeto, item)
    if not fatos:
        return "", 0
    cab = ["## Fatos do projeto",
           "", "O que este projeto já mediu ou descartou, com a fonte. MEDIDO vale como ponto de partida: não meça de novo, a "
           "não ser que o seu resultado o desminta. NÃO MEDIDO é hipótese. CAIU já foi testado e não vale: não siga por aí. "
           "Ao achar algo que vale para os próximos passos, anote na seção \"## Fatos\" do NOTAS.md do caderno, uma linha por "
           "fato: \"- MEDIDO (onde mediu): o fato\", \"- NÃO MEDIDO: o fato\" ou \"- CAIU: o fato (por quê)\".", ""]
    linhas, usados, tamanho = [], 0, len("\n".join(cab))
    for f in fatos:
        linha = _linha(f)
        if tamanho + len(linha) + 1 > BLOCO_MAX:
            break
        linhas.append(linha)
        tamanho += len(linha) + 1
        usados += 1
    return "\n".join(cab + linhas), usados


def com_fatos(job: dict, ticket: dict, key: str, extra: dict) -> dict:
    """O bloco dos fatos antes da parte do job no prompt do passo."""
    from . import graph, regua
    try:
        texto, n = bloco(int(ticket["projeto"]), regua.item_do_job(ticket) or {"id": ticket.get("caderno") or ticket.get("item")})
    except Exception as e:  # noqa: BLE001 - os fatos ajudam, mas não seguram o passo
        db.log("projetos", f"job #{job['id']}: os fatos do projeto não foram consultados: {e}", "warn")
        return extra
    if not texto:
        return extra
    db.event(job["id"], "info", f"{key}: {n} fato(s) do projeto no prompt.", key)
    return {**extra, "prompt": graph.before_job(extra["prompt"], texto)}


class Fato(BaseModel):
    texto: str = Field(min_length=1, max_length=2000)
    item: str | None = Field(default=None, max_length=40)
    fonte: str = Field(default="", max_length=500)
    medido: bool = False
    caiu: bool = False
    motivo: str = Field(default="", max_length=500)
    by: str = Field(default="api", max_length=120)


@router.get("/api/projetos/{projeto_id}/fatos")
def listar(projeto_id: int, item: str | None = None):
    if db.one("SELECT id FROM projetos WHERE id = %s", projeto_id) is None:
        raise HTTPException(404)
    if item is not None:
        return db.q("SELECT * FROM fatos WHERE projeto = %s AND (item = %s OR item IS NULL) ORDER BY id", projeto_id, item)
    return db.q("SELECT * FROM fatos WHERE projeto = %s ORDER BY id", projeto_id)


@router.post("/api/projetos/{projeto_id}/fatos")
def novo(projeto_id: int, body: Fato):
    """Um fato de quem acompanha o projeto: o que mediu fora da esteira, ou o fato que caiu (caiu: true, com o motivo)."""
    if db.one("SELECT id FROM projetos WHERE id = %s", projeto_id) is None:
        raise HTTPException(404)
    if not body.texto.strip():
        raise HTTPException(400, "O fato está vazio.")
    if body.medido and body.caiu:
        raise HTTPException(400, "Um fato não pode estar medido e caído ao mesmo tempo.")
    if body.medido and not body.fonte.strip():
        raise HTTPException(400, "Fato medido precisa da fonte (onde e como foi medido).")
    row = gravar(projeto_id, body.item, body.model_dump(), "api", None, body.by)
    return {"ok": True, "id": row["id"]}
