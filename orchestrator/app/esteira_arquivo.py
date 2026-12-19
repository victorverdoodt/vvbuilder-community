"""O arquivo da esteira e o banco: do arquivo para os campos de cada repositório, do banco para o arquivo, a exportação, a explicação de cada regra e o YAML com comentários."""

from __future__ import annotations

import json
import re
from datetime import date

from fastapi import HTTPException

from . import db, esteira


# ------------------------------------------------------------------ arquivo → campos do banco

def campos(spec: dict) -> dict:
    """Os campos do repositório que a esteira normalizada liga (os mesmos do PATCH /api/repos)."""
    etapas = dict(spec["etapas"])
    out: dict = {"vvpost_project": spec["vvpost"]["projeto"], "vvpost_workspace": spec["vvpost"]["workspace"],
                 "vvpost_environment": spec["vvpost"]["ambiente"],
                 "vvcloud_app": None, "deploy_branches": None, "deploy_mirrors": None, "mobile_release": None, "deploy_actions": None,
                 "deploy_kubernetes": None}
    if spec["branch"]:
        out["default_branch"] = spec["branch"]
    if "kubernetes" in (etapas.get("staging") or {}) or "aws_ecs" in (etapas.get("staging") or {}):
        st, pr = etapas["staging"], etapas["producao"]
        alvo = lambda e: ({"aws": e["aws_ecs"], "cluster": e["cluster"], "servico": e["servico"]} if "aws_ecs" in e  # noqa: E731
                          else {"cluster": e["kubernetes"], "namespace": e["namespace"], "deployment": e["deployment"]}) \
            | ({"container": e["container"]} if e.get("container") else {})
        out["deploy_kubernetes"] = {"branch": st.get("branch") or spec["branch"] or "", "imagem": st["imagem"],
                                    "staging": alvo(st), "producao": alvo(pr)}
    elif "github_actions" in (etapas.get("staging") or {}):
        st = etapas["staging"]
        out["deploy_actions"] = {"workflow": st["github_actions"], "staging": st.get("branch") or spec["branch"] or "",
                                 "production": etapas["promover"], "environment": (etapas.get("aprovar") or {}).get("github_actions") or "production"}
    elif "staging" in etapas:
        st = etapas["staging"]
        out["vvcloud_app"], out["vvcloud_service"] = st["vvcloud"], st["servico"]
        out["deploy_mirrors"] = st.get("espelhos") or None
        if "promover" in etapas:
            out["deploy_branches"] = {"staging": st.get("branch") or spec["branch"] or "", "production": etapas["promover"]}
    elif "tag" in etapas:
        mr = {"branch": etapas.get("promover") or spec["branch"] or ""}
        if "aprovar" in etapas:
            mr["vvcloud_app"] = etapas["aprovar"]["vvcloud"]
        for k, v in ((etapas["tag"] or {}).get("play") or {}).items():
            mr[f"play_{k}"] = v
        out["mobile_release"] = mr
    d = etapas["desenvolver"]
    r: dict = {}
    perfis: dict = {}
    if "agente" in d:
        r["default_agent"] = d["agente"]["cli"]
        if d["agente"]["nome"] != d["agente"]["cli"] or len(d["agente"]) > 2:
            perfis["desenvolver"] = d["agente"]
    if "revisor" in d:
        rv = d["revisor"]
        r["reviewer_agent"], r["reviewer_model"] = (rv, None) if isinstance(rv, str) else (rv["cli"], rv.get("modelo"))
        if isinstance(rv, dict) and rv["nome"] != rv["cli"]:
            perfis["revisor"] = rv
    if "revisor_passadas" in d:
        r["reviewer_passes"] = d["revisor_passadas"]
    if "cache_gates" in d:
        r["gate_cache"] = d["cache_gates"]
    if "correcoes" in d:
        r["max_fixes"] = d["correcoes"]
    if "sem_produto" in d:
        r["sem_produto"] = d["sem_produto"]
    if "mecanismos" in d:
        r["mecanismos"] = d["mecanismos"]
    if "workers" in d:
        r["workers"] = d["workers"]
    if d.get("visual"):
        r["visual"] = d["visual"]
    if "ferramentas" in d:
        r["ferramentas"] = d["ferramentas"]
    if "relay_resumo" in d:
        r["relay_resumo"] = d["relay_resumo"]
    if "modo" in d:
        r["modo"] = d["modo"]
    if d.get("revisao") == "humana":
        r.update(require_approval=True, auto_approve_score=101)
    elif d.get("revisao") == "automatica":
        r.update(require_approval=False, auto_approve_score=d["score_minimo"])
    est: dict = {}
    if r:
        est["regras"] = r
    if spec["sinais"]:
        sig = dict(spec["sinais"])
        if sig.get("agente"):
            perfis["analisar"] = sig.pop("agente")
        # Os sinais padrão não se gravam: o repositório segue o padrão, como antes de ter arquivo. No app de celular, sem
        # sinais gravados não há sinais (não há staging que os ligue), então eles sempre se gravam.
        if sig != esteira._sinais_norm({}) or "staging" not in etapas:
            est["sinais"] = sig
    if perfis:
        est["agentes"] = perfis
    out["esteira"] = est or None
    return out


