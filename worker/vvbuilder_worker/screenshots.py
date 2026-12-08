"""Capturas de tela como evidência: o agente pede, os gates tiram, a entrega põe no PR.

O agente (Coder ou Fixer) escreve o pedido em .vvbuilder/capturas.json, que nunca entra no commit:

  {"capturas": [
    {"nome": "lista-pacientes", "descricao": "Lista com o filtro novo", "caminho": "/pacientes?busca=ana",
     "dispositivo": "desktop" | "celular", "largura": 1280, "altura": 800,
     "elemento": "[data-testid=filtro]",            (sem elemento: a página inteira)
     "esperar": "text=Pacientes",
     "acoes": [{"clicar": "..."}, {"preencher": ["seletor", "valor"]}, {"esperar": "..."}, {"pausa": 500}],
     "sessionStorage": {"chave": "valor"}, "localStorage": {...},
     "respostas": [{"url": "**/contas/eu", "metodo": "GET", "status": 200, "json": {...}}]}
  ]}

Nos gates, com a aplicação de pé, o Playwright (capture.mjs) abre cada página e salva o PNG em ../capturas/; pedido que
falha (seletor que não aparece, página que não abre) reprova o gate e volta para o Fixer. Na entrega, as imagens vão
para a branch vvbuilder/evidencias do repositório (fora da branch do código, com [skip ci]) e o corpo do PR as mostra.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
from typing import Callable

from .util import run

REQUEST = ".vvbuilder/capturas.json"
BRANCH = "vvbuilder/evidencias"
SCRIPT = os.path.join(os.path.dirname(__file__), "capture.mjs")
MAX_SHOTS = 12
MAX_PANEL_BYTES = 3_000_000
_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,59}$")

Log = Callable[[str], None]


class RequestError(Exception):
    pass


def ignore_request(repo: str) -> None:
    """O pedido fica na pasta do repositório para o agente ler e mudar, mas o git não o vê (nem no diff nem no commit)."""
    path = os.path.join(repo, ".git", "info", "exclude")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    current = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
    if "/.vvbuilder/" not in current.splitlines():
        with open(path, "a", encoding="utf-8") as f:
            f.write(("\n" if current and not current.endswith("\n") else "") + "/.vvbuilder/\n")


def load_request(repo: str) -> list[dict] | None:
    """As capturas pedidas, validadas; None quando o agente não pediu nenhuma."""
    path = os.path.join(repo, REQUEST)
    if not os.path.exists(path):
        return None
    try:
        data = json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise RequestError(f"{REQUEST} inválido: {e}") from None
    shots = data.get("capturas") if isinstance(data, dict) else None
    if not isinstance(shots, list):
        raise RequestError(f"{REQUEST}: falta a lista capturas")
    if not shots:
        return None
    if len(shots) > MAX_SHOTS:
        raise RequestError(f"{REQUEST}: no máximo {MAX_SHOTS} capturas por job (pediu {len(shots)})")
    seen: set[str] = set()
    for i, s in enumerate(shots):
        where = f"{REQUEST}: capturas[{i}]"
        if not isinstance(s, dict):
            raise RequestError(f"{where} deve ser um objeto")
        name = s.get("nome")
        if not isinstance(name, str) or not _NAME.match(name):
            raise RequestError(f"{where}.nome deve ter só letras minúsculas, números e hífen (ex.: lista-pacientes)")
        if name in seen:
            raise RequestError(f"{where}.nome {name!r} repetido")
        seen.add(name)
        if not isinstance(s.get("caminho"), str) or not s["caminho"].startswith("/"):
            raise RequestError(f"{where}.caminho deve começar com / (o caminho da página na aplicação)")
        if s.get("dispositivo") not in (None, "desktop", "celular"):
            raise RequestError(f"{where}.dispositivo deve ser desktop ou celular")
        for k in ("largura", "altura"):
            if k in s and not (isinstance(s[k], int) and 200 <= s[k] <= 4000):
                raise RequestError(f"{where}.{k} deve ser um inteiro entre 200 e 4000")
    return shots


def shots_dir(repo: str) -> str:
    return os.path.abspath(os.path.join(repo, "..", "capturas"))


def capture(repo: str, base_url: str, log: Log, upload: Callable[[str, str, str], None]) -> dict | None:
    """O gate das capturas: None sem pedido; senão {"ok", "output", "shots"}. As imagens ficam em ../capturas/ (só as
    da última rodada) e vão para o painel como artefatos."""
    try:
        shots = load_request(repo)
    except RequestError as e:
        return {"ok": False, "output": str(e)}
    if shots is None:
        return None
    log(f"== Gate 4: {len(shots)} captura(s) de tela pedida(s) pelo agente ({REQUEST})")
    out = shots_dir(repo)
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    spec_path = os.path.join(out, "pedido.json")
    with open(spec_path, "w", encoding="utf-8") as f:
        json.dump({"baseUrl": base_url, "outDir": out, "capturas": shots}, f)
    code, text = run(["node", SCRIPT, spec_path], repo, log, timeout=60 + 45 * len(shots))
    results = _last_json_list(text)
    by_name = {r.get("nome"): r for r in results}
    done, errors = [], []
    for s in shots:
        r = by_name.get(s["nome"]) or {"ok": False, "erro": "o Playwright não chegou nesta captura"}
        if not r.get("ok"):
            errors.append(f"{s['nome']} ({s['caminho']}): {r.get('erro')}")
            continue
        file = os.path.join(out, f"{s['nome']}.png")
        size = os.path.getsize(file)
        if size <= MAX_PANEL_BYTES:
            upload(f"{s['nome']}.png", "screenshot", "data:image/png;base64," + base64.b64encode(open(file, "rb").read()).decode())
        done.append({**{k: s[k] for k in ("nome", "caminho") if k in s}, "descricao": str(s.get("descricao") or ""),
                     "elemento": s.get("elemento"), "dispositivo": s.get("dispositivo") or "desktop", "bytes": size})
    with open(os.path.join(out, "capturas.json"), "w", encoding="utf-8") as f:
        json.dump(done, f, ensure_ascii=False)
    if code != 0 and not results:
        errors.append(f"o Playwright saiu com {code}: {text[-1500:]}")
    ok = not errors
    output = (f"{len(done)} captura(s) salvas" + ("" if ok else ":\n" + "\n".join(errors)))
    return {"ok": ok, "output": output, "shots": done}


def _last_json_list(text: str) -> list[dict]:
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith("["):
            try:
                data = json.loads(line)
            except ValueError:
                continue
            if isinstance(data, list):
                return [d for d in data if isinstance(d, dict)]
    return []


def captured(repo: str) -> list[dict]:
    """As capturas da última rodada de gates (a que passou, quando a entrega roda)."""
    path = os.path.join(shots_dir(repo), "capturas.json")
    if not os.path.exists(path):
        return []
    return [s for s in json.load(open(path, encoding="utf-8")) if os.path.exists(os.path.join(shots_dir(repo), f"{s['nome']}.png"))]


def publish(repo: str, job_id: int, git: Callable[..., str], auth: dict, env: dict[str, str], log: Log) -> dict | None:
    """Põe as imagens em job-<id>/ na branch de evidências (um commit novo sobre a ponta dela, sem checkout) e devolve
    o commit e os caminhos, para o corpo do PR apontar para elas. A branch não tem histórico em comum com o código."""
    shots = captured(repo)
    if not shots:
        return None
    folder = f"job-{job_id}"
    for attempt in range(4):
        tip = None
        try:
            git(["fetch", "-q", "origin", f"+refs/heads/{BRANCH}:refs/vvbuilder/evidencias"], repo, auth)
            tip = git(["rev-parse", "refs/vvbuilder/evidencias"], repo).strip()
        except RuntimeError:
            tip = None  # a branch ainda não existe: o primeiro commit não tem pai
        index = os.path.join(repo, "..", "evidencias.index")
        if os.path.exists(index):
            os.remove(index)
        ienv = {**os.environ, **env, "GIT_INDEX_FILE": os.path.abspath(index)}

        def plumb(args: list[str], stdin: str | None = None) -> str:
            r = subprocess.run(["git", *args], cwd=repo, env=ienv, capture_output=True, text=True, input=stdin)
            if r.returncode != 0:
                raise RuntimeError(f"git {args[0]} falhou: {r.stderr.strip()[-800:]}")
            return r.stdout.strip()

        if tip:
            plumb(["read-tree", tip])
            # Job retomado: a pasta dele é refeita do zero.
            plumb(["rm", "-r", "-q", "--cached", "--ignore-unmatch", folder])
        files = []
        for s in shots:
            blob = plumb(["hash-object", "-w", os.path.join(shots_dir(repo), f"{s['nome']}.png")])
            path = f"{folder}/{s['nome']}.png"
            plumb(["update-index", "--add", "--cacheinfo", f"100644,{blob},{path}"])
            files.append({**s, "path": path})
        tree = plumb(["write-tree"])
        commit = plumb(["commit-tree", tree, *(["-p", tip] if tip else []), "-m", f"Capturas do job #{job_id} [skip ci]"])
        os.remove(index)
        try:
            git(["push", "-q", "origin", f"{commit}:refs/heads/{BRANCH}"], repo, auth)
        except RuntimeError as e:
            # Outro job publicou ao mesmo tempo: refaz sobre a ponta nova.
            log(f"[evidências] a branch {BRANCH} andou ({str(e)[-200:]}); tentando de novo")
            continue
        log(f"[evidências] {len(files)} captura(s) em {BRANCH}/{folder} @ {commit[:10]}")
        return {"branch": BRANCH, "commit": commit, "files": files}
    raise RuntimeError(f"não consegui publicar as capturas na branch {BRANCH} depois de 4 tentativas")

