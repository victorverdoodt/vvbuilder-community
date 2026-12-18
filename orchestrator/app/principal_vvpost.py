"""A principal dos repositórios que vêm do VVPost (kind "vvpost", repo_vvpost.py) no próprio orquestrador, para o
projeto rodar sem GitHub: o backlog é lido daqui e o item aprovado entra aqui.

A fonte continua sendo a corrente de bundles do banco (repo_bundles): o workspace do VVPost manda a principal, e o que o
VVBuilder junta (o commit inicial do repositório vazio, cada item do projeto) entra na mesma corrente com origem
"vvbuilder". Os workers aplicam a corrente no bare deles antes de cada passo (worker repo_vvpost.sincronizar), e o
workspace traz a principal de volta por GET /api/repos/{nome}/vvpost/principal. O repositório bare daqui é só cache: se
refaz a partir do banco quando falta ou não confere com ele.

O merge é o do GitHub (squash): `git merge-tree --write-tree` monta a árvore sem pasta de trabalho, e o commit novo tem
a principal como único pai. Conflito devolve ErroPrincipal com status 409, como o 405/409 do GitHub, e o projeto segue
o caminho de sempre do conflito.
"""

from __future__ import annotations

import fcntl
import os
import re
import shutil
import subprocess
import tempfile
import threading
from contextlib import contextmanager

from . import db, github

# A pasta dos repositórios bare (cache). Os testes trocam.
PASTA = os.path.join(tempfile.gettempdir(), "vvbuilder-principal")
MARCA = "vvbuilder-bundle"
AUTOR = {"GIT_AUTHOR_NAME": "VVBuilder", "GIT_AUTHOR_EMAIL": "vvbuilder@localhost",
         "GIT_COMMITTER_NAME": "VVBuilder", "GIT_COMMITTER_EMAIL": "vvbuilder@localhost"}
GITIGNORE_VAZIO = """# Fora do repositório: a entrada do usuário, os arquivos do job e as dependências.
/entrada/
.vvbuilder/
node_modules/
__pycache__/
.venv/
"""

_travas: dict[int, threading.Lock] = {}
_travas_lock = threading.Lock()


class ErroPrincipal(github.GitHubError):
    """Erro da principal do VVPost com o mesmo jeito do erro do GitHub (status 409 é conflito, 404 é arquivo que não
    existe), para quem já trata o GitHub tratar este também."""


def _git(args: list[str], cwd: str, env: dict | None = None, ok: tuple[int, ...] = (0,)) -> subprocess.CompletedProcess:
    r = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "pack.threads=1", "-c", "gc.auto=0", "-c", "maintenance.auto=false", *args], cwd=cwd, capture_output=True,
                       env={**os.environ, "GIT_TERMINAL_PROMPT": "0", **AUTOR, **(env or {})})
    if r.returncode not in ok:
        raise ErroPrincipal(f"git {args[0]} falhou: {r.stderr.decode(errors='replace').strip()[-400:]}")
    return r


def _saida(args: list[str], cwd: str) -> str:
    return _git(args, cwd).stdout.decode(errors="replace").strip()


def caminho(repo: dict) -> str:
    return os.path.join(PASTA, f"{int(repo['id'])}-{re.sub(r'[^A-Za-z0-9._-]', '_', repo['name'])}.git")


