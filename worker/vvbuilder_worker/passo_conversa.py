"""O turno da conversa do painel (orchestrator/app/conversa_painel.py): a mensagem da pessoa ao agente, na pasta do job.

Continua a sessão da CLI do turno anterior (task["resume"]); a que não abre nesta máquina vira uma sessão nova com o
prompt completo (task["completo"], que traz o histórico), pelo mesmo caminho do Fixer (agents.run_agent). No modo
"leitura", o que o agente mudar é desfeito no fim do turno, como no plano; no modo "edicao", fica na pasta para o turno
seguinte e o turno devolve o diff --stat do que a conversa já mudou desde a base. Nunca comita: o código sai pelo Virar
job do painel. No modo "delegacao" (a tarefa que outra etapa delegou no canal do job, orchestrator/app/canal_espera.py),
o agente muda a pasta como na edição, e o turno devolve também o diff do que ele fez no turno (patch), que o orquestrador
leva ao canal para quem delegou aplicar.
"""

from __future__ import annotations

import hashlib
import os
import signal
from typing import Callable

from . import permissao, steps

# O diff da tarefa delegada vai ao canal como anexo de texto; acima disto, só o --stat e o aviso.
PATCH_MAX = 2 * 1024 * 1024


def resposta_simulada(texto: str, modo: str) -> str:
    texto = texto.rsplit("Mensagem da pessoa:", 1)[-1]  # o prompt completo termina com a mensagem
    return (f"(agente simulado, modo {'edição' if modo == 'edicao' else modo}) Recebi: {texto.strip()[:200]}\n\n"
            "Sem uma CLI de verdade não leio o repositório; escolha outro agente para conversar.")


def diff_stat(repo: str, base: str) -> tuple[str, list[str]]:
    """O que a conversa mudou desde a base: o --stat e os arquivos (inclusive os novos, que o add -A põe no índice)."""
    steps.git(["add", "-A"], repo)
    stat = steps.git(["diff", "--cached", "--stat", base], repo).strip()
    arquivos = [a for a in steps.git(["diff", "--cached", "--name-only", base], repo).splitlines() if a.strip()]
    return stat, arquivos


def arvore(repo: str) -> str:
    """O estado da pasta (o que está no disco, com os arquivos novos) como uma árvore do git, sem comitar."""
    steps.git(["add", "-A"], repo)
    return steps.git(["write-tree"], repo).strip()


def patch_da_tarefa(repo: str, antes: str, log: steps.Log) -> tuple[str, str]:
    """(o diff do turno, o --stat): o que a tarefa delegada mudou desde o começo do turno."""
    depois = arvore(repo)
    stat = steps.git(["diff", "--stat", antes, depois], repo).strip()
    patch = steps.git(["diff", "--binary", antes, depois], repo)
    if len(patch.encode()) > PATCH_MAX:
        log(f"[worker] o diff da tarefa passou de {PATCH_MAX // 1024} KB; vai só o --stat")
        return "", stat
    return patch, stat


# Os anexos da pessoa (orchestrator/app/conversa_anexos.py): o worker baixa para a pasta do job, fora do repositório
# (ANEXOS_CACHE, pelo sha256), antes do passo; o turno os copia para o caminho que a mensagem citou, dentro da pasta da
# conversa e fora do git.
ANEXOS_PASTA = ".vvbuilder-anexos"
ANEXOS_CACHE = "conversa-anexos"


def cache_dos_anexos(job_dir: str, anexos: list[dict], baixar: Callable[[str], bytes | None], log: steps.Log) -> list[str]:
    """Fora do sandbox, com o acesso do worker: os anexos da conversa que faltam em <job>/conversa-anexos/<sha256>.
    Devolve os avisos (o que não veio)."""
    if not anexos:
        return []
    pasta = os.path.join(job_dir, ANEXOS_CACHE)
    os.makedirs(pasta, exist_ok=True)
    avisos = []
    for sha in dict.fromkeys(str(a.get("sha256") or "") for a in anexos):
        alvo = os.path.join(pasta, sha)
        if len(sha) != 64 or os.path.exists(alvo):
            continue
        try:
            conteudo = baixar(sha)
        except Exception as e:  # noqa: BLE001 - o orquestrador fora do ar vira aviso; o turno segue sem o anexo
            conteudo = None
            log(f"[worker] anexo {sha[:12]} da conversa: {e}")
        if conteudo is None or hashlib.sha256(conteudo).hexdigest() != sha:
            avisos.append(f"anexo {sha[:12]} da conversa não veio do orquestrador")
            log(f"[worker] {avisos[-1]}")
            continue
        with open(alvo + ".tmp", "wb") as f:
            f.write(conteudo)
        os.replace(alvo + ".tmp", alvo)
        log(f"[worker] anexo {sha[:12]} da conversa baixado ({len(conteudo)} bytes)")
    return avisos