# ------------------------------------------------------------------ banco → arquivo

def _repos_do(cliente_id: int | None) -> list[dict]:
    # Os da pasta do VVPost (kind vvpost) também: o arquivo dá as opções da etapa desenvolver deles (as ferramentas do relay).
    return db.q("""SELECT * FROM repos WHERE kind IN ('github', 'vvpost') AND client_id IS NOT DISTINCT FROM %s ORDER BY name""", cliente_id)


def _fonte(repo_id: int) -> dict | None:
    return db.one("SELECT * FROM ticket_sources WHERE repo_id = %s AND kind = 'github_issues' ORDER BY enabled DESC, id LIMIT 1", repo_id)


def de_banco(row: dict) -> tuple[dict, list[str]]:
    """O repositório como está no banco, na forma normalizada do arquivo; e os avisos do que o arquivo não expressa."""
    avisos: list[str] = []
    src = esteira._fonte(row["id"])
    est = row.get("esteira") or {}
    s = esteira.regras(row["name"])
    # Só o que o repositório sobrepõe às regras do painel vira opção da etapa desenvolver (o comentário diz o que vale),
    # para exportar e aplicar de novo não mudar nada.
    perfis = est.get("agentes") or {}
    reg = est.get("regras") or {}
    d: dict = {}
    cli = reg.get("default_agent") or (src or {}).get("config", {}).get("agent")
    if perfis.get("desenvolver"):
        d["agente"] = perfis["desenvolver"]
    elif cli:
        d["agente"] = {"nome": cli, "cli": cli}
    if perfis.get("revisor"):
        d["revisor"] = perfis["revisor"]
    elif reg.get("reviewer_agent"):
        rv = reg["reviewer_agent"]
        d["revisor"] = rv if rv in ("auto", "off") else {"nome": rv, "cli": rv}
        if reg.get("reviewer_model"):
            avisos.append(f"{row['name']}: o modelo do Revisor ({reg['reviewer_model']}) só volta ao arquivo num agente com nome em agentes.")
    if reg.get("reviewer_passes"):
        d["revisor_passadas"] = reg["reviewer_passes"] if reg["reviewer_passes"] == "auto" else int(reg["reviewer_passes"])
    if "gate_cache" in reg:
        d["cache_gates"] = bool(reg["gate_cache"])
    if "max_fixes" in reg:
        d["correcoes"] = int(reg["max_fixes"])
    if reg.get("sem_produto") in ("pedir", "prototipar", "parar"):
        d["sem_produto"] = reg["sem_produto"]
    if isinstance(reg.get("mecanismos"), dict) and reg["mecanismos"]:
        d["mecanismos"] = {k: bool(v) for k, v in reg["mecanismos"].items()}
    if isinstance(reg.get("workers"), list) and reg["workers"]:
        d["workers"] = [str(n) for n in reg["workers"]]
    if reg.get("visual"):
        d["visual"] = reg["visual"]
    if isinstance(reg.get("ferramentas"), dict) and reg["ferramentas"]:
        d["ferramentas"] = reg["ferramentas"]
    if isinstance(reg.get("relay_resumo"), str) and reg["relay_resumo"].strip():
        d["relay_resumo"] = reg["relay_resumo"]
    if reg.get("modo") in ("codigo", "documentacao"):
        d["modo"] = reg["modo"]
    if "require_approval" in reg or "auto_approve_score" in reg:
        if reg.get("require_approval", s["require_approval"]) or int(reg.get("auto_approve_score", s["auto_approve_score"])) > 100:
            d["revisao"] = "humana"
        else:
            d.update(revisao="automatica", score_minimo=int(reg.get("auto_approve_score", s["auto_approve_score"])))
    etapas: list = [("desenvolver", d)]
    branch = row["default_branch"]
    sig = None
    if row.get("deploy_kubernetes"):
        dk = row["deploy_kubernetes"]
        de = lambda a: ({"aws_ecs": a["aws"], "cluster": a["cluster"], "servico": a["servico"]} if a.get("aws")  # noqa: E731
                        else {"kubernetes": a["cluster"], "namespace": a["namespace"], "deployment": a["deployment"]}) \
            | ({"container": a["container"]} if a.get("container") else {})
        st = {**de(dk["staging"]), "imagem": dk["imagem"]}
        if dk.get("branch") and dk["branch"] != branch:
            st["branch"] = dk["branch"]
        etapas += [("staging", st), ("aprovar", "painel"), ("producao", de(dk["producao"]))]
    elif row.get("deploy_actions"):
        da = row["deploy_actions"]
        st = {"github_actions": da["workflow"]}
        if da.get("staging") and da["staging"] != branch:
            st["branch"] = da["staging"]
        etapas += [("staging", st), ("promover", da["production"]), ("aprovar", {"github_actions": da.get("environment") or "production"}),
                   ("producao", None)]
    elif row["vvcloud_app"]:
        db_ = row.get("deploy_branches") or {}
        st = {"vvcloud": row["vvcloud_app"], "servico": row["vvcloud_service"]}
        if db_.get("production") and db_.get("staging") and db_["staging"] != branch:
            st["branch"] = db_["staging"]
        if row.get("deploy_mirrors"):
            st["espelhos"] = row["deploy_mirrors"]
        etapas.append(("staging", st))
        if db_.get("production"):
            etapas.append(("promover", db_["production"]))
        etapas += [("aprovar", {"vvcloud": row["vvcloud_app"]}), ("producao", None)]
        sig = esteira._sinais_norm(est.get("sinais") or {})
        if perfis.get("analisar"):
            sig["agente"] = perfis["analisar"]
        if row.get("mobile_release"):
            avisos.append(f"{row['name']}: tem app no VVCloud e versão de app ao mesmo tempo; vale o serviço, a versão do app fica de fora.")
    elif row.get("mobile_release"):
        mr = row["mobile_release"]
        prod = mr.get("branch") or "main"
        if prod != branch:
            etapas.append(("promover", prod))
        if mr.get("vvcloud_app"):
            etapas.append(("aprovar", {"vvcloud": mr["vvcloud_app"]}))
            if est.get("sinais"):
                sig = esteira._sinais_norm(est["sinais"])
                if perfis.get("analisar"):
                    sig["agente"] = perfis["analisar"]
        play = {k[5:]: mr[k] for k in ("play_cliente", "play_cofre", "play_role", "play_kv") if mr.get(k)}
        etapas.append(("tag", {"play": play} if play.get("cliente") and play.get("cofre") else None))
    issues = src["config"].get("label") if src and src["enabled"] else False
    gatilho: dict = {"issues": issues or False}
    if src and src["enabled"] and src["config"].get("quem_pode") is not None:
        gatilho["quem_pode"] = src["config"]["quem_pode"]
    if row.get("kind") == "vvpost":
        return {"repo": row["name"], "branch": None, "gatilho": {"issues": False}, "pasta_vvpost": True,
                "vvpost": {"projeto": row["name"], "workspace": "vvpost", "ambiente": "vvbuilder"},
                "etapas": [("desenvolver", d)], "sinais": None}, avisos
    spec = {"repo": row["full_name"] or row["name"], "branch": branch, "gatilho": gatilho,
            "vvpost": {"projeto": row["vvpost_project"] or row["name"].split("/")[-1], "workspace": row["vvpost_workspace"],
                       "ambiente": row["vvpost_environment"]},
            "etapas": etapas, "sinais": sig}
    return spec, avisos


