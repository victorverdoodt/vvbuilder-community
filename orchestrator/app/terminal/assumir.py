#!/usr/bin/env python3
"""Assumir um job do VVBuilder no terminal e devolver à esteira (orchestrator app/assumir.py). Só biblioteca padrão:
roda solto, sem o vvbuilder-community clonado (curl <orquestrador>/api/assumir.py | python3 - <job>).

    python3 assumir.py 123                 na pasta do repositório: assume o job 123, cria a pasta de trabalho
                                           ../<repo>-job-123 (worktree na branch vvbuilder/job-123) com o checkpoint
                                           dele e abre a CLI do job (claude, codex, gemini ou opencode) com o contexto
    python3 assumir.py 123 --cli nenhuma   só a pasta e o contexto, sem abrir CLI
    python3 assumir.py devolver            na pasta de trabalho: manda o que mudou e o job volta nos gates
    python3 assumir.py soltar 123          desiste sem mudar nada: o job fica como estava

A CLI abre com o login que você já fez nela (a sua assinatura, sem chave de API); o script não lê nem passa credencial.
O contexto (pedido, plano, o que os gates e o Revisor acusaram, as últimas ações do agente) fica em
.vvbuilder/job-<id>.md, fora do Git (info/exclude). VVBUILDER_URL troca o endereço padrão (http://localhost:8090).
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request

PASTA = ".vvbuilder"
PROMPT = ("Você está continuando o job #{id} do VVBuilder na máquina da pessoa, junto com ela. Leia antes o contexto em "
          "{arquivo}: o pedido, o plano, o que os gates e o Revisor acusaram e as últimas ações do agente. A pasta já tem o "
          "que os agentes fizeram (sem commit). Não faça commit, push nem PR: quando a pessoa terminar, ela devolve o job "
          "à esteira com `python3 assumir.py devolver`, e os gates rodam com o que estiver aqui. Comece dizendo em poucas "
          "linhas onde o job parou e o que você sugere fazer.")


class Erro(Exception):
    pass


def api(url: str, metodo: str, caminho: str, corpo: dict | None = None) -> dict:
    dados = json.dumps(corpo).encode() if corpo is not None else None
    req = urllib.request.Request(url.rstrip("/") + caminho, data=dados, method=metodo,
                                 headers={"content-type": "application/json"} if dados is not None else {})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            detalhe = json.loads(e.read()).get("detail")
        except ValueError:
            detalhe = None
        raise Erro(f"{metodo} {caminho}: HTTP {e.code}{': ' + str(detalhe) if detalhe else ''}") from None
    except urllib.error.URLError as e:
        raise Erro(f"o orquestrador não respondeu em {url} ({e.reason}); use --url ou VVBUILDER_URL") from None


def ler(caminho: str) -> str:
    with open(caminho, encoding="utf-8") as f:
        return f.read()


def git(args: list[str], cwd: str, entrada: bytes | None = None, ok: bool = False) -> str:
    r = subprocess.run(["git", *args], cwd=cwd, input=entrada, capture_output=True)
    if r.returncode != 0 and not ok:
        raise Erro(f"git {' '.join(args[:3])}: {r.stderr.decode(errors='replace').strip()[-600:]}")
    return r.stdout.decode(errors="replace") if r.returncode == 0 else ""


def topo(pasta: str) -> str:
    t = git(["rev-parse", "--show-toplevel"], pasta, ok=True).strip()
    if not t:
        raise Erro(f"{os.path.abspath(pasta)} não é um repositório Git: rode na pasta do repositório do job")
    return t


def quem(repo: str) -> str:
    return git(["config", "user.name"], repo, ok=True).strip() or getpass.getuser()


def excluir(repo: str) -> None:
    """A pasta .vvbuilder/ fica fora do Git (info/exclude do repositório, que vale para os worktrees)."""
    caminho = git(["rev-parse", "--git-common-dir"], repo).strip()
    caminho = os.path.join(caminho if os.path.isabs(caminho) else os.path.join(repo, caminho), "info", "exclude")
    os.makedirs(os.path.dirname(caminho), exist_ok=True)
    atual = ler(caminho) if os.path.exists(caminho) else ""
    if f"/{PASTA}/" not in atual.split("\n"):
        with open(caminho, "a", encoding="utf-8") as f:
            f.write(("" if atual.endswith("\n") or not atual else "\n") + f"/{PASTA}/\n")


def tem_commit(repo: str, sha: str) -> bool:
    return subprocess.run(["git", "cat-file", "-e", sha + "^{commit}"], cwd=repo, capture_output=True).returncode == 0


def garantir_base(repo: str, base: str) -> None:
    if tem_commit(repo, base):
        return
    git(["fetch", "-q", "origin", base], repo, ok=True)
    if not tem_commit(repo, base):
        raise Erro(f"o commit de base {base[:12]} não está neste repositório nem no origin: traga a branch principal "
                   "(git fetch) ou rode na pasta do repositório certo")


def preparar(repo: str, p: dict, destino: str | None) -> str:
    """A pasta de trabalho: um worktree na base do checkpoint, com o patch aplicado (sem commit), e o contexto."""
    job, cp = p["job"], p["checkpoint"]
    branch = f"vvbuilder/job-{job['id']}"
    pasta = os.path.abspath(destino or os.path.join(os.path.dirname(repo), f"{os.path.basename(repo)}-job-{job['id']}"))
    marca = os.path.join(pasta, PASTA, "job.json")
    if os.path.exists(marca):
        antes = json.loads(ler(marca))
        if antes.get("versao") == cp["versao"]:
            print(f"A pasta {pasta} já tem este checkpoint: continuando nela.")
            escrever(pasta, p, antes.get("url"))
            return pasta
        raise Erro(f"{pasta} tem um checkpoint mais velho do job; devolva ou apague a pasta (git worktree remove) antes")
    if os.path.exists(pasta) and os.listdir(pasta):
        raise Erro(f"{pasta} já existe e não é deste job: use --pasta")
    garantir_base(repo, cp["base"])
    excluir(repo)
    git(["worktree", "add", "-q", "-f", "-B", branch, pasta, cp["base"]], repo)
    if cp["patch"]:
        patch = cp["patch"] if cp["patch"].endswith("\n") else cp["patch"] + "\n"
        git(["apply", "--index", "--binary", "--whitespace=nowarn"], pasta, entrada=patch.encode())
    return pasta


def escrever(pasta: str, p: dict, url: str | None) -> str:
    os.makedirs(os.path.join(pasta, PASTA), exist_ok=True)
    arquivo = os.path.join(PASTA, f"job-{p['job']['id']}.md")
    with open(os.path.join(pasta, arquivo), "w", encoding="utf-8") as f:
        f.write(p["contexto"].rstrip() + "\n")
    with open(os.path.join(pasta, PASTA, "job.json"), "w", encoding="utf-8") as f:
        json.dump({"job": p["job"]["id"], "url": url, "base": p["checkpoint"]["base"], "versao": p["checkpoint"]["versao"],
                   "agente": p.get("agente")}, f, indent=2)
    return arquivo


def comando_cli(cli: str, prompt: str) -> list[str]:
    """A CLI interativa, com a primeira mensagem: cada uma tem o seu jeito de receber o prompt inicial."""
    if cli == "gemini":
        return ["gemini", "-i", prompt]
    if cli == "opencode":
        return ["opencode", "--prompt", prompt]
    return [cli, prompt]  # claude e codex


def assumir(a) -> int:
    repo = topo(a.repo)
    por = a.por or quem(repo)
    p = api(a.url, "POST", f"/api/jobs/{a.job}/assumir", {"por": por})
    print(f"Job #{p['job']['id']} ({p['job']['repo']}) com {por} no terminal.")
    nome = os.path.basename(repo)
    if p["repo"]["name"] not in (nome, nome.removesuffix(".git")):
        print(f"Aviso: o job é do repositório {p['repo']['name']} e esta pasta é {nome}.")
    pasta = preparar(repo, p, a.pasta)
    arquivo = escrever(pasta, p, a.url)
    print(f"Pasta de trabalho: {pasta} (branch vvbuilder/job-{p['job']['id']}, sem commit)")
    print(f"Contexto do job:   {os.path.join(pasta, arquivo)}")
    cli = a.cli or p.get("cli")
    prompt = PROMPT.format(id=p["job"]["id"], arquivo=arquivo)
    if not cli or cli == "nenhuma":
        print("Abra a sua CLI nessa pasta e peça para ler o contexto.")
    elif shutil.which(cli) is None:
        print(f"A CLI do job ({cli}) não está instalada aqui: abra a que tiver nessa pasta (--cli claude|codex|gemini|opencode).")
    else:
        print(f"Abrindo {cli} com o seu login. Ao sair dela, o job continua com você até devolver.\n")
        subprocess.run(comando_cli(cli, prompt), cwd=pasta)
    print(f"\nPara devolver à esteira: cd {pasta} && python3 assumir.py devolver"
          f"\nPara desistir sem mudar nada: python3 assumir.py soltar {p['job']['id']}")
    return 0


def devolver(a) -> int:
    pasta = topo(a.repo)
    marca = os.path.join(pasta, PASTA, "job.json")
    if not os.path.exists(marca):
        raise Erro(f"{pasta} não é uma pasta de job assumido (falta {PASTA}/job.json): rode na pasta de trabalho")
    m = json.loads(ler(marca))
    url = a.url_dada or m.get("url") or a.url
    git(["add", "-A"], pasta)
    patch = git(["diff", "--cached", "--binary", m["base"]], pasta)
    r = api(url, "POST", f"/api/jobs/{m['job']}/devolver",
            {"por": a.por or quem(pasta), "versao": m["versao"], "base": m["base"], "patch": patch})
    if not r.get("mudou"):
        print(f"Nada mudou em relação ao checkpoint: o job #{m['job']} foi solto como estava.")
    else:
        print(f"Job #{m['job']} devolvido ({r.get('arquivos')} arquivo(s)): os gates rodam com o que você mudou.")
    os.remove(marca)
    print(f"A pasta pode sair: git worktree remove --force {pasta}")
    return 0


def soltar(a) -> int:
    api(a.url, "DELETE", f"/api/jobs/{a.job}/assumir", {"por": a.por or getpass.getuser()})
    print(f"Job #{a.job} solto: fica como estava.")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    ap = argparse.ArgumentParser(prog="assumir.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("--url", default=None, help="o orquestrador (padrão: VVBUILDER_URL ou http://localhost:8090)")
    ap.add_argument("--por", default=None, help="quem assume (padrão: o user.name do Git)")
    ap.add_argument("--repo", default=".", help="a pasta do repositório (ou a de trabalho, no devolver)")
    acao = argv[0] if argv and argv[0] in ("devolver", "soltar") else "assumir"
    if acao != "assumir":
        argv = argv[1:]
    if acao in ("assumir", "soltar"):
        ap.add_argument("job", type=int)
    if acao == "assumir":
        ap.add_argument("--pasta", default=None, help="onde criar a pasta de trabalho (padrão: ../<repo>-job-<id>)")
        ap.add_argument("--cli", default=None, choices=["claude", "codex", "gemini", "opencode", "nenhuma"])
    a = ap.parse_args(argv)
    a.url_dada = a.url
    a.url = a.url or os.environ.get("VVBUILDER_URL") or "http://localhost:8090"
    try:
        return {"assumir": assumir, "devolver": devolver, "soltar": soltar}[acao](a)
    except Erro as e:
        print(f"erro: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
