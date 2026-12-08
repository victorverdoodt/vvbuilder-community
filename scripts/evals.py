"""A rodada dos evals de prompt (orchestrator/app/evals.py), com a CLI desta máquina: gasta tokens, então é manual.

Cada caso vira um repositório git temporário com os arquivos dele (no critique, a mudança fica no índice, como o worker
deixa para o Revisor), o prompt real é montado por evals.montar, e a CLI roda pelo mesmo run_agent do worker. Cada caso
roda --amostras vezes e falha quando metade ou mais falha. O resultado se compara com a linha de base do mesmo agente e
modelo (orchestrator/evals/linhas/); --gravar troca a linha de base pelo resultado desta rodada.

    python3 scripts/evals.py --agente claude-code --modelo claude-haiku-5-5 --amostras 3
    python3 scripts/evals.py --agente opencode --modelo opencode-go/deepseek-v4-flash --caso plano-ja-feito
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(RAIZ / "orchestrator"), str(RAIZ / "worker")]

from app import evals  # noqa: E402

GIT = {"GIT_AUTHOR_NAME": "eval", "GIT_AUTHOR_EMAIL": "eval@vvbuilder", "GIT_COMMITTER_NAME": "eval", "GIT_COMMITTER_EMAIL": "eval@vvbuilder"}


def git(repo: str, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True, env={**os.environ, **GIT}).stdout


def escrever(repo: str, arquivos: dict[str, str]) -> None:
    for nome, texto in arquivos.items():
        caminho = os.path.join(repo, nome)
        os.makedirs(os.path.dirname(caminho), exist_ok=True)
        with open(caminho, "w", encoding="utf-8") as f:
            f.write(texto)


def amostra(caso: dict, agente: str, modelo: str | None, timeout: int) -> list[str]:
    from vvbuilder_worker import agents, esquemas
    with tempfile.TemporaryDirectory(prefix=f"eval-{caso['id']}-") as repo:
        git(repo, "init", "-q", "-b", "main")
        escrever(repo, caso.get("arquivos") or {})
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "base")
        diff = ""
        if caso["prompt"] == "critique":
            escrever(repo, caso["mudanca"])
            git(repo, "add", "-A")
            diff = git(repo, "diff", "--cached", "HEAD")
        try:
            code, saida = agents.run_agent(agente, evals.montar(caso, diff), repo, None, lambda _: None, timeout=timeout, model=modelo,
                                           limits={"max_turns": 30}, schema=esquemas.de(caso["prompt"]))
        except Exception as e:  # noqa: BLE001 - a amostra que não roda conta como falha, com o motivo
            return [f"a CLI não rodou: {str(e)[:200]}"]
        return [f"a CLI saiu com {code}"] if code != 0 else evals.avaliar(caso, saida)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--agente", required=True)
    ap.add_argument("--modelo")
    ap.add_argument("--amostras", type=int, default=3)
    ap.add_argument("--caso", action="append", help="só estes casos (pode repetir)")
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--gravar", action="store_true", help="grava esta rodada como a linha de base do agente e modelo")
    a = ap.parse_args()
    escolhidos = [c for c in evals.casos() if not a.caso or c["id"] in a.caso]
    atual = {}
    for c in escolhidos:
        r = evals.resultado([amostra(c, a.agente, a.modelo, a.timeout) for _ in range(a.amostras)])
        atual[c["id"]] = r
        marca = "ok " if r["passou"] else "FALHOU"
        print(f"{marca} {c['id']}{' (controle)' if c.get('controle') else ''}: {r['falharam']} de {r['amostras']} falharam"
              + (f": {'; '.join(r['falhas'])}" if r["falhas"] else ""), flush=True)
    arquivo = evals.linha_de_base(a.agente, a.modelo or "")
    base = json.loads(arquivo.read_text()) if arquivo.exists() else {}
    cmp = evals.comparar(atual, base)
    print(json.dumps({"passaram": sum(r["passou"] for r in atual.values()), "casos": len(atual), **cmp}, ensure_ascii=False))
    if a.gravar:
        arquivo.parent.mkdir(parents=True, exist_ok=True)
        arquivo.write_text(json.dumps({**base, **atual}, ensure_ascii=False, indent=2) + "\n")
        print(f"linha de base gravada em {arquivo.relative_to(RAIZ)}")
    return 1 if cmp["regressoes"] else 0


if __name__ == "__main__":
    sys.exit(main())
