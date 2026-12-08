"""A ficha do item que entrou (esteira nova documentar): o que o dono do DW3 pedia a cada ciclo para o paper ("alguma
imagem nova?", "quanto custou?") sem precisar de agente. Tempo, custo, rodadas e modelos do item, a mídia das evidências
conferida (a assinatura bate, a imagem abre e tem tamanho) e a frase de achado do Revisor. O texto de conclusão e a
consolidação do paper ficam com o dono ou o gerente: a ficha é o material, em /api/projetos/{id}/fichas.
"""

from __future__ import annotations

import base64
import binascii
import re
import struct

from fastapi import APIRouter, HTTPException

from . import db

router = APIRouter()

SCHEMA = """
CREATE TABLE IF NOT EXISTS fichas (
  projeto int NOT NULL,
  item text NOT NULL,
  job_id int NOT NULL,
  dados jsonb NOT NULL,
  texto text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (projeto, item, job_id)
);
"""

# Imagem menor que isso em algum lado não é um quadro (o PNG de 1x1 do upload que quebrou).
LADO_MIN = 16


def init() -> None:
    db.script(SCHEMA)


def conferir_midia(nome: str, kind: str, conteudo: str) -> dict:
    """A mídia de um artefato: tipo, bytes, largura e altura (PNG e GIF), quadros do GIF, e se abre (ok) ou o motivo."""
    if (conteudo or "").startswith("canal:"):
        # A mídia nos anexos do canal (canal.py, fase 5): os bytes vêm de lá.
        from . import canal
        if (achado := canal.resolver(conteudo)) is None:
            return {"nome": nome, "tipo": "", "ok": False, "motivo": "a mídia expirou ou não está nos anexos do canal"}
        conteudo = f"data:{achado[1]};base64," + base64.b64encode(achado[0]).decode()
    cabeca, _, corpo = (conteudo or "").partition(",")
    mime = cabeca.removeprefix("data:").removesuffix(";base64")
    out = {"nome": nome, "tipo": mime, "ok": False}
    if not cabeca.startswith("data:") or not cabeca.endswith(";base64"):
        return {**out, "motivo": "não é data URL em base64"}
    try:
        dados = base64.b64decode(corpo, validate=True)
    except (binascii.Error, ValueError):
        return {**out, "motivo": "base64 quebrado"}
    out["bytes"] = len(dados)
    if mime == "image/png":
        if dados[:8] != b"\x89PNG\r\n\x1a\n" or len(dados) < 24 or dados[12:16] != b"IHDR":
            return {**out, "motivo": "a assinatura não é de PNG"}
        out["largura"], out["altura"] = struct.unpack(">II", dados[16:24])
    elif mime == "image/gif":
        if dados[:6] not in (b"GIF87a", b"GIF89a") or len(dados) < 10:
            return {**out, "motivo": "a assinatura não é de GIF"}
        out["largura"], out["altura"] = struct.unpack("<HH", dados[6:10])
        out["quadros"] = max(1, dados.count(b"\x21\xf9\x04"))
    elif mime in ("video/mp4", "video/webm"):
        if (mime == "video/mp4" and dados[4:8] != b"ftyp") or (mime == "video/webm" and dados[:4] != b"\x1a\x45\xdf\xa3"):
            return {**out, "motivo": "a assinatura não é do vídeo"}
        return {**out, "ok": True}
    else:
        return {**out, "motivo": f"tipo {mime or '?'} fora dos aceitos"}
    if min(out["largura"], out["altura"]) < LADO_MIN:
        return {**out, "motivo": f"{out['largura']}x{out['altura']}: pequena demais para ser um quadro"}
    return {**out, "ok": True}


def achado(result: dict) -> str:
    """A frase de achado: a primeira frase do resumo do Revisor; sem ele, a confirmação do plano."""
    texto = str(((result or {}).get("critique") or {}).get("summary") or "").strip()
    if not texto:
        m = re.search(r"^\s*[*_`]*Confirma[çc][ãa]o[*_`]*\s*:[*_`]*\s*(.+?)\s*$", str((result or {}).get("plan") or ""), re.I | re.M)
        texto = m.group(1) if m else ""
    frase = re.split(r"(?<=[.!?])\s", texto, maxsplit=1)[0]
    return frase[:300]


