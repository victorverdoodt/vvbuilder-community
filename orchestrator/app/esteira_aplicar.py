"""Aplicar o arquivo da esteira (ou simular) e as rotas /api/esteira."""

from __future__ import annotations

import json

from fastapi import HTTPException, Request, Response

from . import db, esteira, github


# ------------------------------------------------------------------ aplicar

def _achar_no_github(full: str, cliente_id: int | None) -> tuple[dict, dict] | None:
    """O repositório numa conexão do GitHub do cliente (ou sem cliente): a conexão e o que o GitHub diz dele."""
    conns = db.q("""SELECT id FROM connections WHERE kind = 'github' AND status = 'ready'
                    AND (client_id IS NOT DISTINCT FROM %s OR client_id IS NULL) ORDER BY (client_id IS NULL), id""", cliente_id)
    for c in conns:
        try:
            achado = next((r for r in github.repositories(c["id"]) if r["full_name"].lower() == full.lower()), None)
        except Exception as e:
            db.log("esteira", f"conexão {c['id']}: {e}", "warn")
            continue
        if achado:
            return c, achado
    return None


def _visivel(v):
    return v if not isinstance(v, (dict, list)) else json.dumps(v, ensure_ascii=False, sort_keys=True)


def aplicar(texto: str, simular: bool = False) -> dict:
    try:
        doc = esteira.validar(esteira.ler(texto))
    except esteira.Invalido as e:
        raise HTTPException(400, str(e))
    cliente = doc["cliente"]
    cid = None
    if cliente:
        c = db.one("SELECT id, display_name FROM clients WHERE name = %s", cliente)
        if c is None:
            raise HTTPException(400, f"O cliente {cliente} não está cadastrado: cadastre antes (PUT /api/clients/{cliente}, ou o up.sh do operador).")
        cid = c["id"]
    planos, mudancas = [], []
    for spec in doc["repositorios"]:
        row = db.one("SELECT * FROM repos WHERE lower(name) = lower(%s) OR lower(full_name) = lower(%s)", spec["repo"], spec["repo"])
        novo = None
        if row is not None:
            if row["client_id"] != cid:
                dono = db.one("SELECT name FROM clients WHERE id = %s", row["client_id"]) if row["client_id"] else None
                raise HTTPException(409, f"{spec['repo']} está {'no cliente ' + dono['name'] if dono else 'sem cliente'}: "
                                         f"mude com PATCH /api/repos/{row['id']} antes de pô-lo nesta esteira.")
            if spec.get("pasta_vvpost") and row["kind"] != "vvpost":
                raise HTTPException(400, f"{spec['repo']} não é um repositório da pasta do VVPost: o do GitHub vai como dono/nome.")
            if row["kind"] not in ("github", "vvpost"):
                raise HTTPException(400, f"{spec['repo']} é um exemplo local do worker, fora da esteira.")
        elif spec.get("pasta_vvpost"):
            raise HTTPException(400, f"Não há repositório {spec['repo']} da pasta do VVPost no VVBuilder: ele entra quando o VVPost liga a "
                                     "pasta ao VVBuilder, com o nome que aparece na lista de repositórios. O do GitHub vai como dono/nome.")
        else:
            achado = esteira._achar_no_github(spec["repo"], cid)
            if achado is None:
                raise HTTPException(400, f"Nenhuma conexão do GitHub {'do cliente ' + cliente if cliente else 'sem cliente'} enxerga "
                                         f"{spec['repo']}: inclua o repositório na instalação do app (aba Conexões).")
            novo = {"connection": achado[0]["id"], **achado[1]}
        alvo = esteira.campos(spec)
        if spec.get("pasta_vvpost"):
            # Da pasta do VVPost, só as regras da etapa desenvolver: o projeto e a branch são do workspace, e não há issues.
            alvo = {"esteira": alvo["esteira"]}
        for m in alvo.get("deploy_mirrors") or []:
            if db.one("SELECT 1 FROM clients WHERE name = %s", m["cliente"]) is None:
                raise HTTPException(400, f"{spec['repo']}: o espelho vai para o cliente {m['cliente']}, que não está cadastrado.")
        if novo and not spec["branch"]:
            alvo["default_branch"] = novo["default_branch"]
        dif: dict = {}
        for k, v in alvo.items():
            antes = row.get(k) if row else None
            if row is None or esteira._visivel(antes) != esteira._visivel(v):
                dif[k] = [antes, v]
        src = esteira._fonte(row["id"]) if row else None
        label_antes = src["config"].get("label") if src and src["enabled"] else False
        agente_fonte = (src or {}).get("config", {}).get("agent") if src else None
        if not spec.get("pasta_vvpost") and (label_antes != spec["gatilho"]["issues"] or agente_fonte):
            dif["gatilho.issues"] = [label_antes, spec["gatilho"]["issues"]]
        quem_antes = src["config"].get("quem_pode") if src and src["enabled"] else None
        if not spec.get("pasta_vvpost") and spec["gatilho"]["issues"] is not False and quem_antes != spec["gatilho"].get("quem_pode"):
            dif["gatilho.quem_pode"] = [quem_antes, spec["gatilho"].get("quem_pode")]
        planos.append((spec, row, novo, alvo))
        if dif:
            mudancas.append({"repo": spec["repo"], "novo": bool(novo), "campos": {k: [a, b] for k, (a, b) in dif.items()}})
    no_arquivo = {s["repo"].lower() for s in doc["repositorios"]}
    fora = [r["name"] for r in esteira._repos_do(cid) if r["name"].lower() not in no_arquivo and (r["full_name"] or "").lower() not in no_arquivo]
    nome_muda = cliente and doc["nome"] is not None and doc["nome"] != c["display_name"]
    tel_antes = (db.one("SELECT doc FROM esteiras WHERE cliente = %s", cliente or "") or {}).get("doc", {}).get("telemetria")
    tel_muda = esteira._visivel(tel_antes) != esteira._visivel(doc["telemetria"])
    if not simular:
        with db.pool.connection() as conn, conn.transaction():
            if nome_muda:
                conn.execute("UPDATE clients SET display_name = %s, updated_at = now() WHERE id = %s", (doc["nome"], cid))
            if tel_muda:
                conn.execute("""INSERT INTO esteiras (cliente, doc) VALUES (%s, %s) ON CONFLICT (cliente)
                                DO UPDATE SET doc = EXCLUDED.doc, updated_at = now()""", (cliente or "", db.j({"telemetria": doc["telemetria"]})))
            for spec, row, novo, alvo in planos:
                vals = {k: (db.j(v) if isinstance(v, (dict, list)) else v) for k, v in alvo.items()}
                if row is None:
                    r = conn.execute("""INSERT INTO repos (name, kind, connection_id, full_name, clone_url, html_url, client_id)
                                        VALUES (%s, 'github', %s, %s, %s, %s, %s) RETURNING id""",
                                     (novo["full_name"], novo["connection"], novo["full_name"], novo["clone_url"], novo["html_url"], cid)).fetchone()
                    repo_id = r["id"]
                else:
                    repo_id = row["id"]
                conn.execute(f"UPDATE repos SET {', '.join(f'{k} = %s' for k in vals)} WHERE id = %s", (*vals.values(), repo_id))
                if spec.get("pasta_vvpost"):
                    continue
                label = spec["gatilho"]["issues"]
                src = conn.execute("SELECT id FROM ticket_sources WHERE repo_id = %s AND kind = 'github_issues' ORDER BY enabled DESC, id LIMIT 1",
                                   (repo_id,)).fetchone()
                if label is False:
                    conn.execute("UPDATE ticket_sources SET enabled = false WHERE repo_id = %s AND kind = 'github_issues'", (repo_id,))
                elif src:
                    # O agente vem da etapa desenvolver (regras do repositório), não mais da fonte.
                    conn.execute("UPDATE ticket_sources SET enabled = true, config = (config - 'agent' - 'quem_pode') || %s WHERE id = %s",
                                 (db.j(esteira._config_fonte(spec)), src["id"]))
                else:
                    conn.execute("INSERT INTO ticket_sources (kind, repo_id, config) VALUES ('github_issues', %s, %s)", (repo_id, db.j(esteira._config_fonte(spec))))
        db.log("esteira", f"esteira {'do cliente ' + cliente if cliente else 'sem cliente'} aplicada: "
               + (", ".join(m["repo"] + (" (novo)" if m["novo"] else "") for m in mudancas) or "nada mudou"))
    return {"cliente": cliente, "simulado": simular, "mudancas": mudancas, "fora_do_arquivo": fora,
            **({"nome": [c["display_name"], doc["nome"]]} if nome_muda else {}),
            **({"telemetria": [tel_antes, doc["telemetria"]]} if tel_muda else {}),
            "repositorios": [esteira.explicar(s) for s in doc["repositorios"]]}


# ------------------------------------------------------------------ rotas

@esteira.router.get("/api/esteira")
def get_esteira(cliente: str | None = None):
    return esteira.exportar(cliente or None)


@esteira.router.get("/api/esteira.yaml")
def get_esteira_yaml(cliente: str | None = None):
    nome = f"esteira-{cliente}.yaml" if cliente else "esteira.yaml"
    return Response(esteira.exportar(cliente or None)["yaml"], media_type="application/yaml; charset=utf-8",
                    headers={"content-disposition": f'inline; filename="{nome}"'})


@esteira.router.put("/api/esteira")
async def put_esteira(request: Request, simular: bool = False):
    corpo = await request.body()
    if len(corpo) > 200_000:
        raise HTTPException(413, "Arquivo grande demais (até 200 KB).")
    try:
        texto = corpo.decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(400, "O arquivo precisa estar em UTF-8.")
    return esteira.aplicar(texto, simular)
