"""O passo do Coder e do Fixer: o prompt com os gates, a execução do agente e a volta dos arquivos dos gates."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
from typing import Callable

from . import caderno, ciclo_curto, conflito_gerente, ganchos, entrada, manifest, mapa, mecanismos, notas_gerente, passagem, rodada, simulated, steps, trechos


# O kit cli-relay põe o `resultado` do entregar (o JSON do passo que o chat mandou, relay_fila no orquestrador) depois
# desta marca, no fim da resposta: ele vale no lugar do JSON procurado no texto.
MARCA_RESULTADO_RELAY = "[resultado do relay]"


def last_json(text: str, field: str = "bug") -> dict:
    """O último objeto JSON da resposta do agente (pode vir com texto ou cerca de código em volta). Com o resultado do
    relay (MARCA_RESULTADO_RELAY), é ele, como veio: o formato o passo confere depois."""
    dec = json.JSONDecoder()
    if (i := text.rfind(MARCA_RESULTADO_RELAY)) >= 0:
        try:
            obj, _ = dec.raw_decode(text[i + len(MARCA_RESULTADO_RELAY):].lstrip())
        except ValueError:
            obj = None
        if isinstance(obj, dict):
            return obj
    found: dict = {}
    text = text[-30000:]
    for i, ch in enumerate(text):
        if ch != "{":
            continue
        try:
            obj, _ = dec.raw_decode(text, i)
        except ValueError:
            continue
        if isinstance(obj, dict) and field in obj:
            found = obj
    if not found:
        raise RuntimeError(f"O agente não devolveu o JSON pedido: {text[-500:]}")
    return found


def with_gates(prompt: str, task: dict, repo: str) -> str:
    """O {{gates}} do prompt do Coder e do Fixer vira os comandos que os gates vão rodar neste repositório (o vvbuilder.json
    ou o padrão Node), para o agente rodá-los antes de terminar em vez de descobrir a falha numa rodada nova."""
    if "{{gates}}" not in prompt:
        return prompt
    text = manifest.describe(repo, steps.workspace_rel(task, repo), steps.CLI)
    # Cada linha com o recuo do marcador: no meio de uma lista do prompt, os gates viram uma sublista.
    return re.sub(r"(?m)^([ \t]*)\{\{gates\}\}", lambda m: "\n".join(m.group(1) + line for line in text.splitlines()), prompt)


# Onde as regras do papel acabam no prompt do Fixer (orquestrador prompts/fix.md): o que vem depois é do job.
MARCA_JOB = "\n## Este job\n"
RETOMADA_FIX = """## Rodada nova, nesta mesma sessão

Os gates rodaram de novo depois da sua última rodada. A issue, o plano e o que você já leu e tentou estão nesta sessão,
acima. Se a CLI resumiu a conversa e algum detalhe sumiu, releia só o arquivo que precisar. O que é novo:

Falhas dos gates:
{failures}

{{{{trechos_falha}}}}

