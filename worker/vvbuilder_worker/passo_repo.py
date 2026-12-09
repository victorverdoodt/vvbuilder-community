"""O repositório de cada passo: os de exemplo e do benchmark, a pasta do job, o commit inicial, o checkpoint e a volta dele, e a principal trazida para o item."""

from __future__ import annotations

import os
import re
import shutil
import subprocess

from . import entrada, midia, sandbox, screenshots, steps, trem, workspace


# ---------------------------------------------------------------- repositórios

def seed_repos() -> list[str]:
    """Os exemplos viram repositórios Git locais (bare) em /data/repos na primeira vez."""
    os.makedirs(f"{steps.DATA}/repos", exist_ok=True)
    if os.path.isdir(steps.SAMPLES):
        for name in sorted(os.listdir(steps.SAMPLES)):
            bare = f"{steps.DATA}/repos/{name}.git"
            if os.path.exists(bare):
                continue
            tmp = f"{steps.DATA}/tmp-seed-{name}"
            shutil.rmtree(tmp, ignore_errors=True)
            shutil.copytree(f"{steps.SAMPLES}/{name}", tmp, ignore=shutil.ignore_patterns(".vvbuilder", "node_modules"))
            steps.git(["init", "-q", "-b", "main"], tmp)
            steps.git(["add", "-A"], tmp)
            steps.git(["commit", "-q", "-m", "Estado inicial"], tmp)
            steps.git(["clone", "-q", "--bare", tmp, bare], steps.DATA)
            shutil.rmtree(tmp, ignore_errors=True)
    return sorted(n[:-4] for n in os.listdir(f"{steps.DATA}/repos") if n.endswith(".git"))


# Commit da base dos repositórios do benchmark: autor e data fixos, para o mesmo caso ter o mesmo commit em toda máquina.
BENCH_GIT_ENV = {**steps.GIT_ENV, "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z"}


def bench_repo(cfg: dict) -> str:
    """Repositório de um caso do benchmark (orchestrator benchmark.py): o orquestrador manda os arquivos (a base com o
    defeito) e o worker cria o repositório local na primeira vez, um por versão do caso."""
    seed = cfg.get("seed") or {}
    if seed.get("git"):  # instância do SWE-bench: o repositório no commit base (swe.py)
        from . import swe
        return swe.repo_do_commit(cfg["name"], seed)
    if not seed.get("files") or not seed.get("hash"):
        raise RuntimeError(f"repositório do benchmark {cfg['name']} sem os arquivos do caso (orquestrador antigo?)")
    bare = f"{steps.DATA}/bench/{cfg['name']}-{seed['hash']}.git"
    if os.path.isdir(bare):
        return bare
    tmp = f"{steps.DATA}/bench/tmp-{cfg['name']}-{seed['hash']}-{os.getpid()}"
    shutil.rmtree(tmp, ignore_errors=True)
    for rel, content in seed["files"].items():
        path = os.path.normpath(os.path.join(tmp, rel))
        if not path.startswith(tmp + os.sep):
            raise RuntimeError(f"caminho fora do repositório no caso: {rel}")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
    env = {**os.environ, **steps.BENCH_GIT_ENV}
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "Estado inicial"]):
        subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=tmp, env=env, check=True, capture_output=True)
    staging = f"{bare}.tmp-{os.getpid()}"
    shutil.rmtree(staging, ignore_errors=True)
    steps.git(["clone", "-q", "--bare", tmp, staging], steps.DATA)
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        os.rename(staging, bare)
    except OSError:  # outra faixa criou ao mesmo tempo: vale a dela
        shutil.rmtree(staging, ignore_errors=True)
    return bare


def workdir_path(task: dict) -> str:
    return f"{steps.DATA}/work/job-{task['job']['id']}/repo"


