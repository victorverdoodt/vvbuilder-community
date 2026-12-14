"""Os ganchos do Claude Code no Coder e no Fixer (aprendizados do Claude Code, W2 e W3): o que antes era instrução no
prompt ou uma parada da CLI vira parte do turno do próprio modelo, com o cache quente.

    gate_stop      gancho Stop: quando o agente vai terminar, roda os grupos de teste (test.grupos do vvbuilder.json)
                   ligados aos arquivos que ele mudou. Falhou, o gancho sai com 2 e devolve ao modelo o grupo, o comando e
                   as linhas da falha (arquivo:linha e o fim da saída); ele corrige na mesma sessão, antes de existir uma
                   rodada de Fixer. Até TETO_STOP bloqueios por execução (a CLI corta em 8); o resto fica para os gates e o
                   Fixer. Grupo que precisa do que os gates preenchem ({{...}} no env) fica de fora.
    guarda_gancho  gancho PreToolUse: a guarda contra a espiral (guarda.py) continua medindo o stream no worker, mas em vez
                   de parar a CLI e retomar a sessão com uma nota, grava a nota num arquivo; a próxima chamada de
                   ferramenta é negada com ela como motivo, que o modelo lê como erro da ferramenta, dentro do turno, sem
                   recomeçar o processo nem reler o contexto. Até guarda.GANCHO_VEZES vezes; depois, o teto de turnos.

Os dois só no Claude Code (as outras CLIs seguem como estão) e desligados por padrão até o braço no benchmark (mecanismos
gate_stop e guarda_gancho). O passo de código põe a configuração em ATIVOS (passo_codigo); o adaptador lê daqui.

    python3 -m vvbuilder_worker.ganchos stop <arquivo>     o gancho Stop (stdin: o JSON do Claude Code)
    python3 -m vvbuilder_worker.ganchos guarda <arquivo>   o gancho PreToolUse
"""

from __future__ import annotations

import contextvars
import fnmatch
import json
import os
import re
import subprocess
import sys

TETO_STOP = 3
# O tempo de todos os grupos de uma parada, no máximo: o gate curto não é a suíte inteira.
STOP_MAX_S = 900
SAIDA_MAX = 3000
LINHA_COM_ARQUIVO = re.compile(r"(?:[\w.-]+/)*[\w.-]+\.[A-Za-z0-9]{1,6}:\d+")
PASSOS = ("code", "fix")

# {"guarda": bool, "stop": {"repo", "grupos": [{"nome", "comando", "env", "timeout", "depende"}]} ou None}
ATIVOS: contextvars.ContextVar[dict | None] = contextvars.ContextVar("ganchos", default=None)


def do_passo(task: dict, repo: str, grupos: list[dict]) -> dict | None:
    """O que vale no passo: os mecanismos ligados, no Coder e no Fixer. grupos: os test.grupos do manifesto."""
    from . import mecanismos
    if task.get("step") not in PASSOS:
        return None
    out: dict = {}
    if mecanismos.ligado(task, "guarda_gancho") and mecanismos.ligado(task, "guarda"):
        out["guarda"] = True
    if mecanismos.ligado(task, "gate_stop"):
        curtos = [{"nome": g["nome"], "comando": list(g["step"].command), "env": dict(g["step"].env or {}),
                   "timeout": int(g["step"].timeout or 600), "depende": list(g.get("depende") or [])}
                  for g in grupos if not any("{{" in str(v) for v in (g["step"].env or {}).values())]
        if curtos:
            out["stop"] = {"repo": os.path.abspath(repo), "grupos": curtos, "teto": TETO_STOP, "feitas": 0}
    return out or None


def _pasta(repo_dir: str) -> str:
    return os.path.abspath(os.path.join(repo_dir, ".."))


def arquivo_guarda(agent_id: str, repo_dir: str) -> str | None:
    """O arquivo onde a guarda grava a nota para o gancho, quando a guarda por gancho vale nesta execução."""
    from . import clis
    if not (ATIVOS.get() or {}).get("guarda") or clis.adaptador(agent_id) != "claude-code":
        return None
    path = os.path.join(_pasta(repo_dir), "guarda.gancho.json")
    if os.path.exists(path):
        os.remove(path)  # a nota de uma execução anterior não vale nesta
    return path


def _comando(sub: str, arquivo: str) -> str:
    raiz = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return f"PYTHONPATH={raiz} python3 -P -s -m vvbuilder_worker.ganchos {sub} {arquivo}"


def claude_hooks(repo_dir: str) -> dict:
    """Os ganchos desta execução no formato do --settings ({"hooks": ...}); vazio quando nenhum vale."""
    ativos = ATIVOS.get() or {}
    hooks: dict = {}
    if ativos.get("guarda"):
        path = os.path.join(_pasta(repo_dir), "guarda.gancho.json")
        hooks["PreToolUse"] = [{"matcher": "*", "hooks": [{"type": "command", "command": _comando("guarda", path), "timeout": 30}]}]
    if ativos.get("stop"):
        path = os.path.join(_pasta(repo_dir), "stop.gancho.json")
        with open(path, "w") as f:
            json.dump(ativos["stop"], f)
        hooks["Stop"] = [{"hooks": [{"type": "command", "command": _comando("stop", path), "timeout": STOP_MAX_S + 60}]}]
    return {"hooks": hooks} if hooks else {}