Ciclo curto:
{{{{ciclo_curto}}}}"""


def delta_da_retomada(task: dict, repo: str, prompt: str, bloco_passagem: str = "") -> str | None:
    """O prompt do Fixer que continua a sessão: as regras do papel (curtas, e a sessão pode ser a do Coder, que não as
    tem) e só o que é novo na rodada. None quando o prompt não tem a forma do fix.md: aí vai o inteiro."""
    i = prompt.find(MARCA_JOB)
    if i < 0:
        return None
    failures = str(task.get("failures") or "(sem detalhes)")
    novo = RETOMADA_FIX.format(failures=failures)
    novo = ciclo_curto.com_ciclo_curto(novo, repo, failures, steps.git, lambda: manifest.load(repo).grupos)
    novo = trechos.com_trechos_da_falha(novo, repo, failures, mecanismos.ligado(task, "contexto"))
    novo += bloco_passagem + passagem.INSTRUCAO  # a passagem já montada para o prompt inteiro
    if b := notas_gerente.bloco(task):
        novo += f"\n\n{b}"
    return prompt[:i].rstrip() + "\n\n" + novo


def marca_sem_agente(repo: str) -> str:
    """O arquivo que diz que a resolução de conflito entrou sem o Coder (fora do repositório, na pasta do job: a cópia do
    Revisor em paralelo, paralelo.PASTA, fica ao lado do repo e lê a mesma marca)."""
    return os.path.join(os.path.dirname(repo.rstrip("/")), ".vvbuilder", "conflito-sem-agente")


# O braço puro do SWE-bench (benchmark_swe no orquestrador): o mesmo modelo, no mesmo sandbox e pelo mesmo portão, sem
# nada da esteira. O prompt vem pronto (o enunciado e uma instrução neutra), sem gates, mapa, trechos, passagem, teto de
# turnos nem continuações; o único MCP é o ambiente do projeto, o mesmo que a esteira tem.
TIMEOUT_PURO = 3600


def puro(task: dict, repo: str, log: steps.Log, info: dict) -> tuple[str, str]:
    job = task["job"]
    ambiente = {k: v for k, v in steps.mcp_externos_todos(task).items() if k == "ambiente"}
    log(f"[worker] braço puro: {job['agent']} ({job.get('model') or 'modelo padrão'}) sem a esteira" + ("" if ambiente else ", sem o MCP ambiente"))
    code, out = steps.run_agent(job["agent"], task["prompt_puro"], repo, None, log, timeout=TIMEOUT_PURO, model=job.get("model"), effort=job.get("esforco"),
                                externos=ambiente, limits=None, info=info, continuar=False, puro=True)
    if code == -signal.SIGKILL:
        info["tempo_esgotado"] = True
        out = f"(O agente chegou no tempo máximo de {TIMEOUT_PURO} s e foi parado; o diff é o que ele mudou até ali.)\n\n{out}"
    elif code != 0:
        raise RuntimeError(f"O agente saiu com {code}")
    return out[-3000:], out


def concluir_visual(task, repo, log):
    from pathlib import Path
    from . import kit_mcp
    cfg = task.get("visual_etapa") or {}
    for op in cfg.get("executar", []):
        nome, plugin = op["ferramenta"], op["plugin"]
        log(f"[esteira] Executando {plugin}/{nome}")
        kit_mcp.executar(op, repo, obrigatoria=(plugin, task.get("ferramentas") or {}))
        log(f"[esteira] {nome} concluído")
    if arquivo := cfg.get("arquivo"):
        raiz = Path(repo).resolve()
        saida = (raiz / arquivo).resolve()
        if not saida.is_relative_to(raiz) or not saida.is_file() or not saida.stat().st_size:
            raise RuntimeError(f"A etapa exige um arquivo não vazio no projeto: {arquivo}")


def step_code(task: dict, log: steps.Log, upload: Callable[[str, str, str], None]) -> dict:
    job = task["job"]
    repo = steps.workdir(task)
    gerente: list[str] = []
    uniao: list[str] = []
    sem_agente = steps.marca_sem_agente(repo)
    if os.path.exists(sem_agente):
        os.remove(sem_agente)  # o Fixer (ou um Coder de novo) mexeu: o Revisor volta a ler
    if task.get("so_conflito") and task["step"] == "code":
        # Antes do add: os arquivos do gerente em conflito ficam com a versão da principal, sem agente.
        gerente = conflito_gerente.resolver(repo, steps.conflict_markers(repo), task.get("arquivos_do_gerente"), log)
        # Os de acréscimo (catálogo, changelog, .jsonl) ficam com a união dos dois lados, também sem agente.
        uniao = conflito_gerente.unir(repo, steps.conflict_markers(repo), conflito_gerente.padroes_uniao(repo), log)
    steps.git(["add", "-A"], repo)
    # A rodada é medida contra a pasta de agora (rodada.py), ou contra o começo do passo de antes de uma pausa.
    rodada.comecar(task, repo, log)
    info: dict = {}
    saida_agente = ""
    if task.get("so_conflito") and task["step"] == "code" and not steps.conflict_markers(repo):
        # Resolução de conflito de um item de projeto: o merge da principal entrou sem marcador (ou só nos arquivos do
        # gerente, já resolvidos), não há o que resolver.
        log("[worker] o merge da branch principal entrou sem conflito nos arquivos: o Coder não roda")
        os.makedirs(os.path.dirname(sem_agente), exist_ok=True)
        open(sem_agente, "w").close()
        summary = " ".join(filter(None, [
            f"Conflito em arquivos do gerente, com a versão da principal: {', '.join(gerente)}." if gerente else "",
            f"Conflito em arquivos de acréscimo, com as linhas dos dois lados: {', '.join(uniao)}." if uniao else ""])) \
            or "Merge sem conflito: nada a resolver."
    elif task.get("puro") and task["step"] == "code":
        summary, saida_agente = puro(task, repo, log, info)
    elif job["agent"] == "simulado" and task.get("bench_simulado") is not None:
        summary = simulated.bench_code(repo, task["bench_simulado"], task["step"], log)
    elif job["agent"] == "simulado":
        fn = (lambda r, l: simulated.code(r, l, job.get("issue", ""))) if task["step"] == "code" else (lambda r, l: simulated.fix(r, task.get("failures", ""), l))
        summary = fn(repo, log)
    else:
        # O Coder recebe os trechos que o plano cita (trechos.py), em vez de abrir os mesmos arquivos de novo.
        projeto = task.get("projeto") or {}
        caderno.receber(caderno.local(task), projeto.get("notas"), projeto.get("notas_em"), log)
        prompt = steps.com_entrada(mapa.with_map(trechos.with_snippets(steps.with_gates(task["prompt"], task, repo), repo), repo, mecanismos.ligado(task, "mapa")), task)
        # O ambiente do job que falta no workspace (o MCP só dispara cenários nele): dito no prompt, com como criar.
        if nota := steps.nota_ambiente(task, repo):
            prompt = f"{prompt}\n\n{nota}"
        # O Fixer repete só os testes ligados ao que corrige e roda a suíte inteira uma vez no fim (ciclo_curto.py).
        prompt = ciclo_curto.com_ciclo_curto(prompt, repo, str(task.get("failures") or ""), steps.git, lambda: manifest.load(repo).grupos)
        # O Fixer recebe as linhas que as falhas citam (trechos.py), com o mecanismo "contexto".
        prompt = trechos.com_trechos_da_falha(prompt, repo, str(task.get("failures") or ""), mecanismos.ligado(task, "contexto"))
        # A passagem das etapas anteriores (passagem.py): o Fixer começa sabendo o que mudou, por quê e como rodar, com o
        # diff do item; e o Coder e o Fixer deixam a deles para a próxima etapa.
        bloco_passagem = ""
        if task["step"] == "fix" and task.get("passagem"):
            base = steps.base_do_item(task, repo)
            bloco_passagem = passagem.bloco(str(task["passagem"]), steps.git(["diff", base], repo), base)
            prompt += bloco_passagem
        # O Fixer continua a sessão da rodada anterior (do Coder ou do Fixer): o que ele já leu e tentou fica no contexto.
        resume = task.get("resume") if task["step"] == "fix" else None
        if task["step"] == "fix" and task.get("passagem_literal") and not resume:
            # Sessão nova (mecanismo passagem_literal): as trocas literais das execuções anteriores, por orçamento.
            prompt += passagem.literal(str(task["passagem_literal"]))
        prompt += passagem.INSTRUCAO
        completo = None
        if resume:
            log(f"[worker] o Fixer continua a sessão {resume} da rodada anterior")
            if mecanismos.ligado(task, "fix_delta") and (delta := delta_da_retomada(task, repo, prompt, bloco_passagem)):
                log(f"[worker] na sessão retomada, só o que é novo: {len(delta) // 1024} KB no lugar de {len(prompt) // 1024} KB")
                prompt, completo = delta, prompt
        # Os ganchos do Claude Code (ganchos.py): o gate curto no Stop e a guarda no PreToolUse, com os mecanismos ligados.
        token_ganchos = ganchos.ATIVOS.set(ganchos.do_passo(task, repo, _grupos(repo)))
        try:
            code, out = steps.run_agent(job["agent"], prompt, repo, steps.mcp_server(task, repo, log), log, model=job.get("model"), effort=job.get("esforco"), externos=steps.mcp_externos(task), limits=task.get("limits"),
                                  resume=resume, info=info, step=steps.tools_step(task), envelope=steps.envelope_step(task),
                                  **({"completo": completo} if completo else {}))
            if code == -signal.SIGTERM:
                # O worker só para o agente com SIGKILL (tempo esgotado, cancelamento): SIGTERM veio de dentro, quase sempre
                # um kill do próprio agente que acertou o grupo dele. O que ele já mudou fica no repositório; roda de novo uma vez.
                log("[worker] o agente foi interrompido por SIGTERM (não foi o worker); retomando uma vez com o que já mudou")
                code, out = steps.run_agent(job["agent"], prompt + steps.RETOMADA, repo, steps.mcp_server(task, repo, log), log, model=job.get("model"), effort=job.get("esforco"), externos=steps.mcp_externos(task), limits=task.get("limits"),
                                      resume=info.get("session") or resume, info=info, step=steps.tools_step(task), envelope=steps.envelope_step(task),
                                      **({"completo": completo + steps.RETOMADA} if completo else {}))
        finally:
            ganchos.ATIVOS.reset(token_ganchos)
            # O caderno do item passa para a próxima tentativa, dando certo ou não: confere o tamanho e manda as notas.
            caderno.podar(caderno.local(task), log)
            caderno.enviar(caderno.local(task), upload, log)
        if code == -signal.SIGKILL:
            # O tempo acabou depois das continuações (agents.CONTINUACOES_TEMPO): o passo termina com o que mudou no
            # repositório, que vai para o checkpoint e para os gates, em vez de o job morrer com -9 e jogar a pasta fora.
            log("[worker] o agente chegou no tempo máximo do passo depois das continuações: o passo termina com o que já mudou")
            info["tempo_esgotado"] = True
            out = f"(O agente chegou no tempo máximo do passo e foi parado; o que ele mudou até ali segue para os gates.)\n\n{out}"
        elif code != 0:
            raise RuntimeError(f"O agente saiu com {code}" + (" (SIGTERM de dentro da execução, duas vezes)" if code == -signal.SIGTERM else ""))
        summary, saida_agente = out[-3000:], out
    try:
        if task.get("visual_etapa"):
            concluir_visual(task, repo, log)
    finally:
        guarded = steps.restore_gate_files(repo, log, criar=(task.get("projeto") or {}).get("fase") == "planejamento")
    copias = entrada.guarda(repo, steps.protegidos(task), log)
    # A rodada, do começo do passo até aqui, com o que veio antes de uma pausa e o que o agente comitou. Os arquivos são os
    # que o orquestrador confere para ver se a correção mexeu no que bloqueou (esteira nova fix_exige_diff).
    round_patch, round_stat, round_files = rodada.medir(task, repo, steps.git)
    name = "code.patch" if task["step"] == "code" else f"fix-{task.get('iteration', 0)}.patch"
    upload(name, "patch", round_patch[:400_000] or "(o agente não mudou nenhum arquivo)")
    steps.git(["add", "-A"], repo)
    stat = steps.git(["diff", "--cached", "--stat", steps.base_do_item(task, repo)], repo)
    log(round_stat or "(nenhuma mudança nesta rodada)")
    rodada.terminar(task, repo)
    steps.audit(task, f"{task['step']}.done", iteration=task.get("iteration", 0))
    quem = "Coder" if task["step"] == "code" else f"Fixer, rodada {task.get('iteration', 0)}"
    nota_passagem = passagem.montar(quem, passagem.extrair(saida_agente), stat, info.get("comandos_ok") or [])
    if nota_passagem:
        upload(f"passagem-{task['step']}-{task.get('iteration', 0)}.md", "passagem", nota_passagem)
    return {"summary": summary, "diffstat": stat, "roundStat": round_stat, "roundFiles": round_files[:500], "gateFilesReverted": guarded, "entradaRemovida": copias,
            **({"passagem": nota_passagem} if nota_passagem else {}),
            "session": info.get("session"), **({"conflitoGerente": gerente} if gerente else {}),
            **({"conflitoUniao": uniao} if uniao else {}),
            **{k: info[k] for k in ("continuacoes", "continuacoes_tempo", "tempo_esgotado", "modelo_reserva") if info.get(k)}}


def restore_gate_files(repo: str, log: steps.Log, criar: bool = False) -> list[str]:
    """O agente não muda os gates: os arquivos de GATE_FILES voltam ao HEAD do job (o ponto de partida, antes de qualquer
    rodada do agente). No job de conflito, o lado que entra no merge (MERGE_HEAD) também vale. criar: o planejamento de
    um projeto (orchestrator/app/projetos.py) cria os gates que o HEAD ainda não tem; os que já existem seguem
    intocáveis. Devolve o que foi revertido."""
    paths = [p for p in steps.git(["diff", "--name-only", "HEAD", "--", *steps.GATE_FILES], repo).splitlines() if p]
    paths += [p for p in steps.git(["ls-files", "--others", "--exclude-standard", "--", *steps.GATE_FILES], repo).splitlines() if p]
    merging = subprocess.run(["git", "rev-parse", "-q", "--verify", "MERGE_HEAD"], cwd=repo, capture_output=True).returncode == 0
    reverted = []
    for path in sorted(set(paths)):
        full = os.path.join(repo, path)
        if merging and os.path.exists(full):
            other = subprocess.run(["git", "show", f"MERGE_HEAD:{path}"], cwd=repo, capture_output=True)
            if other.returncode == 0 and open(full, "rb").read() == other.stdout:
                continue
        if subprocess.run(["git", "cat-file", "-e", f"HEAD:{path}"], cwd=repo, capture_output=True).returncode == 0:
            steps.git(["checkout", "HEAD", "--", path], repo)
        elif criar:
            continue
        else:
            subprocess.run(["git", "rm", "-q", "--cached", "--ignore-unmatch", "--", path], cwd=repo, capture_output=True)
            if os.path.exists(full):
                os.remove(full)
        reverted.append(path)
    if reverted:
        log(f"[worker] o agente mudou arquivos dos gates, que ele não pode mudar; revertido: {', '.join(reverted)}")
    return reverted


def _grupos(repo: str) -> list[dict]:
    """Os test.grupos do vvbuilder.json para o gate curto; o manifesto inválido aparece nos gates, aqui fica sem eles."""
    try:
        return manifest.load(repo).grupos
    except Exception:  # noqa: BLE001
        return []