def workdir(task: dict) -> str:
    if task.get("_pasta"):
        return task["_pasta"]  # o Revisor em paralelo com os gates, na cópia da pasta do job (paralelo.py)
    job, cfg = task["job"], task["repo"]
    base = f"{steps.DATA}/work/job-{job['id']}"
    repo = f"{base}/repo"
    if task.get("_prepared") and os.environ.get("VVBUILDER_INSIDE_SANDBOX"):
        # No sandbox: o worker já clonou, buscou e começou o merge (com o token, que não entra aqui).
        return repo
    url = steps.bench_repo(cfg) if cfg["kind"] == "bench" else cfg["clone_url"] if cfg["kind"] not in ("local", "vvpost") else f"{steps.DATA}/repos/{cfg['name']}.git"
    if not os.path.isdir(f"{repo}/.git"):
        shutil.rmtree(repo, ignore_errors=True)
        os.makedirs(base, exist_ok=True)
        if cfg["kind"] != "bench" and not steps.git(["ls-remote", "--heads", url], base, cfg).strip():
            steps.start_empty(url, cfg, log=lambda line: print(f"[worker] job {job['id']}: {line}", flush=True))
        # "sandbox": "workspace" (workspace.py): o clone usa o espelho do repositório e só busca da origem o que falta.
        ref = workspace.espelho(cfg["name"], url, steps.git, cfg) if (
            cfg["kind"] not in ("bench", "local", "vvpost") and workspace.local() and os.path.isdir(workspace.pasta(cfg["name"]))) else None
        steps.git(["clone", "-q", *(["--reference-if-able", ref, "--dissociate"] if ref else []), "--branch", cfg["default_branch"], url, repo], base, cfg)
        if steps.branch(job) != f"vvbuilder/job-{job['id']}":
            # Continuação (orchestrator conversa.py): a pasta parte da branch do job anterior, e a entrega vai para ela,
            # no mesmo PR.
            steps.git(["fetch", "-q", "origin", f"refs/heads/{steps.branch(job)}"], repo, cfg)
            steps.git(["checkout", "-q", "-B", steps.branch(job), "FETCH_HEAD"], repo)
        else:
            steps.git(["checkout", "-q", "-b", steps.branch(job)], repo)
        if task.get("_checkpoint"):
            steps.restore(repo, task["_checkpoint"], task)
    else:
        sandbox.sanitize_git(repo, url)
    if task.get("integrar"):
        # O job do trem de merge (trem.py): a principal com os PRs do lote, na ordem.
        trem.integrar(repo, task, steps.git, steps.branch(job), steps.GIT_ENV, log=lambda line: print(f"[worker] job {job['id']}: {line}", flush=True))
    screenshots.ignore_request(repo)
    midia.ignorar(repo)
    ignorar_dependencias(repo)
    if task.get("recursos") and not os.environ.get("VVBUILDER_INSIDE_SANDBOX"):
        # Os repositórios que o gerente ligou ao projeto (orquestrador faltantes.py) ficam em /entrada/repos, só leitura.
        entrada.ligar_repositorios(task, steps.git, lambda line: print(f"[worker] job {job['id']}: {line}", flush=True))
    if job.get("merge_from"):
        steps.start_merge(repo, job["merge_from"], cfg)
    return repo


# As pastas que o gerenciador de pacotes ou o interpretador recria e que nenhum repositório quer no git. Ficam no
# .git/info/exclude do job, que só vale para o que não está versionado: o repositório que versiona uma delas segue igual.
# Sem isso, o `npm install` num projeto que nasceu sem .gitignore entrava no `git add -A` do checkpoint (vídeo, 09/11:
# job 520, 341 MB recusados pelo CHECKPOINT_MAX, e o passo inteiro se perdeu) e no commit da entrega.
DEPENDENCIAS = ("node_modules/", "__pycache__/", ".venv/", ".pytest_cache/", ".mypy_cache/", ".gradle/")


def ignorar_dependencias(repo: str) -> None:
    path = os.path.join(repo, ".git", "info", "exclude")
    if not os.path.isdir(os.path.join(repo, ".git")):
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    atual = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
    faltam = [d for d in DEPENDENCIAS if d not in atual.splitlines()]
    if faltam:
        with open(path, "a", encoding="utf-8") as f:
            f.write(("\n" if atual and not atual.endswith("\n") else "") + "\n".join(faltam) + "\n")


# As pastas que pesam (centenas de MB) e que o aviso abaixo cobra: os caches do Python são pequenos e não valem mexer no
# .gitignore de um repositório alheio (no SWE-bench, um .gitignore a mais no diff).
PESADAS = ("node_modules/", ".venv/", ".gradle/")