@contextmanager
def trava(repo_id: int):
    """Uma mudança por vez na principal de um repositório: entre as threads daqui e entre processos na mesma máquina."""
    with _travas_lock:
        t = _travas.setdefault(int(repo_id), threading.Lock())
    with t:
        os.makedirs(PASTA, exist_ok=True)
        with open(os.path.join(PASTA, f"{int(repo_id)}.lock"), "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            yield


def _repo(repo: dict) -> dict:
    """O repositório com id, name, kind e default_branch (quem chama pode ter lido só parte)."""
    if repo.get("id") and repo.get("name") and repo.get("default_branch"):
        return repo
    r = db.one("SELECT id, name, kind, default_branch FROM repos WHERE name = %s", repo.get("name"))
    if not r:
        raise ErroPrincipal(f"repositório {repo.get('name')} não cadastrado", 404)
    return r


def _marca(bare: str) -> int:
    try:
        with open(os.path.join(bare, MARCA), encoding="utf-8") as f:
            return int(f.read().strip() or 0)
    except (OSError, ValueError):
        return 0


def _marcar(bare: str, bundle_id: int) -> None:
    with open(os.path.join(bare, MARCA), "w", encoding="utf-8") as f:
        f.write(str(bundle_id))


def _aplicar(bare: str, dados: bytes, ref: str, destino: str | None = None) -> None:
    with tempfile.NamedTemporaryFile(suffix=".bundle", dir=PASTA) as f:
        f.write(dados)
        f.flush()
        _git(["fetch", "-q", "--no-tags", "--force", f.name, f"+refs/heads/{ref}:{destino or f'refs/heads/{ref}'}"], bare)


def _atualizar(repo: dict) -> str | None:
    """Aplica no bare os bundles que ele ainda não tem (com a trava). Devolve o commit da principal, ou None sem nada."""
    bare = caminho(repo)
    marca = _marca(bare) if os.path.isdir(bare) else 0
    if marca and not db.one("SELECT id FROM repo_bundles WHERE repo_id = %s AND id = %s", repo["id"], marca):
        marca = 0  # a marca é de outro banco (ou o bundle sumiu): refaz do zero
    if not marca:
        shutil.rmtree(bare, ignore_errors=True)
    if not os.path.isdir(bare):
        os.makedirs(PASTA, exist_ok=True)
        _git(["init", "-q", "--bare", "-b", repo["default_branch"], bare], PASTA)
    for b in db.q("SELECT id, ref, data FROM repo_bundles WHERE repo_id = %s AND id > %s ORDER BY id", repo["id"], marca):
        _aplicar(bare, bytes(b["data"]), b["ref"])
        _marcar(bare, b["id"])
    r = _git(["rev-parse", "-q", "--verify", f"refs/heads/{repo['default_branch']}^{{commit}}"], bare, ok=(0, 1))
    return r.stdout.decode().strip() or None


def head(repo: dict) -> str | None:
    repo = _repo(repo)
    with trava(repo["id"]):
        return _atualizar(repo)


def ler(repo: dict, arquivo: str) -> str:
    """Um arquivo da principal (o backlog, o vvbuilder.json). 404 sem ele ou sem principal."""
    repo = _repo(repo)
    with trava(repo["id"]):
        principal = _atualizar(repo)
        if not principal:
            raise ErroPrincipal(f"o repositório {repo['name']} ainda não tem a principal (o VVPost não mandou)", 404)
        r = _git(["show", f"{principal}:{arquivo}"], caminho(repo), ok=(0, 128))
        if r.returncode:
            raise ErroPrincipal(f"{arquivo} não está na {repo['default_branch']} de {repo['name']}", 404)
        return r.stdout.decode()


def _publicar(repo: dict, antes: str | None, depois: str) -> int:
    """A principal nova entra na corrente de bundles (origem vvbuilder): os workers e o workspace a recebem dali."""
    bare, ref = caminho(repo), repo["default_branch"]
    with tempfile.TemporaryDirectory(dir=PASTA) as pasta:
        arquivo = os.path.join(pasta, "p.bundle")
        _git(["bundle", "create", "-q", arquivo, f"refs/heads/{ref}", *([f"^{antes}"] if antes else [])], bare)
        with open(arquivo, "rb") as f:
            dados = f.read()
    row = db.one("""INSERT INTO repo_bundles (repo_id, ref, head, since, data, origem) VALUES (%s, %s, %s, %s, %s, 'vvbuilder')
                    RETURNING id""", repo["id"], ref, depois, antes, dados)
    _marcar(bare, row["id"])
    return row["id"]


def iniciar_vazio(repo: dict) -> str | None:
    """O repositório sem nenhum commit ganha o commit inicial (um .gitignore e o README), feito aqui, para o projeto do
    zero ter de onde sair. Devolve o commit, ou None quando a principal já existe."""
    repo = _repo(repo)
    with trava(repo["id"]):
        if _atualizar(repo):
            return None
        bare = caminho(repo)
        nome = repo["name"]
        readme = f"# {nome}\n\nRepositório começado pelo VVBuilder a partir do VVPost.\n"

        def blob(texto: str) -> str:
            return subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=bare, input=texto.encode(), capture_output=True,
                                  check=True).stdout.decode().strip()

        entradas = f"100644 blob {blob(GITIGNORE_VAZIO)}\t.gitignore\n100644 blob {blob(readme)}\tREADME.md\n"
        arvore = subprocess.run(["git", "mktree"], cwd=bare, input=entradas.encode(), capture_output=True, check=True).stdout.decode().strip()
        commit = _saida(["commit-tree", arvore, "-m", "Estado inicial"], bare)
        _git(["update-ref", f"refs/heads/{repo['default_branch']}", commit, ""], bare)
        _publicar(repo, None, commit)
        db.log("connections", f"{nome}: repositório começado vazio pelo VVBuilder ({commit[:10]})")
        return commit


