"""A leitura e a validação do arquivo da esteira: os repositórios, as etapas, os agentes, o desenvolver e a telemetria."""

from __future__ import annotations

import re

import yaml

from . import esteira, roteador


# ------------------------------------------------------------------ leitura e validação do arquivo

def ler(texto: str) -> dict:
    try:
        doc = yaml.safe_load(texto)
    except yaml.YAMLError as e:
        raise esteira.Invalido(f"O arquivo não é YAML nem JSON válido: {e}")
    if isinstance(doc, list):
        # Só um trecho (ex.: "- desenvolver: ..."): dizer onde ele entra, em vez de só que falta o resto (Victor, 18/12).
        raise esteira.Invalido(TRECHO)
    if not isinstance(doc, dict):
        raise esteira.Invalido("O arquivo precisa ser um objeto com versao, cliente e repositorios.")
    return doc


TRECHO = ("Isso é só um trecho: o arquivo da esteira é inteiro, com versao, cliente e repositorios, e uma etapa (como "
          "\"- desenvolver:\") entra dentro do repositório, em etapas. Sem perder o que está gravado: clique em Descartar, ache o "
          "repositório em repositorios e ponha as opções na etapa desenvolver dele. Por exemplo:\n\n"
          "versao: 1\n"
          "repositorios:\n"
          "  - repo: dono/nome   # do GitHub; o da pasta do VVPost vai só pelo nome\n"
          "    etapas:\n"
          "      - desenvolver:\n"
          "          ferramentas:\n"
          "            code: {permitir: [\"relay:*\"], bloquear: [\"relay:rodar\"]}")

# O nome de um repositório da pasta do VVPost (repo_vvpost.NOME): sem dono, porque não vem do GitHub.
PASTA = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")


def _config_fonte(spec: dict) -> dict:
    """A configuração da fonte de issues do repositório: a etiqueta e, se houver, quem pode pedir."""
    g = spec["gatilho"]
    return {"label": g["issues"], **({"quem_pode": g["quem_pode"]} if g.get("quem_pode") is not None else {})}


def _quem_pode(v, onde: str) -> list[str]:
    """Quem pode pedir trabalho comentando na issue ou no PR do job (conversa.py): logins do GitHub. Sem a lista, quem tem
    permissão de escrita no repositório."""
    if not isinstance(v, list) or len(v) > 100 or not all(isinstance(x, str) and 0 < len(x.strip()) <= 100 for x in v):
        raise esteira.Invalido(f"{onde}: uma lista de logins do GitHub (até 100), ex.: [victorverdoodt].")
    return sorted({x.strip().lstrip("@") for x in v}, key=str.lower)


def _so(obj: dict, onde: str, chaves: tuple[str, ...]) -> None:
    sobra = set(obj) - set(chaves)
    if sobra:
        raise esteira.Invalido(f"{onde}: chave(s) desconhecida(s) {', '.join(sorted(map(str, sobra)))}. Valem: {', '.join(chaves)}.")


def _texto(v, onde: str, padrao: re.Pattern) -> str:
    if not isinstance(v, str) or not padrao.match(v):
        raise esteira.Invalido(f"{onde}: valor inválido {v!r}.")
    return v


PLAY = ("cliente", "cofre", "role", "kv")


def _tag(valor, onde: str) -> dict:
    """tag: {play: {cliente, cofre}}: depois da tag, o worker gera, assina e envia os AABs ao teste interno da Play."""
    from . import extensoes

    if not isinstance(valor, dict):
        raise esteira.Invalido(f"{onde}: sem opções, ou {{play: {{cliente: <cliente do cofre>, cofre: https://cofre.<domínio>}}}}.")
    esteira._so(valor, onde, ("play",))
    pl = valor.get("play")
    if not isinstance(pl, dict) or not (pl.get("cliente") and pl.get("cofre")):
        raise esteira.Invalido(f"{onde}.play: {{cliente: <cliente do VVBuilder do cofre de lojas>, cofre: https://cofre.<domínio>}}.")
    esteira._so(pl, f"{onde}.play", PLAY)
    out = {k: str(pl[k]) for k in PLAY if pl.get(k)}
    if (validar := extensoes.pronto().validar_play) is None:
        raise esteira.Invalido(f"{onde}.play: precisa de uma extensão de entrega com a Play (a do VVCloud).")
    try:
        validar({f"play_{k}": v for k, v in out.items()})
    except ValueError as e:
        raise esteira.Invalido(f"{onde}.{e}") from None
    return {"play": out}


def _etapa(item, onde: str) -> tuple[str, object]:
    if isinstance(item, str):
        nome, valor = item, None
    elif isinstance(item, dict) and len(item) == 1:
        nome, valor = next(iter(item.items()))
    else:
        raise esteira.Invalido(f"{onde}: cada etapa é um nome (\"- producao\") ou um nome com opções (\"- promover: main\").")
    if nome not in esteira.ETAPAS:
        raise esteira.Invalido(f"{onde}: etapa desconhecida {nome!r}. Valem: {', '.join(esteira.ETAPAS)}.")
    return nome, valor