def aviso_dependencias(repo: str) -> str:
    """O que o Coder e o Fixer leem quando uma pasta pesada de dependências (na árvore do job) só está fora do git pelo
    exclude do job (ignorar_dependencias): o git status dele não a mostra, e a entrega sairia sem o .gitignore, deixando o próximo
    humano commitar os 341 MB (conferência do núcleo, 09/11). Vazio quando o .gitignore do repositório já cobre."""
    try:
        # As pastas fora do git que nada versiona dentro (--directory para na pasta, sem listar o node_modules inteiro).
        ignoradas = subprocess.run(["git", "ls-files", "--others", "--ignored", "--exclude-standard", "--directory"], cwd=repo,
                                   capture_output=True, text=True, timeout=60).stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        return ""
    faltam = []
    for caminho in ignoradas:
        pasta = caminho.rstrip("/").rsplit("/", 1)[-1] + "/"
        if pasta not in PESADAS or pasta in faltam:
            continue
        # check-ignore -v diz de onde vem a regra: só do exclude do job quer dizer que o .gitignore não cobre.
        r = subprocess.run(["git", "check-ignore", "-v", caminho], cwd=repo, capture_output=True, text=True)
        if r.stdout.startswith(".git/info/exclude"):
            faltam.append(pasta)
    if not faltam:
        return ""
    return ("Antes de terminar: o .gitignore do repositório não cobre " + ", ".join(faltam) + ". Nesta pasta o git do job "
            "já as ignora, por isso o git status não as mostra, mas quem clonar o repositório as commitaria. Acrescente-as ao "
            ".gitignore na raiz (crie o arquivo se não houver).\n\n")


# O commit inicial do repositório vazio: o que não pode entrar (a entrada do usuário, os arquivos do job) fica de fora desde
# o começo, e as imagens de disco e de cartucho, que um benchmark de engenharia reversa tem por perto.
EMPTY_GITIGNORE = """# A entrada do usuário (ROM, BIOS, dumps) nunca entra no repositório: o código lê o caminho em tempo de execução.
/entrada/
.vvbuilder/
*.bin
*.cue
*.iso
*.img
*.chd
*.ecm
*.pbp
*.mcr
"""


def start_empty(url: str, cfg: dict, log: steps.Log) -> None:
    """Repositório sem nenhum commit (um projeto que começa do zero): o worker grava o commit inicial na branch padrão,
    para a esteira ter de onde sair a branch do job e para onde abrir o PR. Só um .gitignore e um README."""
    tmp = f"{steps.DATA}/tmp-vazio-{re.sub(r'[^A-Za-z0-9._-]', '_', cfg['name'])}"
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)
    try:
        steps.git(["init", "-q", "-b", cfg["default_branch"]], tmp)
        with open(os.path.join(tmp, ".gitignore"), "w") as f:
            f.write(steps.EMPTY_GITIGNORE)
        with open(os.path.join(tmp, "README.md"), "w") as f:
            f.write(f"# {cfg['name'].split('/')[-1]}\n\nO repositório começou vazio; este commit inicial é do VVBuilder, para a esteira ter uma base.\n")
        steps.git(["add", "-A"], tmp)
        steps.git(["commit", "-q", "-m", "Estado inicial"], tmp)
        steps.git(["push", "-q", url, f"HEAD:refs/heads/{cfg['default_branch']}"], tmp, cfg)
        log(f"repositório vazio: commit inicial gravado em {cfg['default_branch']}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def checkpoint(task: dict, result: dict) -> dict:
    """O estado da pasta do job para outra máquina continuar (orchestrator leases.py): depois do código, a base e o patch
    do que mudou (com o merge em andamento, se houver); depois da entrega, o commit entregue e a branch dele."""
    repo = steps.workdir(task)
    if task["step"] == "deliver":
        return {"base": result["commit"], "ref": f"refs/heads/{result['branch']}", "patch": ""}
    steps.git(["add", "-A"], repo)
    merge = os.path.join(repo, ".git", "MERGE_HEAD")
    return {"base": steps.git(["rev-parse", "HEAD"], repo).strip(), "patch": steps.git(["diff", "--cached", "--binary", "HEAD"], repo),
            "merge_head": open(merge).read().split()[0] if os.path.exists(merge) else None}


def restore(repo: str, cp: dict, task: dict) -> None:
    """Refaz a pasta do job a partir do checkpoint (checkpoint acima), na máquina que herdou o job."""
    cfg, job = task["repo"], task["job"]
    if cp.get("ref"):
        steps.git(["fetch", "-q", "origin", cp["ref"]], repo, cfg)
        steps.git(["checkout", "-q", "-B", steps.branch(job), "FETCH_HEAD"], repo)
        return
    start = cp["base"]
    if subprocess.run(["git", "cat-file", "-e", f"{start}^{{commit}}"], cwd=repo, capture_output=True).returncode != 0:
        try:
            steps.git(["fetch", "-q", "origin", start], repo, cfg)
        except RuntimeError:
            # A base sumiu da origem (force-push na branch principal): o patch vai sobre a ponta de agora.
            start = "HEAD"
    if not steps._sobre_a_principal(repo, cp, task, start):
        steps.git(["checkout", "-q", "-B", steps.branch(job), start], repo)
        if cp.get("patch"):
            r = steps._aplicar(repo, cp["patch"])
            if r.returncode != 0:
                erro = r.stderr.decode(errors="replace")[-800:]
                if not steps.herdado(cp, task):
                    raise RuntimeError(f"o checkpoint não aplicou: {erro}")
                # A pasta herdada da tentativa anterior do item é só um atalho: sem ela, o job parte da principal, do
                # zero (DW3, 04/11: o 414 caiu em 4 s no plan com o checkpoint do fix-2 do 411, e contou como falha do item).
                steps.git(["checkout", "-q", "-f", "-B", steps.branch(job), steps.base_ref(task)], repo)
                steps.git(["clean", "-fdq"], repo)
                print(f"[worker] job {job['id']}: o checkpoint herdado ({cp.get('task_key') or '?'}) não aplica: o job parte "
                      f"da principal, do zero ({erro.strip().splitlines()[-1][:200] if erro.strip() else 'sem detalhe'})", flush=True)
                return
    if cp.get("merge_head"):
        if job.get("merge_from"):
            steps.git(["fetch", "-q", "origin", job["merge_from"]], repo, cfg)
        with open(os.path.join(repo, ".git", "MERGE_HEAD"), "w") as f:
            f.write(cp["merge_head"] + "\n")
        with open(os.path.join(repo, ".git", "MERGE_MSG"), "w") as f:
            f.write(f"Merge {job.get('merge_from') or cp['merge_head']}\n")


def herdado(cp: dict, task: dict) -> bool:
    """O checkpoint veio da tentativa anterior do item (orchestrator projetos.herdar_checkpoint marca "herdado:"), ou o
    job ainda está no plano: nenhum trabalho deste job se perde partindo do zero."""
    return str(cp.get("task_key") or "").startswith("herdado:") or task.get("step") == "plan"


def _aplicar(repo: str, patch: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "apply", "--index", "--binary", "--whitespace=nowarn", "-"], cwd=repo,
                          input=patch.encode(), capture_output=True)