def _agentes_de(specs: list[dict]) -> dict:
    """Os agentes com nome próprio (modelo ou persona) usados nos repositórios, para o bloco agentes do arquivo."""
    out: dict = {}
    for spec in specs:
        dev = dict(spec["etapas"])["desenvolver"]
        usados = [dev.get("agente"), dev.get("revisor"), (spec.get("sinais") or {}).get("agente")]
        for p in usados:
            if isinstance(p, dict) and p["nome"] != p["cli"]:
                out.setdefault(p["nome"], p)
    return out


def exportar(cliente: str | None) -> dict:
    cid, nome = None, None
    if cliente:
        c = db.one("SELECT id, display_name FROM clients WHERE name = %s", cliente)
        if c is None:
            raise HTTPException(404, f"Cliente {cliente} não está cadastrado.")
        cid, nome = c["id"], c["display_name"]
    specs, avisos = [], []
    for row in esteira._repos_do(cid):
        spec, av = esteira.de_banco(row)
        specs.append(spec)
        avisos += av
    tel = (db.one("SELECT doc FROM esteiras WHERE cliente = %s", cliente or "") or {}).get("doc", {}).get("telemetria")
    doc = {"cliente": cliente, "nome": nome, "agentes": esteira._agentes_de(specs), "telemetria": tel, "repositorios": specs}
    return {"cliente": cliente, "yaml": esteira.para_yaml(doc), "repositorios": [esteira.explicar(s) for s in specs], "avisos": avisos}


# ------------------------------------------------------------------ explicação de cada etapa

def _nome_agente(p: dict) -> str:
    if p["nome"] == p["cli"]:
        return p["cli"]
    extra = ", ".join(x for x in (p["cli"], p.get("modelo"), "níveis próprios" if p.get("roteador") else None,
                                  "com persona" if p.get("persona") else None,
                                  f"mandato: {', '.join(k for k in esteira.MANDATO if p.get(k))}" if any(p.get(k) for k in esteira.MANDATO) else None,
                                  f"prompt de sistema: {p['prompt_sistema']}" if p.get("prompt_sistema") else None) if x)
    return f"{p['nome']} ({extra})"


