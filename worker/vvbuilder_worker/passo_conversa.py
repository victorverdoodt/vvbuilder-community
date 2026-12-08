"""O turno da conversa do painel (orchestrator/app/conversa_painel.py): a mensagem da pessoa ao agente, na pasta do job.

Continua a sessão da CLI do turno anterior (task["resume"]); a que não abre nesta máquina vira uma sessão nova com o
prompt completo (task["completo"], que traz o histórico), pelo mesmo caminho do Fixer (agents.run_agent). No modo
"leitura", o que o agente mudar é desfeito no fim do turno, como no plano; no modo "edicao", fica na pasta para o turno
seguinte e o turno devolve o diff --stat do que a conversa já mudou desde a base. Nunca comita: o código sai pelo Virar
job do painel.
"""

from __future__ import annotations

import signal

from . import steps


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


def step_conversa(task: dict, log: steps.Log) -> dict:
    job = task["job"]
    modo = task.get("modo") or "edicao"
    repo = steps.workdir(task)
    texto = str(task.get("prompt") or "")
    ponta = steps.git(["rev-parse", "HEAD"], repo).strip()
    resume = task.get("resume") or None
    completo = task.get("completo") or None
    if resume:
        log(f"[worker] o turno {task.get('turno')} continua a sessão {resume}")
    info: dict = {}
    if job["agent"] == "simulado":
        log("[simulado] respondendo a conversa")
        code, out = 0, resposta_simulada(texto, modo)
    else:
        code, out = steps.run_agent(job["agent"], texto, repo, steps.mcp_server(task, repo, log), log, model=job.get("model"),
                                    externos=steps.mcp_externos(task), limits=task.get("limits"), resume=resume, info=info,
                                    step=steps.tools_step(task, "code" if modo == "edicao" else "plan"),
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
        log(stat or "(a conversa ainda não mudou nenhum arquivo)")
    steps.audit(task, "conversa.turno", turno=task.get("turno"), modo=modo)
    return result