def _sobre_a_principal(repo: str, cp: dict, task: dict, start: str) -> bool:
    """Job retomado com a principal à frente da base do checkpoint: o patch vai sobre a ponta da principal, quando aplica
    limpo. Sem isso o job seguia com o código e o vvbuilder.json velhos, e o diff contra a principal desfazia os commits
    dela (o job 313 do DW3, retomado depois de 8 h, com 11 commits da main "revertidos" no Revisor). Só vale quando a
    base é um commit da principal (não numa continuação, cuja branch tem commits próprios) e sem merge em andamento."""
    ponta = steps.base_ref(task)
    if cp.get("merge_head") or task["job"].get("merge_from"):
        return False
    alvo = subprocess.run(["git", "rev-parse", "-q", "--verify", f"{ponta}^{{commit}}"], cwd=repo, capture_output=True, text=True).stdout.strip()
    if not alvo or alvo == start or subprocess.run(["git", "merge-base", "--is-ancestor", start, alvo], cwd=repo).returncode != 0:
        return False
    steps.git(["checkout", "-q", "-B", steps.branch(task["job"]), alvo], repo)
    if cp.get("patch") and steps._aplicar(repo, cp["patch"]).returncode != 0:
        steps.git(["reset", "-q", "--hard", alvo], repo)
        print(f"[worker] job {task['job']['id']}: o checkpoint não aplica sobre a ponta de {ponta}; segue da base dele", flush=True)
        return False
    print(f"[worker] job {task['job']['id']}: a principal andou desde o checkpoint; o trabalho segue sobre a ponta de {ponta}", flush=True)
    return True


# Os passos que, antes de rodar, trazem a principal que andou: o Coder e o Fixer veem as correções dela, e os gates
# validam o item sobre ela. O Revisor não: ele lê o que os gates validaram.
PASSOS_COM_A_PRINCIPAL = ("code", "fix", "gates")


