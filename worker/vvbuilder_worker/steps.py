"""Os passos que o control plane pede ao worker: plano, código, gates, correção, evidências e entrega.

O worker guarda um clone do repositório por job em /data/work/job-<id>/repo, num branch
vvbuilder/job-<id>. Os gates usam o VVPost: validate + lint do contrato, os testes do projeto e os
cenários do contrato contra a aplicação rodando, pelo Execution Runner do tenant (segredos do
broker, saída e relatório no Control Plane, trilha central).

Este arquivo tem as constantes, o git, o tenant, os MCPs de cada passo e o despacho; os passos moram nos passo_*.py: o
repositório e o checkpoint (passo_repo), o Planner, a análise e o Revisor (passo_agente), o Coder e o Fixer
(passo_codigo), os gates (passo_gates) e o que vem depois deles (passo_entrega). Tudo o que eles definem volta para cá
no fim do arquivo, e eles chamam um ao outro (e o run_agent, o run...) por steps.X: um teste que troca steps.X troca para
todos.
"""

from __future__ import annotations

import base64
import glob
import json
import os
import re
import shutil
import subprocess
from typing import Any, Callable

# Os módulos que os passos usam ficam importados aqui também: os testes trocam steps.entrada.guarda, steps.caderno...
from . import cache_gates, caderno, ciclo_curto, conflito_gerente, entrada, esquemas, extensoes, ferramentas, forma, gravados_gates, manifest, mapa, mcps, mecanismos, midia, notas_gerente, paralelo, passagem, revisao, sandbox, screenshots, simulated, trechos, trem, vagas, visao  # noqa: F401
from .agents import run_agent  # noqa: F401 - os passos chamam steps.run_agent, e os testes o trocam
from .tenant import TenantClient, project_for_repo
from .util import LimitReached, child_env, contexto_da_thread, run  # noqa: F401 - os passos chamam steps.X

DATA = os.environ.get("WORKER_DATA", "/data")
CLI = os.environ.get("VVPOST_CLI", "/opt/vvpost/out/main/cli.js")
MCP = os.environ.get("VVPOST_MCP", "/opt/vvpost/out/main/mcp.js")
SAMPLES = os.environ.get("VVBUILDER_SAMPLES", "/opt/vvbuilder/samples")
GIT_ENV = {"GIT_AUTHOR_NAME": "VVBuilder", "GIT_AUTHOR_EMAIL": "vvbuilder@vvbuilder.local", "GIT_COMMITTER_NAME": "VVBuilder", "GIT_COMMITTER_EMAIL": "vvbuilder@vvbuilder.local"}

Log = Callable[[str], None]

# Os arquivos que definem os gates: o vvbuilder.json (testes, aplicação, segredos do contrato) e o CI do repositório.
# Mudar os gates é decisão de quem mantém o repositório, nunca do agente que precisa passar neles.
GATE_FILES = [manifest.FILE, ".github/workflows"]


def git(args: list[str], cwd: str, auth: dict | None = None) -> str:
    env = {**os.environ, **GIT_ENV, **(git_auth(auth) if auth else {})}
    # Hooks nunca rodam pelo worker: o .git passou pelo sandbox do agente (sandbox.sanitize_git refaz o resto).
    r = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=cwd, env=env, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"git {args[0]} falhou: {r.stderr.strip()[-1500:]}")
    return r.stdout


def git_auth(repo: dict) -> dict[str, str]:
    """O token do passo vai num cabeçalho só para o processo do git: nada no .git/config nem na URL. O usuário é o do
    GitHub (x-access-token) ou o que o orquestrador manda (oauth2 no GitLab)."""
    if not repo.get("token"):
        return {}
    basic = base64.b64encode(f"{repo.get('auth_user') or 'x-access-token'}:{repo['token']}".encode()).decode()
    return {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.extraHeader", "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}",
            "GIT_TERMINAL_PROMPT": "0"}


# ---------------------------------------------------------------- tenant e MCP

def tenant_enabled() -> bool:
    return os.environ.get("TENANT_ENABLED", "true").lower() == "true"


_tenant: TenantClient | None = None


def tenant() -> TenantClient | None:
    global _tenant
    if not tenant_enabled():
        return None
    if _tenant is None:
        _tenant = TenantClient.from_env()
    return _tenant