def por_anexos(repo: str, anexos: list[dict], log: steps.Log) -> list[str]:
    """Dentro do passo: cada anexo no caminho da mensagem (.vvbuilder-anexos/turno-N/nome), com a pasta no exclude do
    git do job, para não entrar no diff, no checkpoint nem no Virar job. Devolve os caminhos postos."""
    if not anexos:
        return []
    raiz = os.path.realpath(os.path.join(repo, ANEXOS_PASTA))
    exclude = os.path.join(repo, ".git", "info", "exclude")
    if os.path.isdir(os.path.dirname(exclude)):
        linhas = []
        if os.path.exists(exclude):
            with open(exclude) as f:
                linhas = f.read().splitlines()
        if f"/{ANEXOS_PASTA}/" not in linhas:
            with open(exclude, "a") as f:
                f.write(f"\n/{ANEXOS_PASTA}/\n")
    cache = os.path.join(os.path.dirname(os.path.realpath(repo)), ANEXOS_CACHE)
    postos = []
    for a in anexos:
        rel, sha = str(a.get("caminho") or ""), str(a.get("sha256") or "")
        alvo = os.path.realpath(os.path.join(repo, rel))
        if not alvo.startswith(raiz + os.sep) or not os.path.exists(os.path.join(cache, sha)):
            log(f"[worker] anexo {rel or sha[:12]} fora do lugar ou não baixado; fica de fora")
            continue
        if not os.path.exists(alvo):
            os.makedirs(os.path.dirname(alvo), exist_ok=True)
            with open(os.path.join(cache, sha), "rb") as src, open(alvo, "wb") as dst:
                dst.write(src.read())
        postos.append(rel)
    return postos


def step_conversa(task: dict, log: steps.Log) -> dict:
    job = task["job"]
    modo = task.get("modo") or "edicao"
    repo = steps.workdir(task)
    texto = str(task.get("prompt") or "")
    ponta = steps.git(["rev-parse", "HEAD"], repo).strip()
    antes = arvore(repo) if modo == "delegacao" else ""
    if postos := por_anexos(repo, task.get("anexos") or [], log):
        log(f"[worker] {len(postos)} anexo(s) da conversa na pasta, em {ANEXOS_PASTA}/")
    resume = task.get("resume") or None
    completo = task.get("completo") or None
    if resume:
        log(f"[worker] o turno {task.get('turno')} continua a sessão {resume}")
    info: dict = {}
    if job["agent"] == "simulado":
        log("[simulado] respondendo a conversa")
        code, out = 0, resposta_simulada(texto, modo)
    else:
        with permissao.ligada(bool(task.get("aprovar_ferramentas"))):
            code, out = steps.run_agent(job["agent"], texto, repo, steps.mcp_server(task, repo, log), log, model=job.get("model"), effort=job.get("esforco"),
                                        externos=steps.mcp_externos(task), limits=task.get("limits"), resume=resume, info=info,
                                        step=steps.tools_step(task, "plan" if modo == "leitura" else "code"),
                                        envelope=steps.envelope_step(task), **({"completo": completo} if resume and completo else {}))
    if code == -signal.SIGKILL and out.strip():
        log("[worker] o turno chegou no tempo máximo; segue o que o agente escreveu até ali")
        out = f"{out.rstrip()}\n\n(O turno chegou no tempo máximo e foi parado; a resposta acima pode estar incompleta.)"
    elif code != 0:
        raise RuntimeError(f"O agente saiu com {code} no turno" + (" (tempo esgotado, sem resposta)" if code == -signal.SIGKILL else ""))
    result: dict = {"resposta": out.strip(), "session": info.get("session") or ""}
    if steps.git(["rev-parse", "HEAD"], repo).strip() != ponta:
        # A conversa não comita: o commit do agente volta para o índice, e o que ele mudou fica (modo edição) ou sai.
        steps.git(["reset", "-q", "--soft", ponta], repo)
        log("[worker] o agente comitou na conversa; o commit foi desfeito e as mudanças ficam na pasta")
    if modo == "leitura":
        mudou = bool(steps.git(["status", "--porcelain"], repo).strip())
        steps.git(["reset", "-q", "--hard", ponta], repo)
        steps.git(["clean", "-qfd"], repo)
        if mudou:
            log("[worker] modo leitura: o que o agente mudou foi desfeito")
            result["desfeito"] = True
    else:
        guardados = steps.restore_gate_files(repo, log)
        stat, arquivos = diff_stat(repo, steps.base_do_item(task, repo))
        result.update({"diff_stat": stat, "arquivos": arquivos[:200], **({"gates_restaurados": guardados} if guardados else {})})
        if modo == "delegacao":
            patch, stat = patch_da_tarefa(repo, antes, log)
            result.update({"patch": patch, "diff_stat": stat})
        log(stat or "(a conversa ainda não mudou nenhum arquivo)")
    steps.audit(task, "conversa.turno", turno=task.get("turno"), modo=modo)
    return result