def atualizar_da_principal(task: dict, log: steps.Log) -> bool:
    """Job em andamento com a principal à frente: o trabalho da pasta (sem commit) vai para a ponta dela, quando aplica
    limpo; senão fica onde está e o conflito sai na entrega. O job 316 do DW3 começou às 14:33 numa main com três testes
    quebrados, a main corrigiu um deles às 14:58, e o Fixer refez a correção porque a pasta nunca buscava a main.
    Roda no worker (o fetch leva o token), antes do passo. Fora numa continuação ou com merge em andamento."""
    job, cfg = task["job"], task["repo"]
    if task["step"] not in steps.PASSOS_COM_A_PRINCIPAL or job.get("merge_from") or cfg.get("kind") == "bench":
        return False
    if not os.path.isdir(os.path.join(steps.workdir_path(task), ".git")):
        return False
    # workdir refaz o .git (sandbox.sanitize_git): ele passou pelo sandbox do agente, e o fetch leva o token.
    repo = steps.workdir(task)
    if os.path.exists(os.path.join(repo, ".git", "MERGE_HEAD")):
        return False
    try:
        steps.git(["fetch", "-q", "origin", f"+refs/heads/{cfg['default_branch']}:refs/remotes/{steps.base_ref(task)}"], repo, cfg)
    except RuntimeError as e:
        log(f"[worker] a principal não foi buscada ({str(e)[-200:]}); o passo segue sobre a base de agora")
        return False
    start = steps.git(["rev-parse", "HEAD"], repo).strip()
    alvo = subprocess.run(["git", "rev-parse", "-q", "--verify", f"{steps.base_ref(task)}^{{commit}}"], cwd=repo, capture_output=True, text=True).stdout.strip()
    if not alvo or alvo == start or subprocess.run(["git", "merge-base", "--is-ancestor", start, alvo], cwd=repo).returncode != 0:
        return False
    steps.git(["add", "-A"], repo)
    # --full-index: o --3way acha os blobs da pré-imagem pelo índice inteiro (o abreviado pode ser ambíguo num repo grande).
    patch = steps.git(["diff", "--cached", "--binary", "--full-index", "HEAD"], repo)
    steps.git(["reset", "-q", "--hard", "HEAD"], repo)
    if steps._sobre_a_principal(repo, {"patch": patch}, task, start):
        log(f"[worker] a principal andou ({start[:10]} → {alvo[:10]}): o trabalho do job segue sobre a ponta dela")
        return True
    if patch and _tres_vias(task, repo, alvo, patch, start, log):
        return True
    steps.git(["checkout", "-q", "-B", steps.branch(job), start], repo)
    if patch:
        r = steps._aplicar(repo, patch)
        if r.returncode != 0:
            raise RuntimeError(f"o trabalho do job não voltou à base dele: {r.stderr.decode(errors='replace')[-800:]}")
    log(f"[worker] a principal andou ({start[:10]} → {alvo[:10]}), mas o trabalho do job não aplica sobre ela: segue da base, e o conflito sai na entrega")
    return False


def conflitos_da_principal(repo: str) -> str:
    """Onde ficam os arquivos que _tres_vias deixou com marcadores: fora do repositório, na pasta do job (os gates leem)."""
    return os.path.join(os.path.dirname(repo), ".conflitos-da-principal.json")


def conflitos_pendentes(repo: str) -> tuple[list[str], dict] | None:
    """Os arquivos do conflito com a principal (_tres_vias) que ainda têm marcador; resolvidos todos, o registro sai."""
    import json
    try:
        with open(conflitos_da_principal(repo)) as f:
            info = json.load(f)
    except (OSError, ValueError):
        return None
    marcados = set(steps.conflict_markers(repo))
    sobra = [a for a in info.get("arquivos") or [] if a in marcados]
    if not sobra:
        os.remove(conflitos_da_principal(repo))
    return sobra, info


def aviso_conflito(arquivos: list[str], info: dict) -> str:
    """O que o Coder e o Fixer leem antes da tarefa quando a pasta tem conflito com a principal (_tres_vias)."""
    return (f"ANTES DE TUDO: a principal andou ({str(info.get('de'))[:10]} → {str(info.get('para'))[:10]}) e mudou os mesmos trechos "
            "deste job. O trabalho do job já está aplicado sobre a principal nova, mas com marcadores de conflito "
            "(<<<<<<< ======= >>>>>>>) nestes arquivos: " + ", ".join(arquivos) + ". Resolva-os juntando as duas versões, "
            "sem desfazer o que entrou na principal; os gates não passam enquanto houver marcador.\n\n")