def project_of(task: dict) -> dict:
    """O projeto no VVPost: o que o painel diz para o repositório; senão, o tenant.json."""
    if task.get("_project"):  # resolvido pelo worker antes do sandbox (o tenant.json não entra lá)
        return task["_project"]
    cfg = task.get("repo") or {}
    from_file = project_for_repo(cfg.get("name") or task["job"]["repo"]) or {}
    v = cfg.get("vvpost") or {}
    return {**from_file, "key": v.get("project") or from_file.get("key") or task["job"]["repo"],
            "registrado": bool(v.get("project") or from_file.get("key")),
            "workspace": v.get("workspace") or from_file.get("workspace", "vvpost"), "environment": v.get("environment") or from_file.get("environment", "vvbuilder")}


# O que marca a raiz de um workspace do VVPost (o repositório que veio do VVPost é o próprio workspace aberto).
MARCAS_WORKSPACE = ("vvpost.project.json", "vvpost.docs.json", "vvpost.plugins.json", "flows", "connectors", "environments")


def workspace_rel(task: dict, repo: str) -> str:
    """A pasta do workspace do VVPost no repositório, relativa a ele. A configurada (vvpost/ por padrão) quando existe;
    senão a raiz, quando o repositório veio do VVPost (kind "vvpost": o workspace aberto é o repositório) ou tem as marcas
    de um workspace. Sem isso, o projeto novo do zero no workspace rodava o passo spec sem o MCP do VVPost (teste de
    09/12): a pasta vvpost/ não existe ali, e o spec não tinha onde gravar."""
    rel = project_of(task).get("workspace", "vvpost")
    if os.path.isdir(os.path.join(repo, rel)):
        return rel
    if (task.get("repo") or {}).get("kind") == "vvpost" or any(os.path.exists(os.path.join(repo, m)) for m in MARCAS_WORKSPACE):
        return "."
    return rel


def no_workspace(caminho: str, rel: str) -> bool:
    """O arquivo (relativo ao repositório) é do workspace do VVPost."""
    if rel in (".", ""):
        return caminho.split("/")[0] in MARCAS_WORKSPACE or caminho.split("/")[0] in ("docs", "schemas") or caminho.startswith("vvpost.")
    return caminho.startswith(rel.rstrip("/") + "/")


def mcp_server(task: dict, repo: str, log: Log) -> dict | None:
    """O MCP do VVPost para o agente. Com o tenant, o próprio MCP entra no Control Plane com a
    identidade de serviço do worker (VVPOST_SERVICE_*), aplica a política do agente do projeto e
    grava cada chamada de ferramenta na trilha central; sem ela, fica no modo mais restrito."""
    project = project_of(task)
    ws = os.path.normpath(os.path.join(repo, workspace_rel(task, repo)))
    if not os.path.isdir(ws):
        return None
    args = [MCP, "--workspace", ws, "--repo", repo, "--allow-env", project.get("environment", "vvbuilder")]
    # O papel de worker (vvpost-community #385/#388): instruções só da tarefa, edit_project e sync_code enxutos, e a quem
    # perguntar o que falta (a central, pelo canal). Só com o mcp.js que conhece a flag.
    if mcp_conhece("--profile <papel>"):
        args += ["--profile", "worker"]
    # Só as ferramentas do VVPost que o papel do passo usa (ferramentas.py), quando o mcp.js conhece o --tools. Com as
    # regras do passo (esteira.yaml, desenvolver.ferramentas), elas mandam, quando o mcp.js conhece curingas e negação.
    regra = task.get("ferramentas") if isinstance(task.get("ferramentas"), dict) else None
    if regra and mcp_has_tools() and mcp_conhece("curingas"):
        args += ["--tools", ferramentas.mcp_tools_regra(task.get("step"), mcp_tem_ferramenta, regra, mecanismos.ligado(task, "ferramentas"))]
    elif mecanismos.ligado(task, "ferramentas") and mcp_has_tools() and (perfil := ferramentas.mcp_tools(task.get("step"), mcp_tem_ferramenta)):
        args += ["--tools", perfil]
    # O tools/list curto e o describe_tool (vvpost-community #147), quando o mcp.js conhece a flag.
    if mecanismos.ligado(task, "mcp_enxuto") and mcp_conhece("--enxuto "):
        args += ["--enxuto"]
    # Os clientes MCP não repassam o ambiente inteiro ao servidor: vai o que ele precisa.
    keep = ("PATH", "HOME", "VVPOST_USER_DATA", "VVPOST_ENTERPRISE_MODULE", "NODE_EXTRA_CA_CERTS")
    env = {k: os.environ[k] for k in keep if os.environ.get(k)}
    env.update(segredos_do_job(repo))
    if tenant() is not None:
        # Sem o segredo do client: um access token curto que o worker renova no arquivo do job (sandbox.TokenRefresher).
        env["VVPOST_SERVICE_CONTROL_PLANE"] = os.environ.get("VVPOST_SERVICE_CONTROL_PLANE", "")
        env["VVPOST_SERVICE_TOKEN_FILE"] = os.environ.get("VVPOST_SERVICE_TOKEN_FILE") or sandbox.token_file(task["job"]["id"])
        env["VVPOST_SERVICE_PROJECT"] = project["key"]
        log(f"[tenant] MCP do VVPost com o token de serviço do job no projeto {project['key']}: política e trilha vêm do Control Plane")
    return {"command": "node", "args": args, "env": env}


