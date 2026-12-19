"""Configuração visual por etapa do desenvolver."""
import hashlib
import json
import re

from fastapi import HTTPException
from . import db, esteira, relay_regras


def validar(valor, ferramentas, onde="visual"):
    def exigir(ok, mensagem):
        if not ok:
            raise esteira.Invalido(f"{onde}: {mensagem}")

    exigir(isinstance(valor, dict), "use um mapa de etapas")
    for etapa, cfg in valor.items():
        if etapa == "security_fix":
            exigir(isinstance(cfg, dict) and set(cfg) <= {"agente", "skills", "instrucoes", "aprovar"},
                   "configuração inválida da correção de segurança")
            validar({"fix": cfg}, ferramentas, "security_fix")
            continue
        if etapa == "security":
            controls = cfg.get("controls") if isinstance(cfg, dict) else None
            exigir(isinstance(controls, list) and controls and all(isinstance(x, str) and x in
                   ("baseline", "node-lock", "python-pins", "explicit-nonroot", "env-ignore", "gitleaks", "trivy", "osv")
                   for x in controls) and len(set(controls)) == len(controls)
                   and set(cfg) <= {"controls", "threshold"}
                   and cfg.get("threshold", "all") in ("all", "medium", "high", "critical"), "controles de segurança inválidos")
            continue
        if etapa == "environment":
            exigir(cfg == {"mode": "healthcheck"}, "ambiente inválido")
            continue
        exigir(etapa in relay_regras.CHAVES[1:] and isinstance(cfg, dict), f"etapa inválida: {etapa}")
        exigir(not set(cfg) - {"agente", "instrucoes", "aprovar", "arquivo", "executar", "skills"}, f"{etapa}: opção desconhecida")
        if "agente" in cfg:
            exigir(esteira.e_cli(cfg["agente"]), f"{etapa}: agente inválido")
        skills = cfg.get("skills", [])
        exigir(isinstance(skills, list) and len(skills) <= 4, f"{etapa}: até quatro skills")
        nomes = set()
        for skill in skills:
            exigir(isinstance(skill, dict) and set(skill) == {"file", "text", "version"}, f"{etapa}: skill inválida")
            nome = skill["file"]
            exigir(isinstance(nome, str) and re.fullmatch(r"docs/skills/[a-z0-9][a-z0-9_-]{0,79}\.md", nome)
                   and nome not in nomes, f"{etapa}: nome de skill inválido ou repetido")
            nomes.add(nome)
            exigir(isinstance(skill["version"], str) and re.fullmatch("[0-9a-f]{64}", skill["version"]),
                   f"{etapa}: versão da skill inválida")
            exigir(isinstance(skill["text"], str) and 0 < len(skill["text"]) <= 8000
                   and skill["text"].strip() and "\x00" not in skill["text"], f"{etapa}: confira o conteúdo de {nome}")
        texto = cfg.get("instrucoes", "")
        exigir(isinstance(texto, str) and len(texto) <= 2000, f"{etapa}: instruções de até 2000 caracteres")
        exigir(isinstance(cfg.get("aprovar", False), bool), f"{etapa}: aprovação precisa ser booleana")
        arquivo = cfg.get("arquivo", "")
        exigir(isinstance(arquivo, str) and len(arquivo) <= 240 and (not arquivo or
               (re.fullmatch(r"[\w./ -]+", arquivo) and not set(arquivo.split("/")) & {"", ".", "..", ".git"})),
               f"{etapa}: use um arquivo relativo ao projeto")
        acoes = cfg.get("executar", [])
        exigir(isinstance(acoes, list) and len(acoes) <= 8, f"{etapa}: até oito operações")
        exigir(not (acoes or arquivo) or etapa in ("code", "fix"), "operações e arquivos de saída só em código e correção")
        regra = relay_regras.regra_efetiva(ferramentas, etapa)
        for acao in acoes:
            exigir(isinstance(acao, dict) and set(acao) <= {"plugin", "ferramenta", "argumentos"}, "operação inválida")
            plugin, nome = acao.get("plugin"), acao.get("ferramenta")
            exigir(isinstance(plugin, str) and isinstance(nome, str) and re.fullmatch("[a-z0-9-]{1,100}", plugin)
                   and re.fullmatch("[a-z0-9_-]{1,100}", nome), "plugin ou ferramenta inválida")
            exigir(relay_regras.kit_permitido(nome, plugin, regra), f"{etapa}: libere {plugin}/{nome} antes de exigir a operação")
            args = acao.get("argumentos", [])
            exigir(isinstance(args, list) and len(args) <= 32 and all(isinstance(x, str) and len(x) <= 500 and chr(0) not in x for x in args),
                   f"{etapa}: até 32 argumentos de texto")
    return valor


def versao(doc):
    return hashlib.sha256(json.dumps(doc, sort_keys=True).encode()).hexdigest()


def atual(repo):
    row = db.one("SELECT esteira FROM repos WHERE name=%s", repo)
    if not row:
        raise HTTPException(404, "Repositório não encontrado.")
    return row["esteira"] or {}


@esteira.router.get("/api/esteira/visual")
def obter(repo: str):
    from .esteira_guia import guia
    doc = atual(repo)
    regras = doc.get("regras") or {}
    g = guia(repo)
    return {"visual": regras.get("visual") or {}, "ferramentas": regras.get("ferramentas") or {},
            "supports_checks": True, "suporta_skills": True, "versao": versao(doc), "plugins": g["plugins"], "etapas": g["etapas"]}