def _da_pasta(r: dict, i: int, agentes: dict | None) -> dict:
    """Um repositório da pasta do VVPost (repo_vvpost.py, cadastrado pelo nome, sem GitHub): o arquivo só dá as opções da
    etapa desenvolver dele (o agente, as ferramentas, a revisão...). Não há issues, deploy nem sinais do VVCloud."""
    nome = esteira._texto(r["repo"], f"repositorios[{i}].repo (o nome do repositório da pasta do VVPost)", PASTA)
    sobra = sorted(set(r) - {"repo", "gatilho", "etapas"})
    g = r.get("gatilho")
    if sobra or (g is not None and g != {"issues": False}):
        raise esteira.Invalido(f"{nome}: um repositório da pasta do VVPost só leva as etapas (desenvolver); "
                               f"{', '.join(sobra) or 'gatilho'} vale para os repositórios do GitHub (dono/nome).")
    lista = r.get("etapas")
    if not isinstance(lista, list) or len(lista) != 1:
        raise esteira.Invalido(f"{nome}.etapas: um repositório da pasta do VVPost tem só a etapa desenvolver, ex.: [desenvolver].")
    etapa, valor = esteira._etapa(lista[0], f"{nome}.etapas[0]")
    if etapa != "desenvolver":
        raise esteira.Invalido(f"{nome}.etapas: um repositório da pasta do VVPost tem só a etapa desenvolver (o deploy é do GitHub).")
    return {"repo": nome, "branch": None, "gatilho": {"issues": False}, "pasta_vvpost": True,
            "vvpost": {"projeto": nome, "workspace": "vvpost", "ambiente": "vvbuilder"},
            "etapas": [("desenvolver", esteira._desenvolver(valor, f"{nome}.desenvolver", agentes or {}))], "sinais": None}