def montar(projeto: int, item: dict, job_id: int) -> dict:
    """A ficha do item pelo job que entrou (e as tentativas antes dele, no custo)."""
    job = db.one("SELECT id, title, result, created_at, updated_at FROM jobs WHERE id = %s", job_id)
    if job is None:
        raise KeyError(job_id)
    jobs = [int(t["job_id"]) for t in item.get("tentativas") or [] if t.get("job_id")] + [job_id]
    custo = db.one("SELECT coalesce(sum(cost_usd), 0)::float AS c FROM agent_runs WHERE job_id = ANY(%s)", list(set(jobs))) or {}
    modelos = [r["m"] for r in db.q("SELECT DISTINCT coalesce(model, agent) AS m FROM agent_runs WHERE job_id = %s ORDER BY 1",
                                    job_id) if r.get("m")]
    rodadas = (db.one("SELECT count(*)::int AS n FROM tasks WHERE job_id = %s AND step = 'fix'", job_id) or {}).get("n") or 0
    minutos = round((job["updated_at"] - job["created_at"]).total_seconds() / 60, 1)
    midia = []
    for a in db.q("SELECT id, name, kind, content FROM artifacts WHERE job_id = %s AND kind IN ('midia', 'screenshot') "
                  "ORDER BY id", job_id):
        m = conferir_midia(a["name"], a["kind"], a["content"])
        midia.append({**m, "id": a["id"], "url": f"/api/jobs/{job_id}/artifacts/{a['id']}"})
    result = job["result"] or {}
    dados = {"item": item["id"], "titulo": item.get("titulo") or job["title"], "job": job_id, "marco": bool(item.get("marco")),
             "pr": ((result.get("delivery") or {}).get("pr_url")), "minutos": minutos, "custo_usd": round(float(custo.get("c") or 0), 2),
             "tentativas": len(set(jobs)), "rodadas_fix": rodadas, "modelos": modelos, "midia": midia,
             "achado": achado(result)}
    avisos = [f"{m['nome']}: {m['motivo']}" for m in midia if not m["ok"]]
    if dados["marco"] and not any(m["ok"] for m in midia):
        avisos.append("item de marco sem quadro nem GIF que abra nas evidências")
    dados["avisos"] = avisos
    return dados


def texto(d: dict) -> str:
    """A ficha em Markdown, para o aviso e para colar no paper."""
    linhas = [f"### Item {d['item']}: {d['titulo']}", "",
              f"{d['minutos']} min, US$ {d['custo_usd']:.2f}, {d['tentativas']} tentativa(s), {d['rodadas_fix']} rodada(s) de "
              f"correção, {', '.join(d['modelos']) or 'sem agente'}." + (f" PR: {d['pr']}" if d.get("pr") else "")]
    if d.get("achado"):
        linhas += ["", f"Achado: {d['achado']}"]
    boas = [m for m in d["midia"] if m["ok"]]
    if boas:
        linhas.append("")
        for m in boas:
            dim = f" ({m['largura']}x{m['altura']}" + (f", {m['quadros']} quadros" if m.get("quadros", 1) > 1 else "") + ")" \
                if m.get("largura") else ""
            linhas.append(f"![{m['nome']}]({m['url']}){dim}")
    if d.get("avisos"):
        linhas += ["", "Conferir: " + "; ".join(d["avisos"]) + "."]
    return "\n".join(linhas)


def registrar(p: dict, item: dict) -> dict | None:
    """Grava a ficha do item que acabou de entrar. Nunca derruba o tick: o erro vai para o log do projeto."""
    job_id = item.get("job_id")
    if not job_id:
        return None
    try:
        d = montar(int(p["id"]), item, int(job_id))
        t = texto(d)
        db.q("INSERT INTO fichas (projeto, item, job_id, dados, texto) VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
             int(p["id"]), str(item["id"]), int(job_id), db.j(d), t)
        if d["avisos"]:
            db.log("projetos", f"projeto #{p['id']}: a ficha do item {item['id']} pede conferência: {'; '.join(d['avisos'])}", "warn")
        return d
    except Exception as e:  # noqa: BLE001 - a ficha é material, não decide nada
        db.log("projetos", f"projeto #{p['id']}: a ficha do item {item.get('id')} não saiu: {e}", "warn")
        return None


def da(projeto: int, item: str) -> dict | None:
    """A ficha mais nova do item, ou None."""
    return db.one("SELECT item, job_id, dados, texto, created_at FROM fichas WHERE projeto = %s AND item = %s "
                  "ORDER BY created_at DESC LIMIT 1", projeto, str(item))


@router.get("/api/projetos/{projeto_id}/fichas")
def fichas(projeto_id: int):
    if db.one("SELECT id FROM projetos WHERE id = %s", projeto_id) is None:
        raise HTTPException(404)
    return db.q("SELECT item, job_id, dados, texto, created_at FROM fichas WHERE projeto = %s ORDER BY created_at", projeto_id)