def segredos_do_job(repo: str) -> dict[str, str]:
    """O que o MCP do VVPost precisa para rodar os cenários contra a API local do job, como o gate 3 roda: o token da
    API de exemplo (DEMO_API_TOKEN, que já vai ao sandbox e não é segredo de cliente) no repositório sem vvbuilder.json,
    como segredo dos cenários (VVPOST_SECRET_API_TOKEN, o MCP lê como o vvpost run) e como variável da API que o startApi
    sobe (API_TOKEN). Sem isso o check_readiness acusava API_TOKEN sem valor e o agente não rodava cenário nenhum
    (teste do projeto do zero, 09/12). O MCP fica no contêiner de ferramentas: o agente só vê o nome."""
    token = os.environ.get("DEMO_API_TOKEN", "")
    if not token or os.path.exists(os.path.join(repo, manifest.FILE)):
        return {}
    return {"VVPOST_SECRET_API_TOKEN": token, "API_TOKEN": token}


def ambientes_do_workspace(ws: str) -> list[str]:
    """Os ids dos ambientes do workspace do VVPost, nos dois formatos (environments/*.env.json e *.env.obk)."""
    ids: set[str] = set()
    for path in glob.glob(os.path.join(ws, "environments", "*.env.json")):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and isinstance(data.get("id"), str):
            ids.add(data["id"])
    for path in glob.glob(os.path.join(ws, "environments", "*.env.obk")):
        try:
            with open(path, encoding="utf-8") as f:
                linhas = f.read().splitlines()
        except OSError:
            continue
        ids.update(m.group(1) for l in linhas if (m := re.match(r"^environment\s+(\S+)", l)))
    return sorted(ids)


def nota_ambiente(task: dict, repo: str) -> str:
    """A nota do prompt quando o ambiente do job (o do --allow-env do MCP e o --env do gate do contrato) não existe no
    workspace. No teste do zero até a entrega (14/12) o repositório estava ligado ao env.dev, o passo spec criou só o
    local, e o MCP bloqueou todo execute_dry_run do agente sem dizer em que ambiente rodar. Vazia quando ele existe."""
    try:
        ws = os.path.normpath(os.path.join(repo, workspace_rel(task, repo)))
        env_id = project_of(task).get("environment", "vvbuilder")
    except KeyError:
        return ""  # passo sem o nome do repositório (simulado, testes): sem projeto, sem ambiente
    if not os.path.isdir(ws):
        return ""
    existentes = ambientes_do_workspace(ws)
    if env_id in existentes:
        return ""
    outros = f" (o workspace tem {', '.join(f'`{e}`' for e in existentes)})" if existentes else ""
    return ("## Ambiente do VVPost deste job\n\n"
            f"O MCP vvpost só roda cenários (`execute_dry_run`, `execute_flow`) no ambiente `{env_id}`, e o gate do contrato "
            f"roda nele também, mas ele ainda não existe no workspace{outros}. Antes de rodar cenários, crie-o com "
            f"`edit_project` e `upsertEnvironment {{ environment: {{ id: \"{env_id}\", name: \"{env_id}\", variables }} }}`, "
            "com as variáveis que os conectores usam (copie as de outro ambiente; segredo só pelo nome, sem valor). "
            "Não rode em outro ambiente: o MCP bloqueia.")