def validar_repo(r, i: int, agentes: dict | None = None) -> dict:
    """Uma entrada de repositorios para a forma normalizada (a mesma que exportar() monta a partir do banco)."""
    if not isinstance(r, dict):
        raise esteira.Invalido(f"repositorios[{i}]: precisa ser um objeto com repo e etapas.")
    esteira._so(r, f"repositorios[{i}]", ("repo", "branch", "gatilho", "vvpost", "etapas", "sinais"))
    if isinstance(r.get("repo"), str) and "/" not in r["repo"]:
        return _da_pasta(r, i, agentes)
    full = esteira._texto(r.get("repo"), f"repositorios[{i}].repo (dono/nome do GitHub, ou o nome do repositório da pasta do VVPost)", esteira.REPO)
    onde = full
    out: dict = {"repo": full, "branch": None, "gatilho": {"issues": "vvbuilder"}, "vvpost": {}, "etapas": [], "sinais": None}
    if r.get("branch") is not None:
        out["branch"] = esteira._texto(r["branch"], f"{onde}.branch", esteira.BRANCH)
    g = r.get("gatilho")
    if g is not None:
        if not isinstance(g, dict):
            raise esteira.Invalido(f"{onde}.gatilho: um objeto, ex.: {{issues: vvbuilder}}.")
        esteira._so(g, f"{onde}.gatilho", ("issues", "quem_pode"))
        issues = g.get("issues", "vvbuilder")
        if issues is not False and (not isinstance(issues, str) or not issues.strip() or len(issues) > 50):
            raise esteira.Invalido(f"{onde}.gatilho.issues: a etiqueta das issues que viram job, ou false.")
        out["gatilho"] = {"issues": issues}
        if g.get("quem_pode") is not None:
            out["gatilho"]["quem_pode"] = esteira._quem_pode(g["quem_pode"], f"{onde}.gatilho.quem_pode")
    v = r.get("vvpost") or {}
    if not isinstance(v, dict):
        raise esteira.Invalido(f"{onde}.vvpost: um objeto com projeto, workspace e ambiente.")
    esteira._so(v, f"{onde}.vvpost", ("projeto", "workspace", "ambiente"))
    for k, limite in (("projeto", 100), ("workspace", 200), ("ambiente", 100)):
        if k in v and (not isinstance(v[k], str) or not v[k] or len(v[k]) > limite):
            raise esteira.Invalido(f"{onde}.vvpost.{k}: texto de até {limite} caracteres.")
    out["vvpost"] = {"projeto": v.get("projeto") or full.split("/")[1], "workspace": v.get("workspace") or "vvpost",
                     "ambiente": v.get("ambiente") or "vvbuilder"}

    lista = r.get("etapas")
    if not isinstance(lista, list) or not lista:
        raise esteira.Invalido(f"{onde}.etapas: a lista de etapas, começando por desenvolver.")
    etapas = [esteira._etapa(e, f"{onde}.etapas[{n}]") for n, e in enumerate(lista)]
    seq = tuple(n for n, _ in etapas)
    if seq not in esteira.SEQUENCIAS:
        validas = "\n".join(f"  - {' → '.join(s)} ({d})" for s, d in esteira.SEQUENCIAS.items())
        raise esteira.Invalido(f"{onde}.etapas: a sequência {' → '.join(seq)} não existe. As que valem:\n{validas}")
    staging_app = aprovar_app = None
    for nome, valor in etapas:
        if nome == "desenvolver":
            out["etapas"].append(("desenvolver", esteira._desenvolver(valor, f"{onde}.desenvolver", agentes or {})))
        elif nome == "staging" and isinstance(valor, dict) and "kubernetes" in valor:
            out["etapas"].append(("staging", _staging_k8s(valor, f"{onde}.staging", seq)))
        elif nome == "staging" and isinstance(valor, dict) and "aws_ecs" in valor:
            out["etapas"].append(("staging", _staging_ecs(valor, f"{onde}.staging", seq)))
        elif nome == "aprovar" and _por_imagem(out):
            if valor not in (None, "painel"):
                raise esteira.Invalido(f"{onde}.aprovar: no deploy por imagem (Kubernetes ou ECS) a produção é aprovada no painel "
                                       "do VVBuilder (\"- aprovar\" ou \"- aprovar: painel\").")
            out["etapas"].append(("aprovar", "painel"))
        elif nome == "producao" and "kubernetes" in (dict(out["etapas"]).get("staging") or {}):
            out["etapas"].append(("producao", _producao_k8s(valor, f"{onde}.producao", dict(out["etapas"])["staging"])))
        elif nome == "producao" and "aws_ecs" in (dict(out["etapas"]).get("staging") or {}):
            out["etapas"].append(("producao", _producao_ecs(valor, f"{onde}.producao", dict(out["etapas"])["staging"])))
        elif nome == "staging" and isinstance(valor, dict) and "github_actions" in valor:
            out["etapas"].append(("staging", _staging_actions(valor, f"{onde}.staging", seq)))
        elif nome == "staging":
            if not isinstance(valor, dict):
                raise esteira.Invalido(f"{onde}.staging: {{vvcloud: <app>, servico: <serviço do template>}} ou "
                                       "{github_actions: <workflow do repositório>}.")
            esteira._so(valor, f"{onde}.staging", ("vvcloud", "servico", "branch", "espelhos"))
            staging_app = esteira._texto(valor.get("vvcloud"), f"{onde}.staging.vvcloud (app do VVCloud)", esteira.NAME)
            st = {"vvcloud": staging_app, "servico": esteira._texto(valor.get("servico", "api"), f"{onde}.staging.servico", esteira.NAME)}
            if valor.get("branch") is not None:
                st["branch"] = esteira._texto(valor["branch"], f"{onde}.staging.branch", esteira.BRANCH)
            if valor.get("espelhos") is not None:
                st["espelhos"] = _espelhos(valor["espelhos"], f"{onde}.staging.espelhos", st)
            out["etapas"].append(("staging", st))
        elif nome == "promover":
            if isinstance(valor, dict):
                esteira._so(valor, f"{onde}.promover", ("para",))
                valor = valor.get("para")
            out["etapas"].append(("promover", esteira._texto(valor, f"{onde}.promover (a branch de produção, ex.: main)", esteira.BRANCH)))
        elif nome == "aprovar" and "github_actions" in (dict(out["etapas"]).get("staging") or {}):
            out["etapas"].append(("aprovar", _aprovar_actions(valor, f"{onde}.aprovar")))
        elif nome == "aprovar":
            app = None
            if isinstance(valor, dict):
                esteira._so(valor, f"{onde}.aprovar", ("vvcloud",))
                app = esteira._texto(valor.get("vvcloud"), f"{onde}.aprovar.vvcloud", esteira.NAME)
            elif valor not in (None, "vvcloud"):
                raise esteira.Invalido(f"{onde}.aprovar: \"vvcloud\" ou {{vvcloud: <app>}}.")
            app = app or staging_app
            if app is None:
                raise esteira.Invalido(f"{onde}.aprovar: diga o app do VVCloud onde a aprovação acontece ({{vvcloud: <app>}}).")
            if staging_app and app != staging_app:
                raise esteira.Invalido(f"{onde}.aprovar: a produção é aprovada no mesmo app do staging ({staging_app}).")
            aprovar_app = app
            out["etapas"].append(("aprovar", {"vvcloud": app}))
        elif nome == "tag" and valor is not None:
            out["etapas"].append(("tag", _tag(valor, f"{onde}.tag")))
        else:
            if valor is not None:
                raise esteira.Invalido(f"{onde}.{nome}: esta etapa não tem opções.")
            out["etapas"].append((nome, None))

    st_ = dict(out["etapas"]).get("staging") or {}
    if st_.get("espelhos") and "promover" not in seq:
        raise esteira.Invalido(f"{onde}.staging.espelhos: os espelhos sobem pelo deploy por branch; use com a etapa promover.")
    s = r.get("sinais")
    if s is not None:
        # O app de celular não roda no VVCloud, mas os erros dele chegam pela API (erro de log do serviço app): com a
        # aprovação no VVCloud, o app dele diz de onde vêm.
        if staging_app is None and not (aprovar_app and "tag" in seq):
            raise esteira.Invalido(f"{onde}.sinais: os sinais do VVCloud (incidente, erro de log, telemetria) só existem com a etapa staging "
                           "ou, no app de celular, com aprovar no VVCloud.")
        if not isinstance(s, dict):
            raise esteira.Invalido(f"{onde}.sinais: um objeto.")
        esteira._so(s, f"{onde}.sinais", (*esteira.SINAIS_PADRAO, "agente"))
        sig = esteira._sinais_norm({})
        if s.get("agente") is not None:
            sig["agente"] = esteira._agente(s["agente"], f"{onde}.sinais.agente", agentes or {})
        for k in ("incidente", "erro_de_log"):
            if k in s:
                if s[k] not in esteira.ACOES:
                    raise esteira.Invalido(f"{onde}.sinais.{k}: {' | '.join(esteira.ACOES)}.")
                sig[k] = s[k]
        t = s.get("telemetria")
        if isinstance(t, str):
            if t not in esteira.ACOES:
                raise esteira.Invalido(f"{onde}.sinais.telemetria: {' | '.join(esteira.ACOES)}, ou um por tipo ({', '.join(esteira.TELEMETRIA)}).")
            sig["telemetria"] = {k: t for k in esteira.TELEMETRIA}
        elif isinstance(t, dict):
            esteira._so(t, f"{onde}.sinais.telemetria", (*esteira.TELEMETRIA, "outros"))
            base = t.get("outros", "analisar")
            for k in (*esteira.TELEMETRIA, "outros"):
                if k in t and t[k] not in esteira.ACOES:
                    raise esteira.Invalido(f"{onde}.sinais.telemetria.{k}: {' | '.join(esteira.ACOES)}.")
            sig["telemetria"] = {k: t.get(k, base) for k in esteira.TELEMETRIA}
        elif t is not None:
            raise esteira.Invalido(f"{onde}.sinais.telemetria: uma ação ou um objeto tipo → ação.")
        if s.get("ambientes") is not None:
            amb = s["ambientes"]
            if not isinstance(amb, list) or not amb or any(not isinstance(e, str) or not esteira.NAME.match(e) for e in amb):
                raise esteira.Invalido(f"{onde}.sinais.ambientes: a lista dos ambientes do VVCloud que contam (ex.: [production]).")
            sig["ambientes"] = amb
        if "limite_por_dia" in s:
            if not isinstance(s["limite_por_dia"], int) or isinstance(s["limite_por_dia"], bool) or not 0 <= s["limite_por_dia"] <= 500:
                raise esteira.Invalido(f"{onde}.sinais.limite_por_dia: de 0 (sem limite) a 500.")
            sig["limite_por_dia"] = s["limite_por_dia"]
        if "defeito" in s:
            if s["defeito"] not in ("desenvolver", "issue", "observar"):
                raise esteira.Invalido(f"{onde}.sinais.defeito: desenvolver (issue com a etiqueta do gatilho, vira job), issue (sem etiqueta, "
                               "uma pessoa decide) ou observar (só no painel, como \"abriria a issue\").")
            sig["defeito"] = s["defeito"]
        if "operacao" in s:
            if s["operacao"] not in ("issue", "painel", "observar"):
                raise esteira.Invalido(f"{onde}.sinais.operacao: issue (alerta com a etiqueta de operação), painel (fica só no painel do VVCloud) "
                               "ou observar (no painel do VVBuilder, como \"abriria a issue\").")
            sig["operacao"] = s["operacao"]
        out["sinais"] = sig
    elif staging_app:
        out["sinais"] = esteira._sinais_norm({})
    if out["sinais"] and out["gatilho"]["issues"] is False and esteira._algum_abre_issue(out["sinais"]):
        raise esteira.Invalido(f"{onde}: a análise dos sinais abre issues no repositório e precisa do gatilho de issues; "
                       "desligue os sinais (ignorar) ou ligue o gatilho.")
    if out["sinais"] and out["sinais"]["defeito"] == "desenvolver" and out["gatilho"]["issues"] is False:
        raise esteira.Invalido(f"{onde}.sinais.defeito: desenvolver precisa do gatilho de issues.")
    return out