def juntar(repo: dict, job_id: int, titulo: str) -> dict:
    """O branch entregue do job (job_bundles, que o worker manda no deliver) entra na principal em squash. Devolve
    {"commit", "ja_estava"}; conflito é ErroPrincipal 409."""
    repo = _repo(repo)
    job = db.one("SELECT branch, head, data FROM job_bundles WHERE job_id = %s", job_id)
    if not job:
        raise ErroPrincipal(f"o job #{job_id} não mandou a branch entregue", 404)
    with trava(repo["id"]):
        principal = _atualizar(repo)
        if not principal:
            raise ErroPrincipal(f"o repositório {repo['name']} não tem a principal", 404)
        bare = caminho(repo)
        ref_job = f"refs/vvbuilder/job-{int(job_id)}"
        _aplicar(bare, bytes(job["data"]), job["branch"], ref_job)
        if not _git(["merge-base", "--is-ancestor", job["head"], principal], bare, ok=(0, 1)).returncode:
            return {"commit": principal, "ja_estava": True}
        r = _git(["merge-tree", "--write-tree", "--name-only", "--no-messages", principal, job["head"]], bare, ok=(0, 1))
        linhas = r.stdout.decode(errors="replace").split("\n")
        if r.returncode:
            arquivos = [x for x in linhas[1:] if x.strip()]
            raise ErroPrincipal(f"conflito com a {repo['default_branch']} em {', '.join(arquivos[:20]) or 'arquivos do job'}", 409)
        arvore = linhas[0].strip()
        if arvore == _saida(["rev-parse", f"{principal}^{{tree}}"], bare):
            return {"commit": principal, "ja_estava": True}
        commit = _saida(["commit-tree", arvore, "-p", principal, "-m", f"{titulo} (job #{job_id})"], bare)
        _git(["update-ref", f"refs/heads/{repo['default_branch']}", commit, principal], bare)
        _publicar(repo, principal, commit)
        return {"commit": commit, "ja_estava": False}


def bundle_completo_do_job(repo: dict, job_id: int) -> bytes | None:
    """A branch entregue do job com todo o histórico, num bundle sem pré-requisito: para o workspace que não tem a base
    do bundle do job (o commit inicial ou um item que o VVBuilder juntou e a pasta nunca trouxe). None sem a branch."""
    repo = _repo(repo)
    job = db.one("SELECT branch, data FROM job_bundles WHERE job_id = %s", job_id)
    if not job:
        return None
    with trava(repo["id"]):
        _atualizar(repo)
        bare = caminho(repo)
        ref = f"refs/heads/{job['branch']}"
        _aplicar(bare, bytes(job["data"]), job["branch"], ref)
        try:
            with tempfile.TemporaryDirectory(dir=PASTA) as pasta:
                arquivo = os.path.join(pasta, "completo.bundle")
                _git(["bundle", "create", "-q", arquivo, ref], bare)
                with open(arquivo, "rb") as f:
                    return f.read()
        finally:
            _git(["update-ref", "-d", ref], bare, ok=(0, 1))


def contem_o_juntado(repo: dict, dados: bytes, ref: str) -> str | None:
    """O envio inteiro do workspace (sem since) que não traz o último commit que o VVBuilder juntou apagaria o que os
    itens entregaram: devolve esse commit, para a recusa. None quando o envio o contém ou quando não há nada juntado."""
    repo = _repo(repo)
    ultimo = db.one("SELECT head FROM repo_bundles WHERE repo_id = %s AND origem = 'vvbuilder' ORDER BY id DESC LIMIT 1", repo["id"])
    if not ultimo:
        return None
    with trava(repo["id"]):
        _atualizar(repo)
        bare = caminho(repo)
        entrada = "refs/vvbuilder/entrada"
        try:
            _aplicar(bare, dados, ref, entrada)
        except ErroPrincipal:
            return ultimo["head"]  # nem aplica (outra história sem base aqui): não contém
        try:
            contem = not _git(["merge-base", "--is-ancestor", ultimo["head"], entrada], bare, ok=(0, 1)).returncode
        finally:
            _git(["update-ref", "-d", entrada], bare, ok=(0, 1))
        return None if contem else ultimo["head"]


def bundle_da_principal(repo: dict) -> tuple[str, bytes] | None:
    """A principal inteira num bundle de uma ref só, para o workspace trazer (vvpost.repo.receive)."""
    repo = _repo(repo)
    with trava(repo["id"]):
        principal = _atualizar(repo)
        if not principal:
            return None
        with tempfile.TemporaryDirectory(dir=PASTA) as pasta:
            arquivo = os.path.join(pasta, "principal.bundle")
            _git(["bundle", "create", "-q", arquivo, f"refs/heads/{repo['default_branch']}"], caminho(repo))
            with open(arquivo, "rb") as f:
                return principal, f.read()