def com_entrada(prompt: str, task: dict) -> str:
    """O prompt com o que há na entrada do usuário do repositório (entrada.py) e com o caderno do item (caderno.py),
    quando há."""
    pasta = entrada.local(task)
    for nota in (entrada.nota(entrada.arquivos(pasta), entrada.repositorios(pasta), pasta), caderno.nota(caderno.local(task))):
        if nota:
            prompt = f"{prompt}\n\n{nota}"
    # A nota do gerente (notas_gerente.py) vai por último: é a orientação mais recente de quem acompanha o job.
    return f"{prompt}\n\n{b}" if (b := notas_gerente.bloco(task)) else prompt


def protegidos(task: dict) -> list[dict]:
    """Os arquivos que nunca entram no repositório: os da entrada e os save states do caderno do item."""
    cad = caderno.local(task)
    return entrada.arquivos(entrada.local(task)) + (entrada.arquivos(os.path.join(cad, "states")) if cad else [])


def mcp_externos(task: dict) -> dict[str, dict]:
    """Os MCPs externos que o worker oferece ao passo (mcps.py), só no modo de investigação, antes do filtro pelo modelo,
    que o run_agent faz. O VVBUILDER_MCPS é do worker: o sandbox recebe a lista já resolvida (prepare_for_sandbox)."""
    todos = task["_mcps"] if "_mcps" in task else mcps.do_passo(task)
    if not mecanismos.ligado(task, "investigacao"):
        # O servidor do projeto (o oráculo da ferramenta re, "todos") vale fora do modo de investigação: só responde com o projeto, na máquina.
        return {n: s for n, s in todos.items() if s.get("todos")}
    return todos


def mcp_externos_todos(task: dict) -> dict[str, dict]:
    """Os MCPs do passo sem o filtro do modo de investigação (o braço puro escolhe o dele)."""
    return task["_mcps"] if "_mcps" in task else mcps.do_passo(task)


_mcp_tools: dict[tuple[str, str], bool] = {}


def mcp_conhece(texto: str) -> bool:
    """A ajuda do mcp.js desta imagem tem esta opção? Um mais antigo recusaria a opção e o MCP não subiria."""
    if (MCP, texto) not in _mcp_tools:
        try:
            with open(MCP, encoding="utf-8", errors="ignore") as f:
                _mcp_tools[(MCP, texto)] = texto in f.read()
        except OSError:
            _mcp_tools[(MCP, texto)] = False
    return _mcp_tools[(MCP, texto)]


def mcp_tem_ferramenta(nome: str) -> bool:
    """O servidor desta imagem tem a ferramenta? O build do VVPost divide o código em chunks/ ao lado do mcp.js, e a
    lista das ferramentas fica num deles, não no mcp.js: procurar só nele deixava de fora backend_contract, vvpost_cli,
    save_docs_project e create_project, que o servidor tinha (teste do projeto do zero na v0.17.1, 09/12)."""
    chave = (MCP, f"ferramenta:{nome}")
    if chave not in _mcp_tools:
        arquivos = [MCP, *sorted(glob.glob(os.path.join(os.path.dirname(MCP), "chunks", "*.js")))]
        achou = False
        for arquivo in arquivos:
            try:
                with open(arquivo, encoding="utf-8", errors="ignore") as f:
                    if f"'{nome}'" in (texto := f.read()) or f'"{nome}"' in texto:
                        achou = True
                        break
            except OSError:
                continue
        _mcp_tools[chave] = achou
    return _mcp_tools[chave]


def mcp_has_tools() -> bool:
    """O mcp.js conhece o --tools (vvpost-community #133)? Sem ela, o passo recebe todas as ferramentas, como antes."""
    return mcp_conhece("--tools <lista>")