def combinar(*settings: dict | str | None) -> str | None:
    """Um --settings só com os ganchos de todos (a CLI lê um --settings): as listas de cada evento somadas."""
    hooks: dict = {}
    for s in settings:
        s = json.loads(s) if isinstance(s, str) else s or {}
        for evento, lista in (s.get("hooks") or {}).items():
            hooks.setdefault(evento, []).extend(lista)
    return json.dumps({"hooks": hooks}) if hooks else None


# ------------------------------------------------------------------ os ganchos (rodam como processo do Claude Code)

def _mudados(repo: str) -> list[str]:
    def git(*args: str) -> list[str]:
        p = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, timeout=60)
        return [l for l in p.stdout.splitlines() if l.strip()] if p.returncode == 0 else []
    return list(dict.fromkeys([*git("diff", "--name-only", "HEAD"), *git("ls-files", "--others", "--exclude-standard")]))


def resumo_falha(nome: str, comando: list[str], code: int, saida: str) -> str:
    """O que o modelo lê: o grupo, o comando, as linhas com arquivo:linha e o fim da saída, até SAIDA_MAX."""
    linhas = saida.splitlines()
    citadas = list(dict.fromkeys(l.strip() for l in linhas if LINHA_COM_ARQUIVO.search(l)))[:15]
    fim = "\n".join(linhas[-30:])
    texto = f"grupo {nome} (`{' '.join(comando)}`) saiu com {code}."
    if citadas:
        texto += "\nLinhas da falha:\n" + "\n".join(citadas)
    texto += f"\nFim da saída:\n{fim}"
    return texto[-SAIDA_MAX:] if len(texto) > SAIDA_MAX else texto


def stop(arquivo: str, entrada: dict) -> int:
    """O gate curto: 0 deixa terminar; 2 devolve a falha ao modelo (stderr) e mantém o turno."""
    with open(arquivo) as f:
        cfg = json.load(f)
    if cfg.get("feitas", 0) >= cfg.get("teto", TETO_STOP):
        return 0
    repo = cfg.get("repo") or entrada.get("cwd") or "."
    mudados = _mudados(repo)
    grupos = [g for g in cfg.get("grupos") or [] if any(fnmatch.fnmatchcase(a, d) for a in mudados for d in g.get("depende") or [])]
    if not grupos:
        return 0
    falhas = []
    sobra = STOP_MAX_S
    for g in grupos:
        if sobra <= 0:
            break
        t = min(int(g.get("timeout") or 600), sobra)
        try:
            p = subprocess.run(g["comando"], cwd=repo, env={**os.environ, **(g.get("env") or {})}, capture_output=True, text=True,
                               timeout=t, stdin=subprocess.DEVNULL)
            code, saida = p.returncode, (p.stdout or "") + (p.stderr or "")
        except subprocess.TimeoutExpired as e:
            parcial = "".join(x if isinstance(x, str) else (x or b"").decode("utf-8", "replace") for x in (e.stdout, e.stderr))
            code, saida = -9, f"{parcial}\n(tempo esgotado em {t} s)"
        except OSError as e:
            code, saida = 127, str(e)
        sobra -= t
        if code != 0:
            falhas.append(resumo_falha(g["nome"], g["comando"], code, saida))
    if not falhas:
        return 0
    cfg["feitas"] = cfg.get("feitas", 0) + 1
    with open(arquivo, "w") as f:
        json.dump(cfg, f)
    print(f"Gate curto da esteira ({cfg['feitas']} de {cfg.get('teto', TETO_STOP)}): os testes ligados ao que você mudou "
          "falharam. Corrija antes de terminar; se a falha não é sua, diga por quê.\n\n" + "\n\n".join(falhas), file=sys.stderr)
    return 2


def guarda(arquivo: str, entrada: dict) -> int:
    """Nega a chamada com a nota que a guarda gravou, uma vez por nota; sem nota, deixa seguir."""
    try:
        with open(arquivo) as f:
            nota = json.load(f)
    except (OSError, ValueError):
        return 0
    if nota.get("entregue"):
        return 0
    nota["entregue"] = True
    with open(arquivo, "w") as f:
        json.dump(nota, f)
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": nota.get("nota") or nota.get("motivo") or "espiral"}}))
    return 0


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] not in ("stop", "guarda"):
        print("uso: ganchos stop|guarda <arquivo>", file=sys.stderr)
        return 1
    try:
        entrada = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        entrada = {}
    return (stop if argv[0] == "stop" else guarda)(argv[1], entrada)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