def explicar(spec: dict) -> dict:
    """Cada etapa em texto, para o comentário do arquivo e o diagrama do painel."""
    s = db.settings()
    et = dict(spec["etapas"])
    branch = spec["branch"] or "a branch principal do repositório"
    issues = spec["gatilho"]["issues"]
    d = et["desenvolver"]
    agente = esteira._nome_agente(d.get("agente") or {"nome": s["default_agent"], "cli": s["default_agent"]})
    correcoes = d.get("correcoes", s["max_fixes"])
    if "revisao" in d:
        humana = d["revisao"] == "humana"
        score = d.get("score_minimo", 101)
    else:
        humana, score = bool(s["require_approval"]) or int(s["auto_approve_score"]) > 100, int(s["auto_approve_score"])
    rv = d.get("revisor")
    revisor = ("" if rv is None else " Revisor independente desligado." if rv == "off" else " O Revisor é outra CLI pronta." if rv == "auto"
               else f" O Revisor é {esteira._nome_agente(rv)}.")
    revisao = ("uma pessoa aprova o código no painel do VVBuilder" if humana
               else f"o código entra sem pessoa com score ≥ {score}; abaixo disso, uma pessoa aprova no painel do VVBuilder")
    gatilho = (f"issue aberta com a etiqueta \"{issues}\" ou pedido no painel" if issues else "só pedido no painel (sem gatilho de issues)")
    entrega = f"vira PR para {branch}"
    if spec.get("pasta_vvpost"):
        gatilho, entrega = "pedido no VVPost ou no painel", "vira a branch do job, que o VVPost traz para a pasta"
    out: list[dict] = [{"etapa": "desenvolver", "titulo": "Desenvolver", "texto":
                        f"{gatilho} vira job: plano, código, gates (contrato VVPost, testes, cenários) com até {correcoes} rodada(s) de "
                        f"auto-correção do agente {agente}, score e revisão: {revisao}. Só o que passou em todos os gates {entrega}.{revisor}"
                        + ("" if d else " Sem opções, valem as regras do painel (agente, correcoes, revisao e score_minimo mudam isso aqui).")}]
    tem_staging = "staging" in et
    prod = et.get("promover")
    if tem_staging and "kubernetes" in et["staging"]:
        st, pr = et["staging"], et["producao"]
        sb = st.get("branch") or branch
        out.append({"etapa": "staging", "titulo": "Staging", "texto":
                    f"O PR entra na {sb}. Commit novo na {sb} troca a imagem do Deployment {st['deployment']} (namespace "
                    f"{st['namespace']}, cluster {st['kubernetes']}) por {st['imagem']}, a que o CI do repositório publica para o "
                    "commit, e o VVBuilder acompanha o rollout."})
        out.append({"etapa": "aprovar", "titulo": "Aprovar", "texto":
                    "Staging no ar, o pedido de produção espera no painel do VVBuilder (Aprovar ou Recusar). Um commit novo que "
                    "chega ao staging substitui o pedido anterior."})
        out.append({"etapa": "producao", "titulo": "Produção", "texto":
                    f"Aprovado, a mesma imagem testada sobe no Deployment {pr['deployment']} (namespace {pr['namespace']}, "
                    f"cluster {pr['kubernetes']}). Rollout que falha deixa as réplicas antigas no ar."})
    elif tem_staging and "aws_ecs" in et["staging"]:
        st, pr = et["staging"], et["producao"]
        sb = st.get("branch") or branch
        out.append({"etapa": "staging", "titulo": "Staging", "texto":
                    f"O PR entra na {sb}. Commit novo na {sb} registra uma revisão da task definition do serviço {st['servico']} "
                    f"(cluster {st['cluster']} do ECS, conta {st['aws_ecs']}) com {st['imagem']}, a que o CI do repositório "
                    "publica para o commit, aponta o serviço para ela e o VVBuilder acompanha o rollout."})
        out.append({"etapa": "aprovar", "titulo": "Aprovar", "texto":
                    "Staging no ar, o pedido de produção espera no painel do VVBuilder (Aprovar ou Recusar). Um commit novo que "
                    "chega ao staging substitui o pedido anterior."})
        out.append({"etapa": "producao", "titulo": "Produção", "texto":
                    f"Aprovado, a mesma imagem testada sobe no serviço {pr['servico']} (cluster {pr['cluster']} do ECS, conta "
                    f"{pr['aws_ecs']}). Rollout que falha deixa as tarefas antigas no ar (com o circuit breaker do ECS, ele volta "
                    "à revisão anterior)."})
    elif tem_staging and "github_actions" in et["staging"]:
        st = et["staging"]
        sb = st.get("branch") or branch
        env = (et.get("aprovar") or {}).get("github_actions") or "production"
        out.append({"etapa": "staging", "titulo": "Staging", "texto":
                    f"O PR entra na {sb}. Commit novo na {sb} dispara o workflow {st['github_actions']} do próprio repositório "
                    "(workflow_dispatch com ambiente=staging e o sha); o VVBuilder acompanha a execução no GitHub Actions."})
        out.append({"etapa": "promover", "titulo": f"Promover para {prod}", "texto":
                    f"Staging de pé, a {sb} vai para a {prod} por um PR juntado pelo VVBuilder."})
        out.append({"etapa": "aprovar", "titulo": "Aprovar", "texto":
                    f"Commit novo na {prod} dispara o mesmo workflow com ambiente=production. O job dele declara o environment "
                    f"{env}, e quem aprova são os revisores obrigatórios do environment, no GitHub."})
        out.append({"etapa": "producao", "titulo": "Produção", "texto":
                    "Aprovado, o workflow faz o deploy. Recusado, nada sobe, e o job fica como produção recusada."})
    elif tem_staging:
        st = et["staging"]
        sb = st.get("branch") or branch
        if prod:
            out.append({"etapa": "staging", "titulo": "Staging", "texto":
                        f"A imagem do PR sobe em staging no VVCloud ({st['vvcloud']}, serviço {st['servico']}); de pé, o PR entra na {sb}. "
                        f"Commit que chega na {sb} por fora de um job também sobe em staging."
                        + "".join(f" O mesmo commit sobe também no VVCloud de {m['cliente']} ({m['vvcloud']}, serviço {m['servico']}), "
                                  "com o pedido de produção aprovado no painel dele; lá não há documentação nem promoção."
                                  for m in st.get("espelhos") or [])})
            out.append({"etapa": "promover", "titulo": f"Promover para {prod}", "texto":
                        f"A {sb} vai para a {prod} por um PR juntado pelo VVBuilder. Conflito vira o job \"Juntar {prod} na {sb}\", com todos os gates."})
            out.append({"etapa": "aprovar", "titulo": "Aprovar", "texto":
                        f"Commit novo na {prod} vira um pedido de produção no painel do VVCloud ({st['vvcloud']}), com o changelog. "
                        "Quem aprova é quem tem papel de administrador no VVCloud do cliente (a regra é do VVCloud: vvcloud_approval_policy "
                        "no Terraform do cliente)."})
            out.append({"etapa": "producao", "titulo": "Produção", "texto":
                        f"Aprovado, a imagem daquele commit sobe em produção e a documentação vai para o bucket de produção. Recusado, nada sobe."})
        else:
            out.append({"etapa": "staging", "titulo": "Staging", "texto":
                        f"A imagem do PR sobe em staging no VVCloud ({st['vvcloud']}, serviço {st['servico']}); de pé, abre o pedido de produção."})
            out.append({"etapa": "aprovar", "titulo": "Aprovar", "texto":
                        f"Uma pessoa com papel de administrador aprova o pedido no painel do VVCloud ({st['vvcloud']}; a regra é a "
                        "vvcloud_approval_policy do Terraform do cliente)."})
            out.append({"etapa": "producao", "titulo": "Produção", "texto":
                        f"Aprovado, a mesma imagem sobe em produção e o VVBuilder junta o PR na {branch}. Recusado, o PR fica aberto."})
    else:
        if prod:
            out.append({"etapa": "promover", "titulo": f"Promover para {prod}", "texto":
                        f"O PR entra na {branch} e ela vai para a {prod} por um PR juntado; commit na {branch} por fora de um job também é "
                        f"promovido. Conflito vira o job \"Juntar {prod} na {branch}\"."})
        alvo = prod or branch
        if "aprovar" in et:
            out.append({"etapa": "aprovar", "titulo": "Aprovar", "texto":
                        f"Commit novo na {alvo} vira o job \"Versão do app\": calcula a versão e abre um pedido de produção no VVCloud "
                        f"({et['aprovar']['vvcloud']}) com versão, notas e changelog. Uma pessoa aprova no mesmo painel da API."})
        if "tag" in et:
            quando = "Aprovado" if "aprovar" in et else f"A cada commit novo na {alvo}"
            out.append({"etapa": "tag", "titulo": "Tag", "texto":
                        f"{quando}, o worker grava a versão nativa num commit fora das branches e envia a tag vX.Y.Z-teste; o workflow de "
                        "release do próprio repositório gera os artefatos e publica. Recusado, nada sai."
                        + (" Depois da tag, o worker gera os AABs de lojas.android, assina com as chaves do cofre "
                           f"({et['tag']['play']['cofre']}) e envia ao teste interno da Play."
                           if (et["tag"] or {}).get("play") else "")})
        if len(out) == 1:
            out.append({"etapa": "fim", "titulo": "PR", "texto": f"Sem deploy: o PR fica aberto na {branch} para uma pessoa juntar."})
    sinais_txt: list[dict] = []
    sig = spec.get("sinais")
    if sig:
        quem = esteira._nome_agente(sig["agente"]) if sig.get("agente") else "padrão das regras"
        operacao = (f"issue com a etiqueta {esteira.OPS_LABEL}, que o VVBuilder não desenvolve (alerta para uma pessoa)" if sig["operacao"] == "issue"
                    else "só observado: o painel do VVBuilder mostra a issue que abriria" if sig["operacao"] == "observar"
                    else "nada no GitHub; o alerta fica no painel do VVCloud")
        lim = f" (até {sig['limite_por_dia']} por dia no app, fora incidentes)" if sig["limite_por_dia"] else ""
        txt = {"analisar": f"o agente {quem} analisa o sinal e o código, sem mudar nada{lim}",
               "alerta": f"vai direto para a operação, sem agente: {operacao}{lim}",
               "ignorar": "ignorado pelo VVBuilder; fica só no painel do VVCloud"}
        if sig.get("ambientes"):
            sinais_txt.append({"sinal": "ambientes", "titulo": "Ambientes", "texto": f"só contam sinais de {', '.join(sig['ambientes'])}; os outros ficam no painel."})
        sinais_txt.append({"sinal": "incidente", "titulo": "Incidente (serviço caiu)", "texto": txt[sig["incidente"]] + "."})
        sinais_txt.append({"sinal": "erro_de_log", "titulo": "Erro novo nos logs", "texto": txt[sig["erro_de_log"]] + "."})
        por_acao: dict[str, list[str]] = {}
        for k, v in sig["telemetria"].items():
            por_acao.setdefault(v, []).append(k)
        for v, kinds in por_acao.items():
            quais = "todos os tipos" if len(kinds) == len(esteira.TELEMETRIA) else ", ".join(kinds)
            sinais_txt.append({"sinal": "telemetria", "titulo": f"Telemetria ({quais})", "texto": txt[v] + "."})
        defeito = ("issue com a etiqueta do gatilho, que vira job de desenvolvimento" if sig["defeito"] == "desenvolver"
                   else "só observado: o painel mostra a issue que abriria, e Abrir agora a abre" if sig["defeito"] == "observar"
                   else "issue sem etiqueta: uma pessoa decide se vira desenvolvimento")
        sinais_txt.append({"sinal": "resultado", "titulo": "Resultado da análise", "texto":
                           f"Defeito do código (inclusive lentidão que se resolve no código): {defeito}. Operação (infra): {operacao}. "
                           "Nada a fazer: fecha com o motivo."})
    return {"repo": spec["repo"], "sequencia": esteira.SEQUENCIAS[tuple(n for n, _ in spec["etapas"])], "etapas": out, "sinais": sinais_txt}