def tools_step(task: dict, step: str | None = None) -> str | None:
    """O passo cujas ferramentas a CLI carrega (ferramentas.py), ou None com o mecanismo desligado: todas. Com
    "ferramentas_evidencia", a lista do registro que o orquestrador mandou vale para as execuções seguintes desta thread."""
    ferramentas.definir_evidencia(task.get("ferramentas_evidencia") if mecanismos.ligado(task, "ferramentas_evidencia") else None)
    return (step or task.get("step")) if mecanismos.ligado(task, "ferramentas") else None


def envelope_step(task: dict) -> dict | None:
    """O envelope da guarda contra o agente em círculo (guarda.py) que o orquestrador mandou, ou None com ela desligada."""
    return (task.get("guarda") or {}) if mecanismos.ligado(task, "guarda") else None


def audit(task: dict, action: str, **data: Any) -> None:
    t = tenant()
    if t is not None and not project_of(task).get("registrado", True):
        # O repositório não tem projeto no VVPost (o painel e o tenant.json não dizem qual): a chave seria o nome do
        # repositório, de que a identidade do worker não é membro, e o Control Plane responde 403 (job #301).
        return
    if t is not None:
        job = task["job"]
        # O que vem em data vale mais (o Revisor manda o agente dele): agent em dobro derrubava o passo (job #186).
        t.audit(project_of(task)["key"], action, **{"jobId": job["id"], "agent": job["agent"], **data})


RETOMADA = ("\n\nEsta execução já começou e foi interrompida por um SIGTERM, provavelmente um kill que acertou o seu próprio "
            "processo. As mudanças feitas até ali estão no repositório (veja `git status` e `git diff`): continue de onde parou. "
            "Para parar um processo que você subiu, use só o pid dele (`kill <pid>`), nunca pkill, killall, kill 0 ou um grupo.")

# ---------------------------------------------------------------- benchmark

def step_oracle(task: dict, log: Log) -> dict:
    """Teste oculto do benchmark (orchestrator benchmark.py), depois que o job terminou: os arquivos entram numa pasta
    própria do repositório do job, rodam e saem. O agente nunca os vê; o código do job fica como estava."""
    repo = workdir(task)
    o = task["oraculo"]
    if o.get("tipo") == "predicao":  # SWE-bench: o diff do job contra o commit base; a nota vem do harness oficial
        from . import swe
        return swe.predicao(repo, o, log)
    folder = os.path.normpath(os.path.join(repo, o["dir"]))
    if not folder.startswith(repo + os.sep):
        raise RuntimeError(f"pasta do oráculo fora do repositório: {o['dir']}")
    if os.path.exists(folder):
        # O agente criou uma pasta com esse nome: ela volta depois do teste.
        shutil.move(folder, folder + ".agente")
    try:
        os.makedirs(folder)
        for name, content in o["files"].items():
            path = os.path.normpath(os.path.join(folder, name))
            if not path.startswith(folder + os.sep):
                raise RuntimeError(f"arquivo do oráculo fora da pasta: {name}")
            with open(path, "w", encoding="utf-8") as f:
                f.write(content)
        log("== Oráculo do benchmark: testes ocultos do caso e regressão da API")
        code, out = run(list(o["command"]), repo, log, timeout=int(o.get("timeout") or 300))
    finally:
        shutil.rmtree(folder, ignore_errors=True)
        if os.path.exists(folder + ".agente"):
            shutil.move(folder + ".agente", folder)
    # TAP (o node --test do Node 22 fora de terminal) ou spec (o padrão do Node 24: "ℹ fail 1" e "✖ nome (1.2ms)", o
    # nome repetido no resumo do fim).
    counts = {k: int(v) for k, v in re.findall(r"^(?:#|ℹ) (pass|fail) (\d+)$", out, re.M)}
    failed = re.findall(r"^not ok \d+ - (.+)$", out, re.M) or list(dict.fromkeys(re.findall(r"^\s*✖ (.+?) \([\d.]+m?s\)$", out, re.M)))
    audit(task, "benchmark.oracle", ok=code == 0, passed=counts.get("pass"), failed=counts.get("fail"))
    return {"ok": code == 0, "exitCode": code, "pass": counts.get("pass", 0), "fail": counts.get("fail", 0 if code == 0 else 1),
            "failed": failed[:20], "output": out[-4000:]}


# ---------------------------------------------------------------- despacho