def _tres_vias(task: dict, repo: str, alvo: str, patch: str, start: str, log: steps.Log) -> bool:
    """O trabalho do job não aplica limpo sobre a principal nova: aplica em três vias sobre ela. O que o git junta sozinho
    fica junto; o que conflita fica com os marcadores, para o passo resolver agora, na base certa (os gates acusam
    enquanto houver marcador). Antes o job seguia na base velha e o conflito só aparecia na entrega: no DW3 (job 471),
    o #99 mudou os mesmos arquivos do duelo, quatro passos rodaram sobre f3d96fd e o Fixer copiou à mão o código do #99.
    Patch que nem em três vias entra (arquivo que a principal apagou ou renomeou) volta à base, como antes."""
    import json
    r = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "apply", "--3way", "--binary", "--whitespace=nowarn", "-"],
                       cwd=repo, input=patch.encode(), capture_output=True)
    marcados = sorted(a for a in steps.git(["diff", "--name-only", "--diff-filter=U"], repo).splitlines() if a.strip())
    if r.returncode != 0 and not marcados:
        steps.git(["reset", "-q", "--hard", alvo], repo)
        return False
    steps.git(["add", "-A"], repo)  # o índice sem "unmerged": os marcadores ficam no texto, os gates conferem
    if set(marcados) - set(steps.conflict_markers(repo)):
        # Conflito sem marcador (binário): o add gravaria a versão da principal e a mudança do job sumiria em silêncio.
        steps.git(["reset", "-q", "--hard", alvo], repo)
        return False
    if marcados:
        with open(conflitos_da_principal(repo), "w") as f:
            json.dump({"de": start, "para": alvo, "arquivos": marcados}, f)
        log(f"[worker] a principal andou ({start[:10]} → {alvo[:10]}) e mudou os mesmos trechos do job: o trabalho foi "
            f"aplicado em três vias sobre ela, com conflito a resolver em {', '.join(marcados[:8])}")
    else:
        log(f"[worker] a principal andou ({start[:10]} → {alvo[:10]}): o trabalho do job entrou em três vias sobre ela, sem conflito")
    return True


def base_do_item(task: dict, repo: str) -> str:
    """De onde sai o diff do item: o ponto comum com a principal, para o diff não desfazer o que entrou nela depois que o
    job começou. Com merge da principal em andamento (resolução de conflito), a própria principal."""
    ponta = steps.base_ref(task)
    if os.path.exists(os.path.join(repo, ".git", "MERGE_HEAD")):
        return ponta
    mb = subprocess.run(["git", "merge-base", "HEAD", ponta], cwd=repo, capture_output=True, text=True).stdout.strip()
    return mb or ponta


def start_merge(repo: str, other: str, cfg: dict) -> None:
    """Job de conflito na promoção (orchestrator conflicts.py): a pasta fica com o merge de origin/<other> em andamento,
    para o agente resolver. Não refaz se o merge já está aberto, ou se a outra branch já entrou (depois da entrega)."""
    if os.path.exists(os.path.join(repo, ".git", "MERGE_HEAD")):
        return
    steps.git(["fetch", "-q", "origin", other], repo, cfg)
    if subprocess.run(["git", "merge-base", "--is-ancestor", "FETCH_HEAD", "HEAD"], cwd=repo).returncode == 0:
        return
    env = {**os.environ, **steps.GIT_ENV}
    # Com conflito o git sai com 1 e deixa os marcadores nos arquivos: é o ponto de partida do agente.
    subprocess.run(["git", "merge", "--no-ff", "--no-commit", "FETCH_HEAD"], cwd=repo, env=env, capture_output=True, text=True)


def conflict_markers(repo: str) -> list[str]:
    """Arquivos que ainda têm marcadores de conflito (linhas que começam com <<<<<<< ou >>>>>>>) ou que o git
    ainda marca como não resolvidos."""
    r = subprocess.run(["git", "grep", "-I", "-l", "-E", "^(<<<<<<<|>>>>>>>)( |$)"], cwd=repo, capture_output=True, text=True)
    u = subprocess.run(["git", "diff", "--name-only", "--diff-filter=U"], cwd=repo, capture_output=True, text=True)
    return sorted({l for l in (r.stdout + u.stdout).splitlines() if l.strip()})


def base_ref(task: dict) -> str:
    return f"origin/{task['repo']['default_branch']}"


def branch(job: dict) -> str:
    """A branch do job; numa continuação, a do job anterior (o PR é o mesmo), só se for uma branch de job."""
    cont = job.get("continue_from")
    if cont and re.fullmatch(r"vvbuilder/job-\d+", str(cont)):
        return str(cont)
    return f"vvbuilder/job-{job['id']}"
