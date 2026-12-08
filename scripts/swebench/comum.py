"""O que os scripts do SWE-bench dividem: a API do orquestrador, o conjunto (Hugging Face) e o repositório de uma
instância no commit base. Só biblioteca padrão (o harness oficial é o único que pede pacote: pip install swebench)."""

from __future__ import annotations

import json
import os
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path

URL = os.environ.get("VVBUILDER_URL", "http://localhost:8090").rstrip("/")
# O SWE-bench Verified Mini: 50 instâncias do Verified, com a mesma distribuição de dificuldade e de repositório.
CONJUNTO_HF = os.environ.get("SWE_CONJUNTO_HF", "MariusHobbhahn/swe-bench-verified-mini")
CONJUNTO = os.environ.get("SWE_CONJUNTO", "verified-mini")
CACHE = Path(os.environ.get("SWE_CACHE", Path.home() / ".cache" / "vvbuilder-swebench"))
# O que o agente pode ver de uma instância (benchmark_swe.PROIBIDOS é o resto).
PUBLICOS = ("instance_id", "repo", "base_commit", "problem_statement", "difficulty", "version", "created_at")


TOKEN = os.environ.get("VVBUILDER_SERVICO_TOKEN", "")


def api(metodo: str, caminho: str, corpo: dict | None = None, timeout: float = 120):
    """Com VVBUILDER_SERVICO_TOKEN, a API de serviço (/api/servico, de outra máquina); sem ele, o painel local."""
    headers = {"Content-Type": "application/json"} if corpo is not None else {}
    if TOKEN:
        caminho = caminho.replace("/api/benchmarks", "/api/servico/benchmarks", 1)
        headers["Authorization"] = f"Bearer {TOKEN}"
    req = urllib.request.Request(URL + caminho, method=metodo, data=json.dumps(corpo).encode() if corpo is not None else None, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        texto = r.read().decode()
    return json.loads(texto) if texto else None


# O Verified inteiro tem a dificuldade anotada (a estimativa de tempo de quem anotou); o Mini não traz a coluna.
VERIFIED_HF = "princeton-nlp/SWE-bench_Verified"


def _linhas_hf(conjunto: str) -> list[dict]:
    linhas, offset = [], 0
    while True:
        q = urllib.parse.urlencode({"dataset": conjunto, "config": "default", "split": "test", "offset": offset, "length": 100})
        with urllib.request.urlopen(f"https://datasets-server.huggingface.co/rows?{q}", timeout=60) as r:
            pagina = json.loads(r.read())
        linhas += [x["row"] for x in pagina["rows"]]
        offset += len(pagina["rows"])
        if not pagina["rows"] or offset >= pagina.get("num_rows_total", 0):
            return linhas


def com_dificuldade(linhas: list[dict], verified: list[dict]) -> list[dict]:
    """A dificuldade de cada instância pelo Verified inteiro, quando a linha não traz (só esse campo é copiado)."""
    nivel = {x["instance_id"]: x.get("difficulty") for x in verified}
    return [x if x.get("difficulty") else {**x, "difficulty": nivel.get(x["instance_id"])} for x in linhas]


def instancias(forcar: bool = False) -> list[dict]:
    """O conjunto inteiro (com a resposta, que fica só nesta máquina, para o harness), em cache local."""
    arq = CACHE / f"{CONJUNTO}.jsonl"
    if arq.exists() and not forcar:
        linhas = [json.loads(x) for x in arq.read_text().splitlines() if x.strip()]
        if all(x.get("difficulty") for x in linhas):
            return linhas
    else:
        linhas = _linhas_hf(CONJUNTO_HF)
    if not all(x.get("difficulty") for x in linhas) and CONJUNTO_HF != VERIFIED_HF:
        linhas = com_dificuldade(linhas, _linhas_hf(VERIFIED_HF))
    CACHE.mkdir(parents=True, exist_ok=True)
    arq.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in linhas))
    return linhas


def publico(inst: dict) -> dict:
    return {k: inst[k] for k in PUBLICOS if inst.get(k) is not None}


def git(*args: str, cwd: str | Path, timeout: int = 900) -> str:
    r = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=cwd, capture_output=True, text=True, timeout=timeout,
                       env={**os.environ, "GIT_AUTHOR_NAME": "swe", "GIT_AUTHOR_EMAIL": "swe@local", "GIT_COMMITTER_NAME": "swe",
                            "GIT_COMMITTER_EMAIL": "swe@local"})
    if r.returncode != 0:
        raise RuntimeError(f"git {args[0]}: {r.stderr.strip()[-800:]}")
    return r.stdout


def repo_no_commit(inst: dict, destino: Path) -> Path:
    """O repositório no commit base, só aquele commit (como o worker faz no braço da esteira: worker swe.py)."""
    destino.mkdir(parents=True, exist_ok=True)
    git("init", "-q", "-b", "main", cwd=destino)
    git("fetch", "-q", "--depth", "1", "--no-tags", f"https://github.com/{inst['repo']}.git", inst["base_commit"], cwd=destino)
    git("checkout", "-q", "-B", "main", inst["base_commit"], cwd=destino)
    return destino


def diff(repo: Path, base: str) -> str:
    git("add", "-A", cwd=repo)
    return git("diff", "--cached", "--no-color", base, cwd=repo)