def dispatch(task: dict, log: Log, upload: Callable[[str, str, str], None]) -> dict:
    """O passo pedido pelo control plane, no worker ou dentro do sandbox do job (inside.py). O prompt de sistema do agente
    da esteira (task["sistema"]) vale para toda CLI que o passo rodar."""
    from . import agents
    token = agents.SISTEMA.set(agents.sistema_do_passo(task.get("sistema")))
    try:
        return _dispatch(task, log, upload)
    finally:
        agents.SISTEMA.reset(token)


def _dispatch(task: dict, log: Log, upload: Callable[[str, str, str], None]) -> dict:
    step = task["step"]
    if step == "plan":
        return step_plan(task, log)
    if step in ("code", "fix"):
        return step_code(task, log, upload)
    if step == "gates":
        return step_gates(task, log, upload)
    if step == "evidence":
        return step_evidence(task, log, upload)
    if step == "deliver":
        return step_deliver(task, log, upload)
    if step == "analyze":
        return step_analyze(task, log)
    if step == "critique":
        return step_critique(task, log)
    if step == "oracle":
        return step_oracle(task, log)
    if step == "conversa":
        from .passo_conversa import step_conversa
        return step_conversa(task, log)
    if step == "external":
        from .externo import step_external
        return step_external(task, log, upload)
    if passo := extensoes.carregar().get(step):  # release, deploy, docs, app_tag e app_play: ext_vvcloud.py
        return passo(task, log)
    raise ValueError(f"passo desconhecido: {step}")


def prepare_for_sandbox(task: dict) -> dict:
    """No worker, antes do sandbox: clona ou busca com o token, começa o merge, resolve o projeto. O que vai para dentro
    não leva o token do GitHub nem as credenciais do cliente."""
    workdir(task)
    if (swe_ := task["repo"].get("swe") or {}).get("instancia"):  # o ambiente do projeto pela rota /ambiente do portão
        from . import ambiente_swe
        ambiente_swe.registrar(task["job"]["id"], swe_["instancia"], swe_["base"])
    repo = {k: v for k, v in task["repo"].items() if k not in ("token", "seed")}
    inner = {k: v for k, v in task.items() if k not in ("client", "repo", "_checkpoint")}
    return {**inner, "repo": repo, "_prepared": True, "_project": project_of(task), "_mcps": mcps.do_passo(task)}


# O que mora nos submódulos volta para cá: quem chama steps.X (e os testes que trocam steps.X) acha X aqui,
# e o código dos submódulos chama steps.X, então a troca vale para eles também.
from .passo_repo import (  # noqa: E402, F401
    BENCH_GIT_ENV, EMPTY_GITIGNORE, PASSOS_COM_A_PRINCIPAL, _aplicar, _sobre_a_principal, atualizar_da_principal,
    base_do_item, base_ref, bench_repo, branch, checkpoint, conflict_markers, conflitos_pendentes, aviso_conflito, aviso_dependencias, herdado, restore, seed_repos,
    start_empty, start_merge, workdir, workdir_path,
)
from .passo_agente import (  # noqa: E402, F401
    FOCO_1, FOCO_LEVE, FOCO_VISUAL, REVISAO_DUPLA, _repetido, _revisar, _so_visual, _vistos, arquivos_em_conflito,
    diff_do_conflito, foco_2, passadas_auto, step_analyze, step_critique, step_plan, smoke_da_rodada, verificar_seguranca,
)
from .passo_codigo import (  # noqa: E402, F401
    last_json, marca_sem_agente, restore_gate_files, step_code, with_gates,
)
from .passo_gates import (  # noqa: E402, F401
    subpasso,
    GATE_LOGS, INFRA, InfraFailed, SAIDA_COMECO, SAIDA_MAX, _step_gates, acertos_do_cache, contract_against_app,
    contract_local, contract_on_runner, finish_gates, free_port, infra_failure, saida_gate, smoke_do_gate,
    smoke_do_item, step_gates, tail, testes_do_gate, testes_inteiros, testes_por_grupo, vagas_da_principal,
    workspace_files,
)
from .passo_entrega import (  # noqa: E402, F401
    checkout_commit, enviar_juntado, juntar_principal_no_deliver, step_deliver, step_evidence,
)