# ------------------------------------------------------------------ YAML com comentários

def _esc(v) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    s = str(v)
    if re.match(r"^[A-Za-z][\w./-]*$", s) and s.lower() not in ("true", "false", "yes", "no", "on", "off", "null", "y", "n"):
        return s
    return json.dumps(s, ensure_ascii=False)


def _inline(d: dict) -> str:
    def val(v):
        if isinstance(v, dict):
            return esteira._inline(v)
        if isinstance(v, list):
            return "[" + ", ".join(val(x) for x in v) + "]"
        return esteira._esc(v)
    return "{" + ", ".join(f"{k}: {val(v)}" for k, v in d.items()) + "}"


def _quebra(texto: str, recuo: str, largura: int = 116) -> list[str]:
    linhas, atual = [], ""
    for palavra in texto.split():
        if atual and len(recuo) + 2 + len(atual) + 1 + len(palavra) > largura:
            linhas.append(f"{recuo}# {atual}")
            atual = palavra
        else:
            atual = f"{atual} {palavra}".strip()
    if atual:
        linhas.append(f"{recuo}# {atual}")
    return linhas


def para_yaml(doc: dict) -> str:
    quem = doc.get("cliente")
    l = [f"# Esteira {'do cliente ' + quem if quem else 'deste VVBuilder (repositórios sem cliente)'}"
         + (f" ({doc['nome']})" if doc.get("nome") else "") + f", exportada do VVBuilder em {date.today().isoformat()}.",
         "# Cada repositório: o gatilho, as etapas em ordem e o que os sinais do VVCloud viram. Os comentários dizem o que",
         "# cada etapa faz e são refeitos a cada exportação. Para aplicar (simular=true mostra o que muda, sem gravar):",
         "#   curl -X PUT '<VVBUILDER>/api/esteira?simular=true' --data-binary @esteira.yaml",
         "# Etapas: desenvolver, staging, promover, aprovar, producao, tag. Cliente sem VVCloud: só desenvolver (o VVBuilder",
         "# entrega o PR e o CI do cliente faz o deploy), staging: {github_actions: deploy.yml}, com a aprovação pelo",
         "# environment do GitHub, ou staging: {kubernetes: <cluster>, namespace, deployment, imagem} e producao:",
         "# {kubernetes: <cluster>, namespace}, ou staging: {aws_ecs: <conta>, cluster, servico, imagem} e producao:",
         "# {aws_ecs: <conta>, cluster}, com a aprovação no painel. Sequências que existem:"]
    l += [f"#   {' → '.join(s)}: {d}" for s, d in esteira.SEQUENCIAS.items()]
    l += ["# Agente auto: o roteador escolhe a CLI e o modelo de cada passo pela complexidade (simples, media, complexa) e",
          "# sobe de nível quando a correção não sai (até maxima).", "versao: 1"]
    if quem:
        l.append(f"cliente: {esteira._esc(quem)}")
    if doc.get("nome"):
        l.append(f"nome: {esteira._esc(doc['nome'])}")
    if doc.get("agentes"):
        l += ["", "# Agentes com nome: a CLI, o modelo, a persona e o mandato (comunicacao, escopo, entrega), textos que abrem cada",
              "# prompt do agente. As etapas usam o nome,",
              "# ou a CLI direto (claude-code, codex, gemini, opencode, simulado)."]
        l.append("agentes:")
        for nome, p in doc["agentes"].items():
            l.append(f"  {esteira._esc(nome)}:")
            l.append(f"    cli: {esteira._esc(p['cli'])}")
            if p.get("modelo"):
                l.append(f"    modelo: {esteira._esc(p['modelo'])}")
            rot = p.get("roteador") or {}
            if rot.get("niveis"):
                l.append("    niveis:  # candidatos \"cli:modelo\" de cada nível, em ordem; o que faltar vale o padrão")
                for k, lista in rot["niveis"].items():
                    l.append(f"      {k}: [{', '.join(esteira._esc(c) for c in lista)}]")
            if rot.get("teto"):
                l.append(f"    teto: {esteira._esc(rot['teto'])}  # o nível mais alto a que a correção sobe")
            # Etapas, grupos e regras (regras.py) em JSON, que também é YAML: a ida e a volta não perdem nada.
            if rot.get("etapas"):
                l.append(f"    etapas: {json.dumps(rot['etapas'], ensure_ascii=False)}  # modo de cada etapa: dificuldade, fixo ou cota")
            if rot.get("grupos"):
                l.append(f"    grupos: {json.dumps(rot['grupos'], ensure_ascii=False)}")
            if rot.get("regras"):
                l.append("    regras:  # a primeira que casa escolhe: quando, usar, como, evitar, nunca, senao")
                for r in rot["regras"]:
                    l.append(f"      - {json.dumps(r, ensure_ascii=False)}")
            if p.get("persona"):
                l.append(f"    persona: {json.dumps(p['persona'], ensure_ascii=False)}")
            for k in esteira.MANDATO:
                if p.get(k):
                    l.append(f"    {k}: {json.dumps(p[k], ensure_ascii=False)}")
            if p.get("prompt_sistema"):
                l.append(f"    prompt_sistema: {p['prompt_sistema']}  # o texto e o mandato no prompt de sistema da CLI: anexar, substituir ou cli (o da CLI, sem o prompt próprio do Coder)")
            if p.get("sistema"):
                l.append(f"    sistema: {json.dumps(p['sistema'], ensure_ascii=False)}")
    if doc.get("telemetria"):
        l += ["", "# Limites da telemetria do VVCloud do cliente: quando um sinal vira alerta. Quem aplica é o Terraform do VVCloud",
              "# (extra_env, lendo este arquivo); o VVBuilder só guarda. Sem um limite, vale o padrão do VVCloud.", "telemetria:", "  limites:"]
        for k, v in doc["telemetria"]["limites"].items():
            l.append(f"    {k}: {esteira._esc(v) if not isinstance(v, float) else repr(v)}  # {esteira.LIMITES[k][0]} (padrão {esteira.LIMITES[k][1]})")
    l += ["", "repositorios:"]
    if not doc["repositorios"]:
        l[-1] = "repositorios: []"
    for spec in doc["repositorios"]:
        exp = esteira.explicar(spec)
        l.append(f"  - repo: {esteira._esc(spec['repo'])}")
        if spec.get("pasta_vvpost"):
            l += esteira._quebra("da pasta do VVPost (sem GitHub): só a etapa desenvolver, com o agente, as ferramentas e a revisão", "    ")
        if spec.get("branch"):
            l += esteira._quebra("de onde saem os jobs e para onde vão os PRs", "    ")
            l.append(f"    branch: {esteira._esc(spec['branch'])}")
        if not spec.get("pasta_vvpost"):
            l.append("    gatilho:")
            l += esteira._quebra("etiqueta das issues que viram job; false = só pedido no painel", "      ")
            l.append(f"      issues: {esteira._esc(spec['gatilho']['issues'])}")
            if spec["gatilho"].get("quem_pode") is not None:
                l += esteira._quebra("quem pode pedir comentando na issue ou no PR do job; sem a lista, quem escreve no repositório", "      ")
                l.append(f"      quem_pode: [{', '.join(esteira._esc(x) for x in spec['gatilho']['quem_pode'])}]")
            l.append(f"    vvpost: {esteira._inline(spec['vvpost'])}")
        l.append(f"    etapas:  # {'a branch do job, que o VVPost traz' if spec.get('pasta_vvpost') else exp['sequencia']}")
        textos = {e["etapa"]: e["texto"] for e in exp["etapas"]}
        for nome, valor in spec["etapas"]:
            l += esteira._quebra(textos.get(nome, ""), "      ")
            if nome == "desenvolver" and valor:
                l.append("      - desenvolver:")
                for k in ("agente", "revisor", "revisor_passadas", "cache_gates", "correcoes", "revisao", "score_minimo",
                          "sem_produto", "mecanismos", "workers", "ferramentas", "visual", "relay_resumo", "modo"):
                    if k == "agente" and k in valor:
                        l.append(f"          agente: {esteira._esc(valor['agente']['nome'])}  # um nome de agentes ou a CLI direto")
                    elif k == "revisor" and k in valor:
                        rv = valor["revisor"]
                        l.append(f"          revisor: {esteira._esc(rv if isinstance(rv, str) else rv['nome'])}  # o Revisor: um nome de agentes, a CLI, auto (outra CLI) ou off")
                    elif k == "mecanismos" and k in valor:
                        l.append(f"          mecanismos: {esteira._inline(valor[k])}  # liga ou desliga um mecanismo só neste repositório")
                    elif k == "workers" and k in valor:
                        l.append(f"          workers: [{', '.join(esteira._esc(n) for n in valor[k])}]  # só estes workers pegam passo deste repositório")
                    elif k == "ferramentas" and k in valor:
                        l.append("          ferramentas:  # por etapa (todos, plan, spec, code, fix, critique, analyze, conversa): permitir e "
                                 "bloquear, com curingas; bloquear vence, sem regra vale a tabela de cada papel, e ferramenta de plugin "
                                 "só entra com * ou plugin:<id>/* em permitir")
                        for etapa, regra in valor[k].items():
                            l.append(f"            {etapa}: {esteira._inline(regra)}")
                    elif k == "visual" and k in valor:
                        l.append("          visual: " + json.dumps(valor[k], ensure_ascii=False))
                    elif k == "relay_resumo" and k in valor:
                        l.append(f"          relay_resumo: {esteira._esc(valor[k])}  # o resumo da execução que o chat do relay mostra (markdown; "
                                 "{papel} {etapa} {job} {repo} {linhas} {arquivos} {comandos} {tempo}, preenchidos pelo servidor)")
                    elif k in valor:
                        nota = {"revisao": "  # humana | automatica (a partir de score_minimo)", "correcoes": "  # rodadas de auto-correção (0 a 5)",
                                "revisor_passadas": "  # 1 | 2 | auto (uma só em diff pequeno, sem gate nem infraestrutura)",
                                "modo": "  # o padrão dos pedidos: codigo | documentacao (só documentos)"}.get(k, "")
                        l.append(f"          {k}: {esteira._esc(valor[k])}{nota}")
            elif valor is None or valor == {}:
                l.append(f"      - {nome}")
            elif isinstance(valor, dict):
                l.append(f"      - {nome}: {esteira._inline(valor)}")
            else:
                l.append(f"      - {nome}: {esteira._esc(valor)}")
        if spec.get("sinais"):
            sig = spec["sinais"]
            l.append("    sinais:  # o que o VVCloud avisa e o que vira: analisar (agente) | alerta (direto para a operação) | ignorar")
            if sig.get("ambientes"):
                l.append(f"      ambientes: [{', '.join(esteira._esc(e) for e in sig['ambientes'])}]  # só estes ambientes contam")
            l.append(f"      incidente: {sig['incidente']}")
            l.append(f"      erro_de_log: {sig['erro_de_log']}")
            tel = sig["telemetria"]
            if len(set(tel.values())) == 1:
                l.append(f"      telemetria: {next(iter(tel.values()))}  # ou um por tipo: {', '.join(esteira.TELEMETRIA)}")
            else:
                l.append("      telemetria:")
                for k, v in tel.items():
                    l.append(f"        {k}: {v}")
            l.append(f"      limite_por_dia: {sig['limite_por_dia']}  # análises e alertas de erro de log e telemetria por app em 24 h; 0 = sem limite")
            l.append(f"      defeito: {sig['defeito']}  # desenvolver (issue com a etiqueta do gatilho vira job) | issue (uma pessoa decide) | observar (só no painel)")
            l.append(f"      operacao: {sig['operacao']}  # issue (alerta com a etiqueta {esteira.OPS_LABEL}) | painel (só no VVCloud) | observar (só no painel do VVBuilder)")
            if sig.get("agente"):
                l.append(f"      agente: {esteira._esc(sig['agente']['nome'])}  # quem analisa; sem ele, o agente padrão das regras")
        l.append("")
    return "\n".join(l).rstrip() + "\n"