def _staging_actions(valor: dict, onde: str, seq: tuple) -> dict:
    """Staging pelo GitHub Actions (cliente sem VVCloud, deploy_actions.py): o commit na branch de staging dispara o
    workflow do próprio repositório com ambiente=staging; de pé, a branch é promovida e o commit na de produção dispara o
    mesmo workflow com ambiente=production, que espera a aprovação do environment do GitHub."""
    esteira._so(valor, onde, ("github_actions", "branch"))
    wf = valor["github_actions"]
    if not isinstance(wf, str) or not re.match(r"^[\w.-]{1,100}\.ya?ml$", wf):
        raise esteira.Invalido(f"{onde}.github_actions: o nome do arquivo do workflow em .github/workflows (ex.: deploy.yml).")
    if "promover" not in seq:
        raise esteira.Invalido(f"{onde}.github_actions: o deploy pelo GitHub Actions é por branch; use com a etapa promover "
                               "(desenvolver → staging → promover → aprovar → producao).")
    st: dict = {"github_actions": wf}
    if valor.get("branch") is not None:
        st["branch"] = esteira._texto(valor["branch"], f"{onde}.branch", esteira.BRANCH)
    return st


K8S_NOME = re.compile(r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$")
K8S_CLUSTER = re.compile(r"^[a-z0-9][a-z0-9-]{0,59}$")


def _k8s(valor, onde: str, campo: str, regex=K8S_NOME, oque: str = "nome do Kubernetes") -> str:
    if not isinstance(valor, str) or not regex.match(valor):
        raise esteira.Invalido(f"{onde}.{campo}: {oque} (letras minúsculas, números e hífen).")
    return valor


def _staging_k8s(valor: dict, onde: str, seq: tuple) -> dict:
    """Staging no Kubernetes do cliente (deploy_kubernetes.py): a imagem que o CI do repositório publica para o commit sobe no
    Deployment; a produção recebe a mesma imagem depois da aprovação no painel."""
    esteira._so(valor, onde, ("kubernetes", "namespace", "deployment", "container", "imagem", "branch"))
    if seq != ("desenvolver", "staging", "aprovar", "producao"):
        raise esteira.Invalido(f"{onde}.kubernetes: o deploy no Kubernetes promove a imagem testada, sem branch de produção: "
                               "desenvolver → staging → aprovar → producao.")
    st: dict = {"kubernetes": _k8s(valor.get("kubernetes"), onde, "kubernetes", K8S_CLUSTER, "o nome do cluster cadastrado em Conexões"),
                "namespace": _k8s(valor.get("namespace"), onde, "namespace"),
                "deployment": _k8s(valor.get("deployment"), onde, "deployment")}
    if valor.get("container") is not None:
        st["container"] = _k8s(valor["container"], onde, "container")
    return _imagem_e_branch(valor, onde, st)


def _imagem_e_branch(valor: dict, onde: str, st: dict) -> dict:
    img = valor.get("imagem")
    if not isinstance(img, str) or len(img) > 300 or not re.match(r"^[\w.:/@-]*(\{sha\}|\{sha_curto\})[\w.:/@{}-]*$", img) \
            or re.sub(r"\{sha(_curto)?\}", "", img).count("{") or re.sub(r"\{sha(_curto)?\}", "", img).count("}"):
        raise esteira.Invalido(f"{onde}.imagem: a imagem que o CI publica para cada commit, com {{sha}} ou {{sha_curto}} "
                               "(ex.: ghcr.io/acme/api:{sha}).")
    st["imagem"] = img
    if valor.get("branch") is not None:
        st["branch"] = esteira._texto(valor["branch"], f"{onde}.branch", esteira.BRANCH)
    return st


def _por_imagem(out: dict) -> bool:
    st = dict(out["etapas"]).get("staging") or {}
    return "kubernetes" in st or "aws_ecs" in st


ECS_NOME = re.compile(r"^[A-Za-z0-9_-]{1,255}$")


def _ecs(valor, onde: str, campo: str) -> str:
    if not isinstance(valor, str) or not ECS_NOME.match(valor):
        raise esteira.Invalido(f"{onde}.{campo}: nome do ECS (letras, números, hífen e sublinhado).")
    return valor


def _staging_ecs(valor: dict, onde: str, seq: tuple) -> dict:
    """Staging num serviço do Amazon ECS (aws_ecs.py): a imagem do commit vai para uma revisão nova da task definition do
    serviço; a produção recebe a mesma imagem depois da aprovação no painel."""
    esteira._so(valor, onde, ("aws_ecs", "cluster", "servico", "container", "imagem", "branch"))
    if seq != ("desenvolver", "staging", "aprovar", "producao"):
        raise esteira.Invalido(f"{onde}.aws_ecs: o deploy no ECS promove a imagem testada, sem branch de produção: "
                               "desenvolver → staging → aprovar → producao.")
    st: dict = {"aws_ecs": _k8s(valor.get("aws_ecs"), onde, "aws_ecs", K8S_CLUSTER, "o nome da conta AWS cadastrada em Conexões"),
                "cluster": _ecs(valor.get("cluster"), onde, "cluster"), "servico": _ecs(valor.get("servico"), onde, "servico")}
    if valor.get("container") is not None:
        st["container"] = _ecs(valor["container"], onde, "container")
    return _imagem_e_branch(valor, onde, st)


def _producao_ecs(valor, onde: str, st: dict) -> dict:
    """O serviço de produção no ECS: conta e cluster (obrigatórios); servico e container, por padrão os do staging."""
    if not isinstance(valor, dict):
        raise esteira.Invalido(f"{onde}: {{aws_ecs: <conta>, cluster: <cluster>}} (servico e container, se mudarem).")
    esteira._so(valor, onde, ("aws_ecs", "cluster", "servico", "container"))
    out: dict = {"aws_ecs": _k8s(valor.get("aws_ecs"), onde, "aws_ecs", K8S_CLUSTER, "o nome da conta AWS cadastrada em Conexões"),
                 "cluster": _ecs(valor.get("cluster"), onde, "cluster"),
                 "servico": _ecs(valor.get("servico", st["servico"]), onde, "servico")}
    cont = valor.get("container", st.get("container"))
    if cont is not None:
        out["container"] = _ecs(cont, onde, "container")
    if (out["aws_ecs"], out["cluster"], out["servico"]) == (st["aws_ecs"], st["cluster"], st["servico"]):
        raise esteira.Invalido(f"{onde}: a produção é o mesmo serviço do staging; aponte outro cluster ou serviço.")
    return out


def _producao_k8s(valor, onde: str, st: dict) -> dict:
    """O Deployment de produção: cluster e namespace (obrigatórios); deployment e container, por padrão os do staging."""
    if not isinstance(valor, dict):
        raise esteira.Invalido(f"{onde}: {{kubernetes: <cluster>, namespace: <namespace>}} (deployment e container, se mudarem).")
    esteira._so(valor, onde, ("kubernetes", "namespace", "deployment", "container"))
    out: dict = {"kubernetes": _k8s(valor.get("kubernetes"), onde, "kubernetes", K8S_CLUSTER, "o nome do cluster cadastrado em Conexões"),
                 "namespace": _k8s(valor.get("namespace"), onde, "namespace"),
                 "deployment": _k8s(valor.get("deployment", st["deployment"]), onde, "deployment")}
    cont = valor.get("container", st.get("container"))
    if cont is not None:
        out["container"] = _k8s(cont, onde, "container")
    if (out["kubernetes"], out["namespace"], out["deployment"]) == (st["kubernetes"], st["namespace"], st["deployment"]):
        raise esteira.Invalido(f"{onde}: a produção é o mesmo Deployment do staging; aponte outro namespace ou cluster.")
    return out


def _aprovar_actions(valor, onde: str) -> dict:
    """A aprovação da produção pelo environment do GitHub: o job do workflow com ambiente=production declara o
    environment, e os revisores obrigatórios dele aprovam no GitHub. O nome aqui é o que o VVBuilder mostra (padrão:
    production)."""
    if valor in (None, "github_actions"):
        return {"github_actions": "production"}
    if isinstance(valor, dict):
        esteira._so(valor, onde, ("github_actions",))
        return {"github_actions": esteira._texto(valor.get("github_actions"), f"{onde}.github_actions (o environment do GitHub)",
                                                 esteira.BRANCH)}
    raise esteira.Invalido(f"{onde}: \"github_actions\" ou {{github_actions: <environment do GitHub>}}.")


def _espelhos(lista, onde: str, st: dict) -> list[dict]:
    """O mesmo commit sobe também em apps do VVCloud de outros clientes (o fit da Parceira com a imagem da Acme)."""
    if not isinstance(lista, list) or not lista or len(lista) > 5:
        raise esteira.Invalido(f"{onde}: uma lista (até 5) de {{cliente: <cliente>, vvcloud: <app>, servico: <serviço>}}.")
    out: list[dict] = []
    for n, m in enumerate(lista):
        aqui = f"{onde}[{n}]"
        if not isinstance(m, dict):
            raise esteira.Invalido(f"{aqui}: {{cliente: <cliente>, vvcloud: <app>, servico: <serviço>}}.")
        esteira._so(m, aqui, ("cliente", "vvcloud", "servico"))
        e = {"cliente": esteira._texto(m.get("cliente"), f"{aqui}.cliente (o cliente dono do VVCloud)", esteira.NAME),
             "vvcloud": esteira._texto(m.get("vvcloud"), f"{aqui}.vvcloud (app do VVCloud)", esteira.NAME),
             "servico": esteira._texto(m.get("servico", st["servico"]), f"{aqui}.servico", esteira.NAME)}
        if e in out:
            raise esteira.Invalido(f"{aqui}: repetido.")
        out.append(e)
    return out


def _agente(nome, onde: str, agentes: dict) -> dict:
    """Um agente pelo nome em "agentes" ou direto pela CLI."""
    if isinstance(nome, str) and nome in agentes:
        return agentes[nome]
    if esteira.e_cli(nome):
        return {"nome": nome, "cli": nome}
    raise esteira.Invalido(f"{onde}: {nome!r} não está em agentes nem é uma CLI ({', '.join(esteira.CLIS)}).")


def validar_agentes(a) -> dict:
    if a is None:
        return {}
    if not isinstance(a, dict):
        raise esteira.Invalido("agentes: um objeto nome → {cli, modelo, persona, comunicacao, escopo, entrega, prompt_sistema, sistema}.")
    out = {}
    for nome, v in a.items():
        onde = f"agentes.{nome}"
        if not isinstance(nome, str) or not esteira.NAME.match(nome) or esteira.e_cli(nome):
            raise esteira.Invalido(f"{onde}: nome em minúsculas, números e hífen, diferente do nome de uma CLI.")
        if not isinstance(v, dict):
            raise esteira.Invalido(f"{onde}: {{cli, modelo, persona}}.")
        esteira._so(v, onde, ("cli", "modelo", "persona", "niveis", "teto", "etapas", "regras", "grupos", "prompt_sistema", "sistema", *esteira.MANDATO))
        if not esteira.e_cli(v.get("cli")):
            raise esteira.Invalido(f"{onde}.cli: uma de {', '.join(esteira.CLIS)} ou acp-<nome>.")
        p = {"nome": nome, "cli": v["cli"]}
        if v["cli"] == "auto":
            # O roteador escolhe o modelo: no lugar de modelo, os níveis (cada um, candidatos "cli:modelo"), o teto e as
            # etapas (o modo de cada uma: dificuldade, fixo ou cota).
            if v.get("modelo") is not None:
                raise esteira.Invalido(f"{onde}.modelo: com cli: auto o modelo sai dos níveis (niveis: {{simples, media, complexa, maxima}}).")
            try:
                rot = roteador.validar({k: v[k] for k in ("niveis", "teto", "etapas", "grupos", "regras") if v.get(k) is not None})
            except ValueError as e:
                raise esteira.Invalido(f"{onde}: {e}")
            if rot:
                p["roteador"] = rot
        elif any(v.get(k) is not None for k in ("niveis", "teto", "etapas", "regras", "grupos")):
            raise esteira.Invalido(f"{onde}: niveis, teto, etapas, regras e grupos só valem com cli: auto.")
        if v.get("modelo") is not None:
            p["modelo"] = esteira._texto(v["modelo"], f"{onde}.modelo", esteira.MODELO)
        if v.get("persona") is not None:
            if not isinstance(v["persona"], str) or not v["persona"].strip() or len(v["persona"]) > 4000:
                raise esteira.Invalido(f"{onde}.persona: texto de até 4000 caracteres.")
            p["persona"] = v["persona"].strip()
        for k in esteira.MANDATO:
            if v.get(k) is not None:
                if not isinstance(v[k], str) or not v[k].strip() or len(v[k]) > esteira.MANDATO_MAX:
                    raise esteira.Invalido(f"{onde}.{k}: texto de até {esteira.MANDATO_MAX} caracteres.")
                p[k] = v[k].strip()
        # O prompt de sistema da CLI (aprendizados do Claude Code, C3): anexar põe o texto e o mandato no prompt de
        # sistema, por cima do da CLI; substituir troca o da CLI inteiro, e então o texto é obrigatório (o mandato sozinho
        # tiraria a orientação de código da CLI sem pôr outra). Sem prompt_sistema, o mandato vai no começo do pedido.
        # "cli" fica com o prompt da CLI: sem o prompt próprio do Coder (esteira.sistema_padrao) e sem texto.
        modo = v.get("prompt_sistema")
        if modo is not None and modo not in (*esteira.PROMPT_SISTEMA, esteira.PROMPT_SISTEMA_CLI):
            raise esteira.Invalido(f"{onde}.prompt_sistema: {', '.join(esteira.PROMPT_SISTEMA)} ou {esteira.PROMPT_SISTEMA_CLI}.")
        if v.get("sistema") is not None:
            if modo == esteira.PROMPT_SISTEMA_CLI:
                raise esteira.Invalido(f"{onde}.sistema: com prompt_sistema: cli o prompt é o da CLI; tire o texto ou use anexar.")
            if modo is None:
                raise esteira.Invalido(f"{onde}.sistema: diga como ele entra, com prompt_sistema ({' ou '.join(esteira.PROMPT_SISTEMA)}).")
            if not isinstance(v["sistema"], str) or not v["sistema"].strip() or len(v["sistema"]) > esteira.SISTEMA_MAX:
                raise esteira.Invalido(f"{onde}.sistema: texto de até {esteira.SISTEMA_MAX} caracteres.")
            p["sistema"] = v["sistema"].strip()
        if modo == "substituir" and not p.get("sistema"):
            raise esteira.Invalido(f"{onde}.sistema: com prompt_sistema: substituir, o texto que fica no lugar do prompt da CLI.")
        if modo:
            p["prompt_sistema"] = modo
        out[nome] = p
    return out


def _algum_abre_issue(sig: dict) -> bool:
    return any(sig[k] != "ignorar" for k in ("incidente", "erro_de_log")) or any(v != "ignorar" for v in sig["telemetria"].values())


def _desenvolver(valor, onde: str, agentes: dict) -> dict:
    if valor is None:
        return {}
    if not isinstance(valor, dict):
        raise esteira.Invalido(f"{onde}: sem opções, ou {{agente, revisor, revisor_passadas, cache_gates, correcoes, revisao, score_minimo, sem_produto, mecanismos, workers, ferramentas, relay_resumo, modo}}.")
    esteira._so(valor, onde, ("agente", "revisor", "revisor_passadas", "cache_gates", "correcoes", "revisao", "score_minimo", "sem_produto", "mecanismos", "workers",
                              "ferramentas", "visual", "relay_resumo", "modo"))
    out: dict = {}
    if "agente" in valor:
        out["agente"] = esteira._agente(valor["agente"], f"{onde}.agente", agentes)
    if "revisor" in valor:
        # O Revisor independente: um agente (nome ou CLI, com o modelo dele), auto (outra CLI pronta) ou off.
        out["revisor"] = valor["revisor"] if valor["revisor"] in ("auto", "off") else esteira._agente(valor["revisor"], f"{onde}.revisor", agentes)
        if isinstance(out["revisor"], dict) and out["revisor"]["cli"] == "auto":
            raise esteira.Invalido(f"{onde}.revisor: o Revisor do roteador é revisor: auto, não um agente com cli: auto.")
    if "revisor_passadas" in valor:
        if isinstance(valor["revisor_passadas"], bool) or valor["revisor_passadas"] not in (1, 2, "auto"):
            raise esteira.Invalido(f"{onde}.revisor_passadas: 1, 2 ou auto (uma só quando o diff é pequeno e não mexe em gate nem infraestrutura).")
        out["revisor_passadas"] = valor["revisor_passadas"]
    if "cache_gates" in valor:
        if not isinstance(valor["cache_gates"], bool):
            raise esteira.Invalido(f"{onde}.cache_gates: true ou false (os grupos de teste do vvbuilder.json que já passaram com os mesmos arquivos não rodam de novo).")
        out["cache_gates"] = valor["cache_gates"]
    if "correcoes" in valor:
        if not isinstance(valor["correcoes"], int) or isinstance(valor["correcoes"], bool) or not 0 <= valor["correcoes"] <= 5:
            raise esteira.Invalido(f"{onde}.correcoes: rodadas de auto-correção, de 0 a 5.")
        out["correcoes"] = valor["correcoes"]
    if "sem_produto" in valor:
        if valor["sem_produto"] not in ("pedir", "prototipar", "parar"):
            raise esteira.Invalido(f"{onde}.sem_produto: pedir, prototipar ou parar (o item que precisa de um produto para gravar e o projeto não tem).")
        out["sem_produto"] = valor["sem_produto"]
    if "mecanismos" in valor:
        # O mecanismo do repositório (regras.mecanismos), no arquivo: sem ele, aplicar a esteira de novo apagava o que
        # foi ligado no banco (o midia do vvbuilder-video, 08/11).
        from . import mecanismos
        m = valor["mecanismos"]
        if not isinstance(m, dict) or not m or any(k not in mecanismos.NOMES or not isinstance(v, bool) for k, v in m.items()):
            raise esteira.Invalido(f"{onde}.mecanismos: {{nome: true | false}}, com os nomes de {', '.join(mecanismos.NOMES)}.")
        out["mecanismos"] = dict(m)
    if "workers" in valor:
        # Os workers que podem pegar passo do repositório (regras.workers, api_worker.claim): o DW3 só no PC do Victor,
        # onde estão a ROM, a BIOS e os saves (25/11). Sem a chave, qualquer worker.
        w = valor["workers"]
        if not isinstance(w, list) or not w or len(w) > 20 or any(not isinstance(n, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", n) for n in w):
            raise esteira.Invalido(f"{onde}.workers: a lista dos nomes de worker que podem pegar passo deste repositório (de 1 a 20).")
        out["workers"] = list(dict.fromkeys(w))
    if "ferramentas" in valor:
        # As ferramentas de cada etapa (relay_regras.py): o worker monta o --tools do MCP do VVPost com elas, e a fila do
        # relay recusa no servidor o que a regra do passo não deixa.
        from . import relay_regras
        try:
            out["ferramentas"] = relay_regras.validar(valor["ferramentas"], f"{onde}.ferramentas")
        except relay_regras.Invalido as e:
            raise esteira.Invalido(str(e)) from None
    if "visual" in valor:
        from . import esteira_visual
        out["visual"] = esteira_visual.validar(valor["visual"], out.get("ferramentas"), f"{onde}.visual")
    if "modo" in valor:
        # O modo padrão dos pedidos do repositório (modo_doc.py): documentacao num repositório só de documentos, para o
        # pedido que não diz o modo não virar código (o pedido de docs que a frente implementou, 17/12).
        if valor["modo"] not in ("codigo", "documentacao"):
            raise esteira.Invalido(f"{onde}.modo: codigo (a esteira de sempre) ou documentacao (só documentos, sem código nem testes), o padrão dos pedidos.")
        out["modo"] = valor["modo"]
    if "relay_resumo" in valor:
        # O modelo do resumo da execução que o chat do relay mostra à pessoa (relay_resumo.py), preenchido pela fila.
        from . import relay_resumo
        try:
            out["relay_resumo"] = relay_resumo.validar(valor["relay_resumo"], f"{onde}.relay_resumo")
        except relay_resumo.Invalido as e:
            raise esteira.Invalido(str(e)) from None
    if "revisao" in valor:
        if valor["revisao"] not in ("humana", "automatica"):
            raise esteira.Invalido(f"{onde}.revisao: humana (sempre) ou automatica (a partir de score_minimo).")
        out["revisao"] = valor["revisao"]
        if valor["revisao"] == "automatica":
            sm = valor.get("score_minimo")
            if not isinstance(sm, int) or isinstance(sm, bool) or not 0 <= sm <= 100:
                raise esteira.Invalido(f"{onde}.score_minimo: com revisão automática, o score (0 a 100) a partir do qual o código entra sem pessoa.")
            out["score_minimo"] = sm
        elif "score_minimo" in valor:
            raise esteira.Invalido(f"{onde}.score_minimo: só vale com revisao: automatica.")
    elif "score_minimo" in valor:
        raise esteira.Invalido(f"{onde}.score_minimo: só vale com revisao: automatica.")
    return out


def validar(doc: dict) -> dict:
    esteira._so(doc, "esteira", ("versao", "cliente", "nome", "agentes", "telemetria", "repositorios"))
    if doc.get("versao") != 1:
        raise esteira.Invalido("versao: 1.")
    cliente = doc.get("cliente")
    if cliente is not None:
        esteira._texto(cliente, "cliente (nome cadastrado no VVBuilder, ex.: acme)", esteira.NAME)
    nome = doc.get("nome")
    if nome is not None and (not isinstance(nome, str) or len(nome) > 100):
        raise esteira.Invalido("nome: texto de até 100 caracteres.")
    lista = doc.get("repositorios")
    if not isinstance(lista, list):
        raise esteira.Invalido("repositorios: a lista dos repositórios do cliente.")
    agentes = esteira.validar_agentes(doc.get("agentes"))
    telemetria = esteira.validar_telemetria(doc.get("telemetria"))
    repos = [esteira.validar_repo(r, i, agentes) for i, r in enumerate(lista)]
    vistos: set[str] = set()
    for r in repos:
        if r["repo"].lower() in vistos:
            raise esteira.Invalido(f"{r['repo']} aparece duas vezes.")
        vistos.add(r["repo"].lower())
    return {"cliente": cliente, "nome": nome, "agentes": agentes, "telemetria": telemetria, "repositorios": repos}


def validar_telemetria(t) -> dict | None:
    if t is None:
        return None
    if not isinstance(t, dict):
        raise esteira.Invalido("telemetria: {limites: {...}}.")
    esteira._so(t, "telemetria", ("limites",))
    lim = t.get("limites") or {}
    if not isinstance(lim, dict):
        raise esteira.Invalido("telemetria.limites: um objeto.")
    esteira._so(lim, "telemetria.limites", tuple(esteira.LIMITES))
    for k, v in lim.items():
        if k == "reverter_min" and v == 0 and not isinstance(v, bool):
            continue  # 0 desliga a volta automática
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0 or (k in ("memoria", "conexoes", "rota_erros") and v > 1) \
                or (k == "reverter_fator" and v < 1):
            raise esteira.Invalido(f"telemetria.limites.{k}: número maior que zero" + (" e até 1 (fração)" if k in ("memoria", "conexoes", "rota_erros") else "")
                           + (" e pelo menos 1" if k == "reverter_fator" else "") + (" (0 desliga)" if k == "reverter_min" else "") + ".")
    return {"limites": lim}