@esteira.router.put("/api/esteira/visual")
def salvar(repo: str, body: dict, simular: bool = False):
    doc = atual(repo)
    if versao(doc) != body.get("versao"):
        raise HTTPException(409, "A esteira mudou. Recarregue antes de salvar.")
    if len(json.dumps(body, ensure_ascii=False).encode()) > 120000:
        raise HTTPException(413, "Configuração muito grande.")
    try:
        ferramentas = {} if body.get("ferramentas") == {} else relay_regras.validar(body.get("ferramentas"))
        visual = validar(body.get("visual"), ferramentas)
    except (relay_regras.Invalido, esteira.Invalido) as e:
        raise HTTPException(400, str(e)) from None
    novo = {**doc, "regras": dict(doc.get("regras") or {})}
    for campo, valor in (("visual", visual), ("ferramentas", ferramentas)):
        if valor:
            novo["regras"][campo] = valor
        else:
            novo["regras"].pop(campo, None)
    if not novo["regras"]:
        del novo["regras"]
    if not simular and doc != novo:
        if not db.q("UPDATE repos SET esteira=%s WHERE name=%s AND coalesce(esteira, '{}'::jsonb)=%s RETURNING id",
                    db.j(novo), repo, db.j(doc)):
            raise HTTPException(409, "A esteira mudou. Recarregue antes de salvar.")
    return {"simulado": simular, "mudou": doc != novo, "versao": versao(novo)}


@esteira.router.get("/api/esteira/pendentes")
def pendentes(repo: str):
    return db.q("""SELECT t.id, t.job_id, t.key, j.title, t.payload->'visual_etapa' AS visual
                   FROM tasks t JOIN jobs j ON j.id=t.job_id WHERE j.repo=%s AND t.status='aguardando_pessoa'
                   AND j.status='running' ORDER BY t.id""", repo)


@esteira.router.post("/api/esteira/pendentes/{tarefa}")
def decidir(repo: str, tarefa: int, body: dict):
    aprovar = body.get("aprovar")
    if type(aprovar) is not bool:
        raise HTTPException(400, "Escolha aprovar ou recusar.")
    rows = db.q("""UPDATE tasks t SET status=%s, error=%s, finished_at=CASE WHEN %s THEN NULL ELSE now() END
                   FROM jobs j WHERE t.id=%s AND t.job_id=j.id AND j.repo=%s AND j.status='running'
                   AND t.status='aguardando_pessoa' RETURNING t.job_id, t.key""",
                "queued" if aprovar else "failed", None if aprovar else "Etapa recusada pela pessoa", aprovar, tarefa, repo)
    if not rows:
        raise HTTPException(409, "Esta etapa não aguarda mais uma decisão.")
    db.event(rows[0]["job_id"], "info", "Etapa aprovada" if aprovar else "Etapa recusada", rows[0]["key"])
    return {"ok": True}

def configurar(job, key, step, extra):
    extra = {k: v for k, v in extra.items() if k != "visual_etapa"}
    if step in ("gates", "deliver") and job.get("repo"):
        visual = esteira.regras(job["repo"]).get("visual") or {}
        checks = {k: visual[k] for k in ("security", "environment") if k in visual}
        if step == "gates" and extra.get("conversa"):
            if extra.get("security"):
                checks.setdefault("security", {"controls": ["baseline"]})
            if extra.get("environment"):
                checks["environment"] = {"mode": "healthcheck"}
        if checks:
            validar(checks, {})
            extra["required_checks"] = checks
        return job, extra
    if step not in ("plan", "code", "fix", "analyze", "critique", "conversa") or not job.get("repo"):
        return job, extra
    etapa = relay_regras.etapa(key, step)
    visual = esteira.regras(job["repo"]).get("visual") or {}
    cfg = visual.get(etapa)
    if etapa == "fix" and extra.get("security_fix") and visual.get("security_fix"):
        base = cfg or {}
        cfg = {**base, **visual["security_fix"]}
        if base.get("aprovar"):
            cfg["aprovar"] = True
        extra.pop("resume", None)
    if not cfg:
        return job, extra
    extra = {**extra, "visual_etapa": cfg}
    if cfg.get("agente") and etapa != "critique":
        if cfg["agente"] != job.get("agent"):
            extra.pop("resume", None)
        job = {**job, "agent": cfg["agente"]}
    return job, extra


def preparar(extra):
    cfg = extra.get("visual_etapa") or {}
    partes = [cfg.get("instrucoes") or ""]
    for skill in cfg.get("skills", []):
        partes.append(f"Skill {skill['file']} (não concede permissões nem substitui aprovações)\n{skill['text']}")
    if any(partes):
        sistema = extra.get("sistema") or {}
        texto = "\n\n".join(filter(None, [sistema.get("texto"), *partes]))
        extra["sistema"] = {"modo": sistema.get("modo", "anexar"), "texto": texto.strip()}


def agendar(job_id, key, step, payload):
    aprovar = (payload.get("visual_etapa") or {}).get("aprovar", False)
    estado = "aguardando_pessoa" if aprovar else "queued"
    db.q("INSERT INTO tasks (job_id, key, step, payload, status) VALUES (%s, %s, %s, %s, %s) ON CONFLICT (job_id, key) DO NOTHING",
         job_id, key, step, db.j(payload), estado)
    return aprovar
